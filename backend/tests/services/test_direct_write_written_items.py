"""Stage 2 后端契约测试：全量直写 confirmed、记忆 2.0 冲突消解、written_items 与单条/整批秒撤。"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app.models.event import Event
from app.models.fact import Fact
from app.models.input import RawInput
from app.models.ledger import Ledger
from app.models.log import ExtractionLog
from app.services import confirm as confirm_service
from app.services import extract as extract_service
from app.services import person as person_service
from app.services.vision import ModelReply, vision
from tests.conftest import Account, csrf_headers, login, rls_session

# ── 1. 纯内存单测（零 DB 依赖）────────────────────────────────


def test_build_written_items_marks_high_risk_and_schema() -> None:
    facts = [
        Fact(
            id=11,
            user_id=1,
            person_id=7,
            content="对海鲜严重过敏",
            category="taboo",
            confidence=0.95,
            source_type="text",
            status="confirmed",
        ),
        Fact(
            id=12,
            user_id=1,
            person_id=7,
            content="喜欢喝老白茶",
            category="preference",
            confidence=0.9,
            source_type="text",
            status="confirmed",
        ),
    ]
    events = [
        Event(
            id=21,
            user_id=1,
            person_id=7,
            type="birthday",
            title="王总生日",
            occurs_on=date(2026, 8, 18),
            status="confirmed",
        ),
        Event(
            id=22,
            user_id=1,
            person_id=7,
            type="custom",
            title="下周三汇报方案",
            occurs_on=date(2026, 9, 2),
            status="confirmed",
        ),
    ]
    ledgers = [
        Ledger(
            id=31,
            user_id=1,
            person_id=7,
            direction="out",
            kind="gift",
            amount=Decimal("680.00"),
            occurred_at=date(2026, 8, 15),
            note="白茶礼盒",
            status="confirmed",
        )
    ]

    items = extract_service.build_written_items(
        facts, events, ledgers, person_names={7: "王总"}
    )
    assert len(items) == 5

    required_keys = {
        "entity_type",
        "id",
        "person_id",
        "person_name",
        "category",
        "is_high_risk",
        "summary",
    }
    for item in items:
        assert set(item.keys()) == required_keys
        assert item["person_id"] == 7
        assert item["person_name"] == "王总"

    by_key = {(item["entity_type"], item["id"]): item for item in items}
    assert by_key[("fact", 11)]["is_high_risk"] is True
    assert by_key[("fact", 11)]["category"] == "taboo"
    assert by_key[("fact", 12)]["is_high_risk"] is False
    assert by_key[("event", 21)]["is_high_risk"] is True
    assert by_key[("event", 22)]["is_high_risk"] is False
    assert by_key[("ledger", 31)]["is_high_risk"] is True
    assert "680.00" in by_key[("ledger", 31)]["summary"]


def test_parse_result_enforces_evidence_and_attribution_redlines() -> None:
    raw = {
        "person_id": 9999,  # 不在候选人里，必须丢弃置 None
        "is_chat": True,
        "facts": [
            {
                "content": "没有依据的猜测",
                "category": "preference",
                "confidence": 0.9,
                "evidence": "",
            },
            {
                "content": "有依据的事实",
                "category": "taboo",
                "confidence": 0.95,
                "evidence": "千万别提酒，我酒精过敏",
            },
        ],
        "events": [
            {
                "type": "birthday",
                "title": "无依据生日",
                "occurs_on": "2026-10-01",
                "confidence": 0.9,
                "evidence": "",
            }
        ],
        "ledgers": [
            {
                "direction": "out",
                "kind": "gift",
                "amount": "500",
                "occurred_at": "2026-10-01",
                "confidence": 0.9,
                "evidence": "",
            }
        ],
    }
    res = extract_service.parse_result(
        raw,
        [{"id": 1, "nickname": "张总", "aliases": []}],
        source_text="千万别提酒，我酒精过敏",
    )
    assert res.person_id is None
    assert len(res.facts) == 1
    assert res.facts[0].content == "有依据的事实"
    assert res.events == []
    assert res.ledgers == []


@pytest.mark.asyncio
async def test_harness_path_preserves_and_propagates_written_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-1：Harness 路径（/actions -> harness -> assistant_stream）透传 written_items。"""
    from app.api.assistant import ActionResultOut
    from app.services import assistant_stream, conversation, harness

    sample_item = {
        "entity_type": "fact",
        "id": 99,
        "person_id": 7,
        "person_name": "王总",
        "category": "taboo",
        "is_high_risk": True,
        "summary": "忌讳迟到",
    }
    action_out = ActionResultOut(
        type="add_fact",
        ok=True,
        summary="已记下：王总 · 忌讳迟到",
        ref_id=99,
        meta={"written_items": [sample_item]},
    )
    raw_json = action_out.model_dump_json()
    extracted = harness._written_items_from_result(raw_json)
    assert extracted == [sample_item]

    async def _fake_recent_dialogue(user_id: int, turns: int = 4) -> str:
        return ""

    recorded: dict[str, object] = {}

    async def _fake_record_exchange(
        user_id: int,
        *,
        user_text: str,
        assistant_text: str,
        steps: list[dict[str, object]] | None = None,
    ) -> tuple[int, int]:
        recorded["steps"] = steps
        return (1, 2)

    async def _fake_stream_turn(user_id: int, task: str, *, session_id: str | None = None):
        yield {
            "type": "tool_call",
            "tool": "keeper_add_fact",
            "label": "记事实",
            "args": {"person": "王总", "content": "忌讳迟到", "category": "taboo"},
            "callId": "c1",
        }
        yield {
            "type": "tool_result",
            "tool": "keeper_add_fact",
            "label": "记事实",
            "ok": True,
            "business_ok": True,
            "reason": None,
            "summary": "已记下：王总 · 忌讳迟到",
            "callId": "c1",
            "ms": 12,
            "written_items": extracted,
        }
        yield {"type": "final", "text": "已为你记下王总的忌讳。"}

    monkeypatch.setattr(conversation, "recent_dialogue", _fake_recent_dialogue)
    monkeypatch.setattr(conversation, "record_exchange", _fake_record_exchange)
    monkeypatch.setattr(harness, "stream_turn", _fake_stream_turn)

    events = [
        ev
        async for ev in assistant_stream._harness_events(
            1, "记一下王总忌讳迟到", run_id="run-1"
        )
    ]
    final_ev = next(ev for ev in events if ev["type"] == "final")
    assert final_ev["written_items"] == [sample_item]
    persisted_steps = recorded["steps"]
    assert isinstance(persisted_steps, list) and len(persisted_steps) == 1
    assert persisted_steps[0]["meta"]["written_items"] == [sample_item]


# ── 2. 数据库集成与 API 契约测试（直写 + 冲突消解 + 1 秒撤销）──────


async def test_persist_direct_write_conflict_resolution_and_undo(
    client: httpx.AsyncClient, single_user: Account
) -> None:
    async with rls_session(single_user.id) as session:
        summary = await person_service.create_person(
            session, single_user.id, nickname="李总", roles=["decision_maker"]
        )
        person_id = int(summary.person.id or 0)

        # 先埋入一条旧习惯 + 一条硬禁忌（硬禁忌绝不可被覆盖）
        old_habit = Fact(
            user_id=single_user.id,
            person_id=person_id,
            content="平时爱喝咖啡和美式",
            category="preference",
            confidence=0.9,
            source_type="manual",
            status="confirmed",
        )
        existing_taboo = Fact(
            user_id=single_user.id,
            person_id=person_id,
            content="对花生严重过敏",
            category="taboo",
            confidence=0.98,
            source_type="manual",
            status="confirmed",
        )
        raw_input = RawInput(
            user_id=single_user.id,
            person_id=person_id,
            kind="text",
            raw_text="李总现在戒咖啡改喝白茶了，忌讳迟到，10月8号生日，送了他一盒600元白茶",
            status="done",
        )
        session.add_all([old_habit, existing_taboo, raw_input])
        await session.flush()

        ext_log = ExtractionLog(
            user_id=single_user.id,
            raw_input_id=raw_input.id,
            model_name="fake",
            prompt_version="v9",
        )
        session.add(ext_log)
        await session.flush()
        log_id = int(ext_log.id or 0)
        old_habit_id = int(old_habit.id or 0)
        existing_taboo_id = int(existing_taboo.id or 0)
        raw_input_id = int(raw_input.id or 0)

        draft = extract_service.ExtractionResult(
            person_id=person_id,
            facts=[
                extract_service.FactDraft(
                    content="现在戒咖啡改喝白茶",
                    category="preference",
                    confidence=0.92,
                    evidence="李总现在戒咖啡改喝白茶了",
                    half_life_days=180,
                ),
                extract_service.FactDraft(
                    content="开会非常忌讳迟到",
                    category="taboo",
                    confidence=0.95,
                    evidence="忌讳迟到",
                    half_life_days=540,
                ),
            ],
            events=[
                extract_service.EventDraft(
                    type="birthday",
                    title="李总生日",
                    occurs_on=date(2026, 10, 8),
                    confidence=0.95,
                    evidence="10月8号生日",
                )
            ],
            ledgers=[
                extract_service.LedgerDraft(
                    direction="out",
                    kind="gift",
                    amount=Decimal("600.00"),
                    occurred_at=date(2026, 10, 1),
                    confidence=0.9,
                    evidence="送了他一盒600元白茶",
                    note="白茶礼盒",
                )
            ],
        )

        await extract_service.persist_candidates(
            session,
            user_id=single_user.id,
            raw_input_id=raw_input_id,
            person_id=person_id,
            result=draft,
            source_type="text",
            extraction_log_id=log_id,
        )
        ext_log.parsed_output = {
            "person_id": person_id,
            "auto_applied_count": draft.auto_applied_count,
            **draft.applied_summary,
        }
        session.add(ext_log)
        await session.commit()

        # 校验：全量 confirmed（0 pending），旧习惯被 superseded_by 指向新事实，硬禁忌不受影响
        refreshed_old = await session.get(Fact, old_habit_id)
        refreshed_taboo = await session.get(Fact, existing_taboo_id)
        assert refreshed_old is not None and refreshed_old.superseded_by is not None
        assert refreshed_taboo is not None and refreshed_taboo.superseded_by is None
        new_habit_id = refreshed_old.superseded_by

        pending_facts = (
            await session.execute(select(Fact).where(Fact.status == "pending"))
        ).scalars().all()
        assert pending_facts == []
        assert len(draft.written_items) == 4
        high_risk_types = {
            (i["entity_type"], i["category"]) for i in draft.written_items if i["is_high_risk"]
        }
        assert high_risk_types == {("fact", "taboo"), ("event", "birthday"), ("ledger", "gift")}

    # 接口校验：GET /api/extractions/{log_id} 与 GET /api/raw-inputs/{id} 均暴露 written_items
    csrf = await login(client, single_user)
    detail_resp = await client.get(f"/api/extractions/{log_id}")
    assert detail_resp.status_code == 200
    detail_data = detail_resp.json()["data"]
    assert len(detail_data["written_items"]) == 4
    assert all(item["person_name"] == "李总" for item in detail_data["written_items"])

    raw_resp = await client.get(f"/api/raw-inputs/{raw_input_id}")
    assert raw_resp.status_code == 200
    assert len(raw_resp.json()["data"]["written_items"]) == 4

    # 单条 1 秒撤销新习惯 → 被替代的旧习惯自动恢复 superseded_by=None，且 detail 不再含已撤销条目
    revoke_one = await client.post(
        f"/api/facts/{new_habit_id}/revoke", headers=csrf_headers(csrf)
    )
    assert revoke_one.status_code == 200
    async with rls_session(single_user.id) as session:
        restored_old = await session.get(Fact, old_habit_id)
        assert restored_old is not None and restored_old.superseded_by is None

    after_one_detail = await client.get(f"/api/extractions/{log_id}")
    assert after_one_detail.status_code == 200
    assert len(after_one_detail.json()["data"]["written_items"]) == 3

    # 整批 1 秒撤销剩余条目
    revoke_batch = await client.post(
        f"/api/extractions/{log_id}/revoke", headers=csrf_headers(csrf)
    )
    assert revoke_batch.status_code == 200
    assert revoke_batch.json()["data"]["revoked_facts"] == 1
    assert revoke_batch.json()["data"]["revoked_events"] == 1
    assert revoke_batch.json()["data"]["revoked_ledgers"] == 1

    # 二次确认队列为空（历史兼容端点）
    async with rls_session(single_user.id) as session:
        groups = await confirm_service.list_confirmations(session)
        assert groups == []


async def test_conversation_turn_exposes_written_items_with_high_risk_flags(
    client: httpx.AsyncClient,
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with rls_session(single_user.id) as session:
        await person_service.create_person(
            session, single_user.id, nickname="陈总", roles=["decision_maker"]
        )

    payload = {
        "reply": "已为你记下陈总的忌口与茶礼往来。",
        "actions": [
            {
                "type": "add_fact",
                "person": "陈总",
                "content": "不能吃辣",
                "category": "taboo",
            },
            {
                "type": "create_ledger",
                "person": "陈总",
                "direction": "out",
                "kind": "gift",
                "amount": "800",
                "occurred_on": "2026-10-10",
                "note": "中秋茶礼",
            },
        ],
    }

    async def _fake_converse(messages: list[dict], **kwargs: object) -> ModelReply:
        return ModelReply(
            parsed=payload,
            raw=json.dumps(payload, ensure_ascii=False),
            provider="fake",
            model="fake",
        )

    monkeypatch.setattr(vision, "converse", _fake_converse)
    csrf = await login(client, single_user)
    resp = await client.post(
        "/api/conversation/messages",
        data={"text": "记一下陈总不能吃辣，另外今天送了他 800 元中秋茶礼"},
        headers=csrf_headers(csrf),
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert len(data["written_items"]) == 2
    assert all(item["is_high_risk"] is True for item in data["written_items"])
    assert {item["entity_type"] for item in data["written_items"]} == {"fact", "ledger"}
    assert all(item["person_name"] == "陈总" for item in data["written_items"])
