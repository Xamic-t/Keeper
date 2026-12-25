"""v1.1.1 导入与快捷同步接口测试（HTTP + RLS + X-Sync-Token 边界）。

覆盖：
  - POST /api/ingest/chat-export（application/json + multipart/form-data + 错误码 + 双账号 RLS）
  - POST /api/sync/ingest-quick（X-Sync-Token 无 Cookie/CSRF、JSON + multipart 图片/文本文件、
    图片去重、吊销/伪造 401、越权 person_id 404、双账号 RLS 隔离）
"""

from __future__ import annotations

import base64
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.config import settings
from app.models.input import RawInput
from app.models.person import Person
from app.models.relationship import Relationship
from app.services import chat_export_parser, job_queue
from app.services.vision import ModelReply, vision
from tests.conftest import Account, csrf_headers, login, new_client, rls_session

# 1x1 像素合法 PNG
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture
def upload_dir(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """使用 tempfile.mkdtemp 避开沙箱 pytest tmp_path shim 冲突。"""
    tmp = Path(tempfile.mkdtemp(prefix="keeper-v111-upload-"))
    monkeypatch.setattr(settings, "data_dir", str(tmp))
    try:
        yield tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def _create_person(user_id: int, nickname: str = "王姐") -> int:
    async with rls_session(user_id) as session:
        person = Person(user_id=user_id, nickname=nickname, status="confirmed")
        session.add(person)
        await session.flush()
        assert person.id is not None
        session.add(Relationship(user_id=user_id, person_id=person.id, circle="core"))
        await session.commit()
        return person.id


async def test_chat_export_json_and_multipart_and_rls(
    two_users: tuple[Account, Account], monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /api/ingest/chat-export 支持 JSON 与 multipart，且严格遵守双账号 RLS。"""
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr(""))
    user_a, user_b = two_users
    pid_a = await _create_person(user_a.id, "陈姐")

    async def fake_extract(*, prompt: str, **kwargs: object) -> ModelReply:
        return ModelReply(
            parsed={
                "is_chat": True,
                "person_id": pid_a,
                "segments": [{"speaker": "陈姐", "content": "喜欢喝武夷岩茶，忌芒果"}],
                "facts": [
                    {
                        "content": "喜欢喝武夷岩茶",
                        "category": "preference",
                        "layer": "attitude",
                        "confidence": 0.92,
                        "evidence": "喜欢喝武夷岩茶",
                    }
                ],
                "events": [],
                "ledgers": [],
            },
            raw='{"ok": true}',
            model="fake-deepseek",
            provider="deepseek",
        )

    monkeypatch.setattr(vision, "extract", fake_extract)

    async with new_client() as ca, new_client() as cb:
        csrf_a = await login(ca, user_a)
        csrf_b = await login(cb, user_b)

        # 1. application/json（微信多选复制文本）
        wx_copy = "陈姐 2026-04-12 10:20:00\n喜欢喝武夷岩茶，忌芒果\n店主 10:21\n记下啦"
        resp_json = await ca.post(
            "/api/ingest/chat-export",
            json={
                "content": wx_copy,
                "person_id": pid_a,
                "self_names": ["店主"],
                "source_format": "auto",
            },
            headers=csrf_headers(csrf_a),
        )
        assert resp_json.status_code == 200, resp_json.text
        data = resp_json.json()["data"]
        assert data["chunk_count"] == 1
        assert data["message_count"] == 2
        assert data["speakers"] == ["陈姐", "店主"]
        assert len(data["raw_input_ids"]) == 1
        assert len(data["extraction_ids"]) == 1
        assert data["auto_written"] >= 1
        assert data["pending_confirmations"] == 0
        assert data["status"] == "done"
        raw_id_a = data["raw_input_ids"][0]

        # 2. multipart/form-data（CSV 文件 + JSON 数组串 self_names）
        csv_bytes = (
            "speaker,content,said_at\n"
            "陈姐,下个月去厦门旅游,2026-04-12 15:00:00\n"
            "店主,祝旅途愉快,2026-04-12 15:02:00\n"
        ).encode()
        resp_mp = await ca.post(
            "/api/ingest/chat-export",
            files={"file": ("wechat.csv", csv_bytes, "text/csv")},
            data={"person_id": str(pid_a), "self_names": '["店主"]'},
            headers=csrf_headers(csrf_a),
        )
        assert resp_mp.status_code == 200, resp_mp.text
        mp_data = resp_mp.json()["data"]
        assert mp_data["message_count"] == 2
        assert mp_data["speakers"] == ["陈姐", "店主"]
        assert mp_data["status"] == "done"

        # 3. 错误码边界：空内容 400、超 100,000 字 413、坏 JSON 422
        resp_empty = await ca.post(
            "/api/ingest/chat-export",
            json={"content": "   "},
            headers=csrf_headers(csrf_a),
        )
        assert resp_empty.status_code == 400
        assert resp_empty.json()["error"]["code"] == "VALIDATION_ERROR"

        resp_huge = await ca.post(
            "/api/ingest/chat-export",
            json={"content": "x" * (chat_export_parser.MAX_EXPORT_CHARS + 5)},
            headers=csrf_headers(csrf_a),
        )
        assert resp_huge.status_code == 413
        assert resp_huge.json()["error"]["code"] == "FILE_TOO_LARGE"

        resp_bad_json = await ca.post(
            "/api/ingest/chat-export",
            files={"file": ("broken.json", b"{not valid json", "application/json")},
            headers=csrf_headers(csrf_a),
        )
        assert resp_bad_json.status_code == 422
        assert resp_bad_json.json()["error"]["code"] == "UNPROCESSABLE"

        # 4. 双账号 RLS 隔离：账号 B 不能往账号 A 的联系人导入（404），也读不到账号 A 的材料（404）
        resp_cross = await cb.post(
            "/api/ingest/chat-export",
            json={"content": wx_copy, "person_id": pid_a},
            headers=csrf_headers(csrf_b),
        )
        assert resp_cross.status_code == 404
        assert resp_cross.json()["error"]["code"] == "NOT_FOUND"

        resp_read = await cb.get(f"/api/raw-inputs/{raw_id_a}")
        assert resp_read.status_code == 404


async def test_sync_ingest_quick_auth_json_multipart_and_rls(
    two_users: tuple[Account, Account],
    upload_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/sync/ingest-quick：X-Sync-Token 鉴权（无 Cookie/CSRF）、多格式与 RLS。"""
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr(""))
    # 阻止后台 drain 真正调用外部模型，聚焦测试入库与队列契约
    drained_users: list[int] = []

    async def fake_drain(user_id: int) -> None:
        drained_users.append(user_id)

    monkeypatch.setattr(job_queue, "drain_user_queue", fake_drain)

    user_a, user_b = two_users
    pid_a = await _create_person(user_a.id, "赵哥")
    pid_b = await _create_person(user_b.id, "李姐")

    async with new_client() as ca, new_client() as cb, new_client() as c_sync:
        csrf_a = await login(ca, user_a)
        await login(cb, user_b)

        # 1. 创建配对设备获取 X-Sync-Token
        created = await ca.post(
            "/api/sync/devices",
            json={"name": "Mac 剪贴板热键", "sync_scope": "all"},
            headers=csrf_headers(csrf_a),
        )
        assert created.status_code == 201
        dev_id = created.json()["data"]["id"]
        token = created.json()["data"]["token"]
        sync_hdr = {"X-Sync-Token": token}

        # 2. 无令牌 -> 401
        no_tok = await c_sync.post("/api/sync/ingest-quick", json={"text": "测试"})
        assert no_tok.status_code == 401

        # 3. application/json（无 Cookie/CSRF，纯 X-Sync-Token）
        wx_clip = "赵哥 2026-04-12 20:10\n周五晚一起喝茶，我不喝冰的\n小美 20:11\n好的安排热茶"
        resp_txt = await c_sync.post(
            "/api/sync/ingest-quick",
            json={
                "text": wx_clip,
                "person_id": pid_a,
                "self_names": ["小美"],
                "source": "desktop_hotkey",
            },
            headers=sync_hdr,
        )
        assert resp_txt.status_code == 200, resp_txt.text
        body = resp_txt.json()["data"]
        assert body["raw_input_id"] is not None
        assert body["raw_input_ids"] == [body["raw_input_id"]]
        assert body["status"] == "pending"
        assert body["message_count"] == 2
        assert user_a.id in drained_users

        # 4. multipart/form-data 上传截图（image 字段）与去重
        resp_img1 = await c_sync.post(
            "/api/sync/ingest-quick",
            files={"image": ("ios_shot.png", PNG_1PX, "image/png")},
            data={"person_id": str(pid_a), "source": "ios_shortcut"},
            headers=sync_hdr,
        )
        assert resp_img1.status_code == 200, resp_img1.text
        img_id = resp_img1.json()["data"]["raw_input_id"]
        assert img_id is not None

        # 同图二次上传命中 sha256 去重，返回同一 raw_input_id
        resp_img2 = await c_sync.post(
            "/api/sync/ingest-quick",
            files={"file": ("ios_shot_dup.png", PNG_1PX, "image/png")},
            headers=sync_hdr,
        )
        assert resp_img2.status_code == 200
        assert resp_img2.json()["data"]["raw_input_id"] == img_id

        # 5. multipart/form-data 上传文本导出文件
        txt_file = "2026-04-12 21:00:00 赵哥\n周末去钓鱼\n".encode()
        resp_file = await c_sync.post(
            "/api/sync/ingest-quick",
            files={"file": ("export.txt", txt_file, "text/plain")},
            headers=sync_hdr,
        )
        assert resp_file.status_code == 200, resp_file.text
        assert resp_file.json()["data"]["message_count"] == 1

        # 6. 空内容 400 / 非法二进制 400
        resp_empty = await c_sync.post(
            "/api/sync/ingest-quick",
            json={"text": "   "},
            headers=sync_hdr,
        )
        assert resp_empty.status_code == 400
        assert resp_empty.json()["error"]["code"] == "VALIDATION_ERROR"

        resp_bin = await c_sync.post(
            "/api/sync/ingest-quick",
            files={"file": ("bad.bin", b"\x00\x01\x02\x03not-image", "application/octet-stream")},
            headers=sync_hdr,
        )
        assert resp_bin.status_code == 400
        assert resp_bin.json()["error"]["code"] == "VALIDATION_ERROR"

        # 7. 双账号 RLS 隔离：拿 A 的 token 传 B 的 person_id -> 404；B 查不到 A 投喂的材料
        resp_cross_pid = await c_sync.post(
            "/api/sync/ingest-quick",
            json={"text": "越权测试", "person_id": pid_b},
            headers=sync_hdr,
        )
        assert resp_cross_pid.status_code == 404
        assert resp_cross_pid.json()["error"]["code"] == "NOT_FOUND"

        assert (await cb.get(f"/api/raw-inputs/{body['raw_input_id']}")).status_code == 404

        # 核验落库 source_channel == 'pc_sync'
        async with rls_session(user_a.id) as session:
            row = (
                await session.execute(
                    select(RawInput).where(RawInput.id == body["raw_input_id"])
                )
            ).scalar_one()
            assert row.source_channel == "pc_sync"
            assert row.person_id == pid_a

        # 8. 远程吊销设备后 X-Sync-Token 立即 401
        rev = await ca.delete(f"/api/sync/devices/{dev_id}", headers=csrf_headers(csrf_a))
        assert rev.status_code == 200
        resp_revoked = await c_sync.post(
            "/api/sync/ingest-quick",
            json={"text": "吊销后应被拒"},
            headers=sync_hdr,
        )
        assert resp_revoked.status_code == 401


async def test_sync_ingest_quick_rejects_oversized_file(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """上传超过 10MB 的文件返回 413 FILE_TOO_LARGE。"""
    async with new_client() as ca, new_client() as c_sync:
        csrf_a = await login(ca, single_user)
        created = await ca.post(
            "/api/sync/devices",
            json={"name": "iOS 快捷指令", "sync_scope": "all"},
            headers=csrf_headers(csrf_a),
        )
        assert created.status_code == 201
        token = created.json()["data"]["token"]

        oversized = b"a" * (10 * 1024 * 1024 + 16)
        resp = await c_sync.post(
            "/api/sync/ingest-quick",
            files={"file": ("huge.txt", oversized, "text/plain")},
            headers={"X-Sync-Token": token},
        )
        assert resp.status_code == 413
        assert resp.json()["error"]["code"] == "FILE_TOO_LARGE"
        # 确保是有效 httpx 响应
        assert isinstance(resp, httpx.Response)


async def test_sync_ingest_quick_concurrent_dedup_race_atomic_enqueue_and_mixed_filename(
    single_user: Account,
    upload_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-5 & P2-5 回归：并发去重竞态不 500、入队失败原子回滚、图文混传不复用图片文件名。"""
    from sqlalchemy.exc import IntegrityError

    from app.models.sync_device import SyncDevice
    from app.services import sync as sync_service

    monkeypatch.setattr(settings, "embedding_api_key", SecretStr(""))

    async def fake_drain(_user_id: int) -> None:
        return None

    monkeypatch.setattr(job_queue, "drain_user_queue", fake_drain)

    pid = await _create_person(single_user.id, "周总")
    async with new_client() as ca, new_client() as c_sync:
        csrf = await login(ca, single_user)
        created = await ca.post(
            "/api/sync/devices",
            json={"name": "回归测试设备", "sync_scope": "all"},
            headers=csrf_headers(csrf),
        )
        assert created.status_code == 201
        device_id = created.json()["data"]["id"]
        token = created.json()["data"]["token"]

        # 1. P2-5: 图文混传 multipart -> screenshot 用 shot.png，text 不复用 shot.png
        resp_mix = await c_sync.post(
            "/api/sync/ingest-quick",
            files={"image": ("shot.png", PNG_1PX, "image/png")},
            data={"text": "周总 10:00\n周末约球", "person_id": str(pid), "source": "ios_shortcut"},
            headers={"X-Sync-Token": token},
        )
        assert resp_mix.status_code == 200, resp_mix.text
        mix_ids = resp_mix.json()["data"]["raw_input_ids"]
        assert len(mix_ids) == 2

        async with rls_session(single_user.id) as session:
            rows = (
                await session.execute(select(RawInput).where(RawInput.id.in_(mix_ids)))
            ).scalars().all()
            by_kind = {r.kind: r for r in rows}
            assert by_kind["screenshot"].original_filename == "shot.png"
            assert by_kind["text"].original_filename != "shot.png"
            assert (by_kind["text"].original_filename or "").startswith("quick-ios_shortcut")
            existing_img_id = by_kind["screenshot"].id

        # 2. P1-5(a): 并发截图去重竞态 -> 首次查询未命中但 flush 撞唯一约束
        # -> 回滚并复用已有 RawInput，绝不返回 500
        async with rls_session(single_user.id) as session:
            device = await session.get(SyncDevice, device_id)
            assert device is not None

            real_execute = session.execute
            call_state = {"dedup_checks": 0}

            async def racing_execute(stmt: object, *args: object, **kwargs: object) -> object:
                sql_text = str(stmt)
                if "file_hash" in sql_text and call_state["dedup_checks"] == 0:
                    call_state["dedup_checks"] += 1

                    class _EmptyRes:
                        @staticmethod
                        def scalar_one_or_none() -> None:
                            return None

                    return _EmptyRes()
                return await real_execute(stmt, *args, **kwargs)

            monkeypatch.setattr(session, "execute", racing_execute)
            race_res = await sync_service.ingest_quick(
                session,
                single_user.id,
                device,
                file_bytes=PNG_1PX,
                filename="dup_race.png",
                source="ios_shortcut",
            )
            assert race_res.raw_input_id == existing_img_id
            assert race_res.queued_targets == []

        # 3. P1-5(b): 入队失败必须与 RawInput 同事务原子回滚（不留 pending 脏行，不留孤儿文件）
        png_2 = PNG_1PX + b"\x00"  # 合法 PNG 尾部追加 1 字节形成新 hash
        before_files = list(upload_dir.rglob("*"))

        async def broken_enqueue(*_args: object, **_kwargs: object) -> int:
            raise RuntimeError("simulated queue failure")

        monkeypatch.setattr(job_queue, "enqueue_extraction_targets", broken_enqueue)
        async with rls_session(single_user.id) as session:
            device = await session.get(SyncDevice, device_id)
            assert device is not None
            before_count = len((await session.execute(select(RawInput))).scalars().all())
            with pytest.raises(RuntimeError, match="simulated queue failure"):
                await sync_service.ingest_quick(
                    session,
                    single_user.id,
                    device,
                    file_bytes=png_2,
                    filename="orphan_check.png",
                    source="ios_shortcut",
                )
            after_count = len((await session.execute(select(RawInput))).scalars().all())
            assert after_count == before_count
            assert not isinstance(broken_enqueue, IntegrityError)
        after_files = list(upload_dir.rglob("*"))
        assert len([p for p in after_files if p.is_file()]) == len(
            [p for p in before_files if p.is_file()]
        )
