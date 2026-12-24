"""批次 5 · 语音输入全链路回归（ASR / 存储嗅探 / 投喂去重 / 复用抽取 / 重试 / 双账号 RLS）。"""

import tempfile
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.config import settings
from app.core.errors import AppError, ErrorCode
from app.models.fact import Fact
from app.models.input import RawInput
from app.models.user import User
from app.models.vector import VectorChunk
from app.services import asr, extract, harness, ingest, storage
from app.services.person import create_person
from app.services.vision import ModelReply, vision
from tests.conftest import Account, csrf_headers, login, rls_session


def _fake_wav(payload: bytes = b"\x00\x01" * 32) -> bytes:
    """构造最小合法 WAV 头（RIFF....WAVE），用于魔数嗅探与上传测试。"""
    return b"RIFF\x24\x00\x00\x00WAVEfmt " + payload


def test_sniff_audio_suffix_recognizes_common_formats() -> None:
    assert storage.sniff_audio_suffix(_fake_wav()) == "wav"
    assert storage.sniff_audio_suffix(b"ID3\x03\x00\x00\x00\x00\x00\x00") == "mp3"
    assert storage.sniff_audio_suffix(b"\xff\xfb\x90\x00\x00\x00") == "mp3"
    assert storage.sniff_audio_suffix(b"OggS\x00\x02\x00\x00") == "ogg"
    assert storage.sniff_audio_suffix(b"fLaC\x00\x00\x00\x22") == "flac"
    assert storage.sniff_audio_suffix(b"\x1a\x45\xdf\xa3\x9f\x42") == "webm"
    assert storage.sniff_audio_suffix(b"\x00\x00\x00\x20ftypM4A \x00\x00") == "m4a"
    assert storage.sniff_audio_suffix(b"\x00\x00\x00\x20ftypisom\x00\x00", "clip.mp4") == "mp4"
    # 非音频字节必须拒绝
    assert storage.sniff_audio_suffix(b"\x89PNG\r\n\x1a\nxxxx") is None
    assert storage.sniff_audio_suffix(b"not an audio file") is None


def test_asr_key_resolution_and_harness_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    """同源硅基流动自动复用 EMBEDDING_API_KEY；ASR_API_KEY 绝不泄露给 Harness。"""
    monkeypatch.setattr(settings, "asr_base_url", "https://api.siliconflow.cn/v1")
    monkeypatch.setattr(settings, "embedding_base_url", "https://api.siliconflow.cn/v1")
    monkeypatch.setattr(settings, "asr_api_key", None)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("sk-sf-shared"))
    assert asr.available() is True

    monkeypatch.setattr(settings, "embedding_api_key", None)
    assert asr.available() is False

    monkeypatch.setenv("ASR_API_KEY", "sk-asr-secret")
    assert "ASR_API_KEY" not in harness._child_env()


async def test_asr_transcribe_payload_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, str]:
            return {"text": "王姐说下周三想约喝白茶"}

    class _FakeClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "_FakeClient":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(
            self,
            url: str,
            headers: dict[str, str],
            files: dict[str, object],
            data: dict[str, str],
        ) -> _FakeResp:
            captured["url"] = url
            captured["headers"] = headers
            captured["files"] = files
            captured["data"] = data
            return _FakeResp()

    monkeypatch.setattr(settings, "asr_base_url", "https://api.siliconflow.cn/v1")
    monkeypatch.setattr(settings, "asr_model", "FunAudioLLM/SenseVoiceSmall")
    monkeypatch.setattr(settings, "asr_api_key", SecretStr("sk-asr-test"))
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    text = await asr.transcribe(_fake_wav(), filename="voice.wav")
    assert text == "王姐说下周三想约喝白茶"
    assert captured["url"] == "https://api.siliconflow.cn/v1/audio/transcriptions"
    assert captured["headers"] == {"Authorization": "Bearer sk-asr-test"}
    assert captured["data"] == {"model": "FunAudioLLM/SenseVoiceSmall"}

    # 未配 key 必须抛 AppError，不编造转写结果
    monkeypatch.setattr(settings, "asr_api_key", None)
    monkeypatch.setattr(settings, "embedding_api_key", None)
    with pytest.raises(AppError) as exc_info:
        await asr.transcribe(_fake_wav(), filename="voice.wav")
    assert exc_info.value.status_code == 502


def test_build_audio_item_validates_duration_and_format() -> None:
    with pytest.raises(AppError) as exc_dur:
        ingest.build_audio_item("long.wav", _fake_wav(), duration_s=181)
    assert exc_dur.value.status_code == 400

    with pytest.raises(AppError) as exc_fmt:
        ingest.build_audio_item("bad.txt", b"hello world")
    assert exc_fmt.value.status_code == 400


async def test_audio_ingest_extract_retry_and_cleanup(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """语音投喂 → 转写落 raw_text → 复用 text 抽取进 pending + RAG → 关原图开关删磁盘音频。"""
    tmp_dir = tempfile.mkdtemp(prefix="keeper_audio_")
    monkeypatch.setattr(settings, "data_dir", tmp_dir)
    monkeypatch.setattr(settings, "embedding_api_key", None)

    async with rls_session(single_user.id) as session:
        summary = await create_person(session, single_user.id, nickname="王姐", roles=["customer"])
        person_id = summary.person.id
        assert person_id is not None

        user = await session.get(User, single_user.id)
        assert user is not None
        user.keep_original_images = False
        session.add(user)
        await session.commit()

        item = ingest.build_audio_item("memo.wav", _fake_wav(b"sample-audio-1"), duration_s=28)
        res1 = await ingest.ingest_audio(session, single_user.id, item, person_id)
        # 同一段音频上传两次必须去重
        res2 = await ingest.ingest_audio(session, single_user.id, item, person_id)

    assert res1.raw_input_id is not None
    assert res1.duplicate is False
    assert res2.duplicate is True
    assert res2.existing_id == res1.raw_input_id

    asr_calls = 0
    seen_vision_kwargs: dict[str, object] = {}

    async def fake_transcribe(content: bytes, *, filename: str = "audio.wav") -> str:
        nonlocal asr_calls
        asr_calls += 1
        return "王姐刚打电话说家里老人下周住院，先别推销茶礼盒"

    # 第一次让抽取失败（模拟上游抖动），验证重试不会重跑 ASR
    fail_once = {"flag": True}

    async def fake_extract(**kwargs: object) -> ModelReply:
        seen_vision_kwargs.clear()
        seen_vision_kwargs.update(kwargs)
        if fail_once["flag"]:
            fail_once["flag"] = False
            raise AppError(ErrorCode.AI_TIMEOUT, "超时", status_code=504)
        return ModelReply(
            raw='{"ok": true}',
            parsed={
                "is_chat": True,
                "person_id": person_id,
                "segments": [],
                "facts": [
                    {
                        "content": "家里老人下周住院",
                        "category": "situation",
                        "confidence": 0.92,
                        "evidence": "家里老人下周住院",
                    }
                ],
                "events": [],
                "ledgers": [],
            },
            model="deepseek-flash",
            provider="deepseek",
        )

    monkeypatch.setattr(asr, "transcribe", fake_transcribe)
    monkeypatch.setattr(vision, "extract", fake_extract)

    # 第一次跑：ASR 成功写入 raw_text，但抽取超时标 failed
    await extract.extract_from_raw_input(res1.raw_input_id, single_user.id, person_id)
    async with rls_session(single_user.id) as session:
        row_failed = await session.get(RawInput, res1.raw_input_id)
        assert row_failed is not None
        assert row_failed.status == "failed"
        assert row_failed.raw_text == "王姐刚打电话说家里老人下周住院，先别推销茶礼盒"
        saved_path = row_failed.file_path
        assert saved_path is not None and Path(saved_path).exists()
        # 重试重置为 pending
        await ingest.retry_raw_input(session, res1.raw_input_id)

    # 第二次跑：必须直接复用 raw_text，asr_calls 仍为 1！
    await extract.extract_from_raw_input(res1.raw_input_id, single_user.id, person_id)

    async with rls_session(single_user.id) as session:
        row_done = await session.get(RawInput, res1.raw_input_id)
        facts = (
            await session.execute(select(Fact).where(Fact.source_id == res1.raw_input_id))
        ).scalars().all()
        chunks = (
            await session.execute(
                select(VectorChunk).where(
                    VectorChunk.source_type == "raw_input",
                    VectorChunk.source_id == res1.raw_input_id,
                )
            )
        ).scalars().all()

    assert asr_calls == 1, "重试不应重复调用 ASR 扣费"
    assert seen_vision_kwargs["image"] is None
    assert "老人下周住院" in str(seen_vision_kwargs["text"])
    assert row_done is not None
    assert row_done.status == "done"
    assert row_done.file_deleted_at is not None
    assert row_done.file_path is None
    assert not Path(saved_path).exists()
    assert len(facts) == 1
    assert facts[0].status == "confirmed"
    assert facts[0].captured_by == "ai_auto"
    assert facts[0].source_type == "text"
    assert len(chunks) == 1
    assert "老人下周住院" in chunks[0].content


async def test_audio_api_upload_retry_and_rls_isolation(
    client: httpx.AsyncClient,
    two_users: tuple[Account, Account],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP 接口 + 第二账号 RLS 交叉验证：B 账号对 A 的语音查询/取文件/重试一律 404。"""
    tmp_dir = tempfile.mkdtemp(prefix="keeper_audio_api_")
    monkeypatch.setattr(settings, "data_dir", tmp_dir)

    # 阻断后台任务真的调外部模型，测试只验 HTTP 契约与 RLS
    async def noop_run(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(ingest, "run_extraction", noop_run)

    first, second = two_users
    csrf_a = await login(client, first)
    upload = await client.post(
        "/api/ingest/audio",
        files={"file": ("note.wav", _fake_wav(b"api-audio-rls"), "audio/wav")},
        data={"duration_s": "12"},
        headers=csrf_headers(csrf_a),
    )
    assert upload.status_code == 202
    body = upload.json()["data"]
    assert body["queued"] == 1
    raw_id = body["items"][0]["raw_input_id"]
    assert raw_id is not None

    # A 自己能查到状态
    own_get = await client.get(f"/api/raw-inputs/{raw_id}")
    assert own_get.status_code == 200
    assert own_get.json()["data"]["kind"] == "audio"

    # 换 B 账号交叉验证 RLS：查状态 / 取原音频 / 重试全部 404
    csrf_b = await login(client, second)
    assert (await client.get(f"/api/raw-inputs/{raw_id}")).status_code == 404
    assert (await client.get(f"/api/raw-inputs/{raw_id}/file")).status_code == 404
    assert (
        await client.post(f"/api/raw-inputs/{raw_id}/retry", headers=csrf_headers(csrf_b))
    ).status_code == 404
