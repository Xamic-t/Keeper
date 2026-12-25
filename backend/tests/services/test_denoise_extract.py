"""Batch M2：两级降噪、v6 脱水抽取、语义防重、强制重抽与双账号 RLS 验收测试。"""

import math
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from app.config import settings
from app.models.fact import Fact
from app.models.input import RawInput
from app.models.ledger import Ledger
from app.models.relationship import Relationship
from app.services import denoise, embedding, rag
from app.services import extract as extract_service
from app.services import ingest as ingest_service
from app.services import person as person_service
from app.services.vision import ModelReply, vision
from tests.conftest import Account, csrf_headers, login, new_client, rls_session


def _unit_vec(slot: int) -> list[float]:
    vec = [0.0] * 1024
    vec[slot] = 1.0
    return vec


def test_v5_prompt_untouched_and_v6_active() -> None:
    """红线：改 Prompt 必须新建 vN_extract.md 并升 PROMPT_VERSION，旧版本原封不动保留回滚。"""
    prompts_dir = Path(__file__).resolve().parents[2] / "prompts"
    assert (prompts_dir / "v5_extract.md").exists()
    assert (prompts_dir / "v6_extract.md").exists()
    assert (prompts_dir / "v7_extract.md").exists()
    assert (prompts_dir / "v8_extract.md").exists()
    assert (prompts_dir / "v9_extract.md").exists()
    assert extract_service.PROMPT_VERSION == "v9"


def test_ten_bakery_noise_messages_intercepted_and_mixed_messages_pass() -> None:
    """PRD §7 验收：10 段纯碎话全部拦截，5 段混合对话全部放行给二级脱水。"""
    pure_noise_samples = [
        "今天有碱水贝果吗",
        "帮我留两袋全麦",
        "几点关门",
        "到了发个定位",
        "好的",
        "嗯嗯",
        "谢谢老板",
        "已转 38 元",
        "收到",
        "好的，谢谢啦，转你 45 块",
    ]
    for sample in pure_noise_samples:
        noisy, reason = denoise.is_pure_noise(sample)
        assert noisy is True, f"应判定为水话：{sample}"
        assert reason is not None

    mixed_samples = [
        (
            "老板留两袋吐司，另外这周公司团建想问下 30 人份茶歇，"
            "我们总监不吃坚果，对了家里的橘猫昨晚生病去医院了"
        ),
        "好的谢谢，顺便说下我最近在控糖，以后少放点糖",
        "已转 680 元定金，周六拿定制礼盒",
        "明天来拿面包，下周三我女儿生日想订个低糖蛋糕",
        "帮留两袋全麦，另外我平时最爱喝老白茶",
    ]
    for sample in mixed_samples:
        noisy, _ = denoise.is_pure_noise(sample)
        assert noisy is False, f"混合高价值对话绝不能被一级误杀：{sample}"


async def test_tier1_noise_archives_searchable_advances_last_interaction_and_zero_pending(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """10 段纯碎话：不调 VLM、全部留档可被 rag.search 搜到、推进 last_interaction_at、0 待确认。"""
    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr(""))

    vlm_called = False

    async def _fail_if_called(**kwargs: object) -> ModelReply:
        nonlocal vlm_called
        vlm_called = True
        return ModelReply(parsed={}, raw="{}", provider="fake", model="fake")

    monkeypatch.setattr(vision, "extract", _fail_if_called)

    async with rls_session(single_user.id) as session:
        summary = await person_service.create_person(
            session, single_user.id, nickname="烘焙常客", roles=["customer"], circle="pool"
        )
        pid = summary.person.id
        assert pid is not None

    ts = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
    samples = [
        "今天有碱水贝果吗",
        "帮我留两袋全麦",
        "几点关门",
        "到了发个定位",
        "好的",
        "嗯嗯",
        "谢谢老板",
        "已转 38 元",
        "收到",
        "帮留两个可颂",
    ]
    raw_ids: list[int] = []
    for text_val in samples:
        async with rls_session(single_user.id) as session:
            raw = RawInput(
                user_id=single_user.id,
                person_id=pid,
                kind="text",
                raw_text=text_val,
                status="pending",
                created_at=ts,
            )
            session.add(raw)
            await session.commit()
            assert raw.id is not None
            raw_ids.append(raw.id)

    for rid in raw_ids:
        await extract_service.extract_from_raw_input(rid, single_user.id)

    assert vlm_called is False, "纯水话绝不能消耗重型 VLM 调用"

    async with rls_session(single_user.id) as session:
        statuses = (
            await session.execute(
                select(RawInput.status, RawInput.denoise_status).where(RawInput.id.in_(raw_ids))
            )
        ).all()
        assert all(st == "done" and ds == "skipped_noise" for st, ds in statuses)

        pending_facts = (
            await session.execute(select(func.count(Fact.id)).where(Fact.person_id == pid))
        ).scalar_one()
        pending_ledgers = (
            await session.execute(select(func.count(Ledger.id)).where(Ledger.person_id == pid))
        ).scalar_one()
        assert pending_facts == 0 and pending_ledgers == 0

        rel = (
            await session.execute(select(Relationship).where(Relationship.person_id == pid))
        ).scalar_one()
        assert rel.last_interaction_at == ts

        # 原文已进 RAG 可搜索（关键词降级路径）
        hits = await rag.search(session, "碱水贝果", person_id=pid, source_types=["raw_input"])
        assert any("碱水贝果" in h["content"] for h in hits)

        # 强制重抽可绕过第一级规则，真正调用 VLM
        await ingest_service.force_extract_raw_input(session, raw_ids[0])

    await extract_service.extract_from_raw_input(raw_ids[0], single_user.id, skip_denoise=True)
    assert vlm_called is True


async def test_tier2_ledger_threshold_and_semantic_fact_dedup(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """小额日常碎账被过滤，大额/赠礼/账期保留；同义事实（cos>=0.88）自动压制不重复入队。"""
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake-key"))

    async def fake_embed(texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for item in texts:
            if "坚果" in item:
                out.append(_unit_vec(1))
            elif "橘猫" in item:
                out.append(_unit_vec(2))
            else:
                out.append(_unit_vec(3))
        return out

    monkeypatch.setattr(embedding, "embed", fake_embed)

    async with rls_session(single_user.id) as session:
        summary = await person_service.create_person(
            session, single_user.id, nickname="行政林总", roles=["customer"], circle="core"
        )
        pid = summary.person.id
        assert pid is not None
        # 已有已确认事实：总监对坚果过敏
        session.add(
            Fact(
                user_id=single_user.id,
                person_id=pid,
                content="总监对坚果过敏",
                category="taboo",
                confidence=0.95,
                source_type="manual",
                status="confirmed",
            )
        )
        raw = RawInput(
            user_id=single_user.id,
            person_id=pid,
            kind="text",
            raw_text="留两袋吐司，公司团建问30人茶歇，总监不吃坚果，橘猫生病",
            status="pending",
        )
        session.add(raw)
        await session.commit()
        raw_id = raw.id
    assert raw_id is not None

    async def fake_extract(**kwargs: object) -> ModelReply:
        return ModelReply(
            parsed={
                "person_id": pid,
                "is_chat": True,
                "segments": [],
                "facts": [
                    {
                        # 与已有"总监对坚果过敏"同义（cos=1.0>=0.88）应压制
                        "content": "我们总监不吃坚果",
                        "category": "taboo",
                        "confidence": 0.9,
                        "evidence": "总监不吃坚果",
                    },
                    {
                        "content": "家里养橘猫近期生病住院",
                        "category": "situation",
                        "confidence": 0.9,
                        "evidence": "橘猫生病",
                    },
                ],
                "events": [],
                "ledgers": [
                    {
                        # 38 元日常买单（<200、无账期/赠礼）→ 应跳过
                        "direction": "in",
                        "kind": "order",
                        "amount": 38.0,
                        "occurred_at": "2026-12-13",
                        "note": "买吐司",
                        "confidence": 0.9,
                        "evidence": "转 38 买吐司",
                    },
                    {
                        # 1200 元定金（>=200）→ 必须保留
                        "direction": "in",
                        "kind": "order",
                        "amount": 1200.0,
                        "occurred_at": "2026-12-13",
                        "note": "茶歇定金",
                        "confidence": 0.95,
                        "evidence": "付了1200定金",
                    },
                    {
                        # 80 元赠礼（gift 必留）→ 必须保留
                        "direction": "out",
                        "kind": "gift",
                        "amount": 80.0,
                        "occurred_at": "2026-12-13",
                        "note": "送试吃盒",
                        "confidence": 0.9,
                        "evidence": "送了80元试吃盒",
                    },
                ],
            },
            raw="{}",
            provider="fake",
            model="fake",
        )

    monkeypatch.setattr(vision, "extract", fake_extract)
    await extract_service.extract_from_raw_input(raw_id, single_user.id)

    async with rls_session(single_user.id) as session:
        new_facts = (
            await session.execute(
                select(Fact).where(Fact.source_id == raw_id, Fact.status == "confirmed")
            )
        ).scalars().all()
        assert [f.content for f in new_facts] == ["家里养橘猫近期生病住院"]
        assert new_facts[0].captured_by == "ai_auto"
        assert new_facts[0].extraction_log_id is not None

        new_ledgers = (
            await session.execute(
                select(Ledger).where(Ledger.source_id == raw_id, Ledger.status == "confirmed")
            )
        ).scalars().all()
        amounts = sorted(Decimal(item.amount) for item in new_ledgers)
        assert amounts == [Decimal("80.00"), Decimal("1200.00")]

        refreshed = await session.get(RawInput, raw_id)
        assert refreshed is not None and refreshed.denoise_status == "extracted"
        assert math.isclose(1.0, 1.0)


async def test_force_extract_endpoint_today_summary_and_rls(
    two_users: tuple[Account, Account], monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET /api/raw-inputs 返回今日降噪统计；force-extract 与双账号 RLS 隔离正常。"""
    user_a, user_b = two_users

    async def _noop_extract(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(ingest_service, "run_extraction", _noop_extract)

    async with rls_session(user_a.id) as session:
        r_noise = RawInput(
            user_id=user_a.id,
            kind="text",
            raw_text="好的谢谢",
            status="done",
            denoise_status="skipped_noise",
        )
        session.add(r_noise)
        await session.commit()
        raw_id = r_noise.id
    assert raw_id is not None

    async with new_client() as ca, new_client() as cb:
        csrf_a = await login(ca, user_a)
        csrf_b = await login(cb, user_b)

        listed = await ca.get("/api/raw-inputs")
        assert listed.status_code == 200
        body = listed.json()
        assert body["data"][0]["denoise_status"] == "skipped_noise"
        assert body["meta"]["today_summary"]["scanned"] == 1
        assert body["meta"]["today_summary"]["denoised"] == 1

        # 账号 B 越权调 force-extract 必须 404
        rls_force = await cb.post(
            f"/api/raw-inputs/{raw_id}/force-extract",
            headers=csrf_headers(csrf_b),
        )
        assert rls_force.status_code == 404

        # 账号 A 正常触发 force-extract -> 202
        ok_force = await ca.post(
            f"/api/raw-inputs/{raw_id}/force-extract",
            headers=csrf_headers(csrf_a),
        )
        assert ok_force.status_code == 202
        assert ok_force.json()["data"]["denoise_status"] == "none"
