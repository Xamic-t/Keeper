"""归属待定材料指定人：改材料 + 改对话片段归属。

覆盖评审 P1-2 的后端部分（`POST /api/raw-inputs/{id}/assign` 的 service 逻辑）。
需要真实 Postgres。
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.errors import AppError, ErrorCode
from app.models.fact import Fact
from app.models.input import ChatSegment, RawInput
from app.models.relationship import Relationship
from app.services import extract as extract_service
from app.services import ingest as ingest_service
from app.services import person as person_service
from app.services.person import create_person
from app.services.vision import ModelReply, vision
from tests.conftest import Account, rls_session


async def _person(user: Account, nickname: str = "王姐") -> int:
    async with rls_session(user.id) as session:
        summary = await create_person(session, user.id, nickname=nickname, roles=["ge_jie"])
    assert summary.person.id is not None
    return summary.person.id


async def test_assign_person_sets_raw_input_and_segments(single_user: Account) -> None:
    person_id = await _person(single_user)

    async with rls_session(single_user.id) as session:
        raw = RawInput(user_id=single_user.id, kind="screenshot", status="done")
        session.add(raw)
        await session.flush()
        session.add(
            ChatSegment(
                user_id=single_user.id,
                raw_input_id=raw.id,
                person_id=None,
                speaker="me",
                content="在吗",
                seq=0,
            )
        )
        await session.commit()
        raw_id = raw.id

    async with rls_session(single_user.id) as session:
        await ingest_service.assign_person(session, raw_id, single_user.id, person_id)

    async with rls_session(single_user.id) as session:
        raw = await session.get(RawInput, raw_id)
        segment = (
            await session.execute(select(ChatSegment).where(ChatSegment.raw_input_id == raw_id))
        ).scalar_one()
        assert raw.person_id == person_id
        assert segment.person_id == person_id


async def test_assign_person_unknown_person_returns_404(single_user: Account) -> None:
    async with rls_session(single_user.id) as session:
        raw = RawInput(user_id=single_user.id, kind="text", status="done", raw_text="x")
        session.add(raw)
        await session.commit()
        raw_id = raw.id

    async with rls_session(single_user.id) as session:
        with pytest.raises(AppError) as error:
            await ingest_service.assign_person(session, raw_id, single_user.id, 999_999_999)

    assert error.value.code is ErrorCode.NOT_FOUND


async def test_extract_forced_person_overrides_model_guess(
    single_user: Account, monkeypatch
) -> None:
    """模型还是判不出是谁时，强制归属也要生效，事实落到指定的人头上。"""
    person_id = await _person(single_user)

    async with rls_session(single_user.id) as session:
        raw = RawInput(user_id=single_user.id, kind="text", status="done", raw_text="王姐喜欢喝茶")
        session.add(raw)
        await session.commit()
        raw_id = raw.id

    parsed = {
        "person_id": None,  # 模型没判出来
        "is_chat": True,
        "segments": [],
        "facts": [
            {
                "content": "喜欢喝茶",
                "category": "preference",
                "confidence": 0.9,
                "evidence": "他说最近都在喝单丛",
            }
        ],
        "events": [],
        "ledgers": [],
    }

    async def _fake_extract(**kwargs):
        return ModelReply(parsed=parsed, raw="{}", provider="test", model="test")

    monkeypatch.setattr(vision, "extract", _fake_extract)

    await extract_service.extract_from_raw_input(raw_id, single_user.id, forced_person_id=person_id)

    async with rls_session(single_user.id) as session:
        raw = await session.get(RawInput, raw_id)
        facts = list(
            (await session.execute(select(Fact).where(Fact.source_id == raw_id))).scalars().all()
        )
        assert raw.person_id == person_id
        assert len(facts) == 1
        assert facts[0].person_id == person_id


async def _last_interaction(user_id: int, person_id: int) -> datetime | None:
    async with rls_session(user_id) as session:
        rel = (
            await session.execute(select(Relationship).where(Relationship.person_id == person_id))
        ).scalar_one()
        return rel.last_interaction_at


async def test_extract_advances_last_interaction_from_max_said_at_and_never_regresses(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """抽取解析出归属人时推进 last_interaction_at：优先取 max(said_at)，更早的材料不倒退。"""
    person_id = await _person(single_user, "陈总")
    t1 = datetime(2026, 5, 1, 10, 0, tzinfo=UTC)
    t2 = datetime(2026, 5, 3, 18, 30, tzinfo=UTC)
    older = datetime(2026, 4, 20, 9, 0, tzinfo=UTC)

    async with rls_session(single_user.id) as session:
        raw_new = RawInput(user_id=single_user.id, kind="screenshot", status="pending")
        raw_old = RawInput(user_id=single_user.id, kind="screenshot", status="pending")
        session.add_all([raw_new, raw_old])
        await session.commit()
        raw_new_id, raw_old_id = raw_new.id, raw_old.id
    assert raw_new_id is not None and raw_old_id is not None

    async def _extract_new(**kwargs: object) -> ModelReply:
        return ModelReply(
            parsed={
                "person_id": person_id,
                "is_chat": True,
                "segments": [
                    {"speaker": "other", "content": "早安", "said_at": t1.isoformat()},
                    {"speaker": "me", "content": "晚上聊", "said_at": t2.isoformat()},
                ],
                "facts": [],
                "events": [],
                "ledgers": [],
            },
            raw="{}",
            provider="test",
            model="test",
        )

    monkeypatch.setattr(vision, "extract", _extract_new)
    await extract_service.extract_from_raw_input(raw_new_id, single_user.id)
    assert await _last_interaction(single_user.id, person_id) == t2

    async def _extract_old(**kwargs: object) -> ModelReply:
        return ModelReply(
            parsed={
                "person_id": person_id,
                "is_chat": True,
                "segments": [
                    {"speaker": "other", "content": "更早的聊天", "said_at": older.isoformat()},
                ],
                "facts": [],
                "events": [],
                "ledgers": [],
            },
            raw="{}",
            provider="test",
            model="test",
        )

    monkeypatch.setattr(vision, "extract", _extract_old)
    await extract_service.extract_from_raw_input(raw_old_id, single_user.id)
    assert await _last_interaction(single_user.id, person_id) == t2


async def test_extract_falls_back_to_raw_input_created_at_when_no_said_at(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无 segment.said_at（含新建 pending 人）时兜底用 raw_inputs.created_at。"""
    created = datetime(2026, 6, 10, 12, 0, tzinfo=UTC)
    async with rls_session(single_user.id) as session:
        raw = RawInput(
            user_id=single_user.id,
            kind="text",
            raw_text="新认识林哥",
            status="pending",
            created_at=created,
        )
        session.add(raw)
        await session.commit()
        raw_id = raw.id
    assert raw_id is not None

    async def _extract_pending(**kwargs: object) -> ModelReply:
        return ModelReply(
            parsed={
                "person_id": None,
                "detected_name": "林哥",
                "detected_name_confidence": 0.9,
                "is_chat": True,
                "segments": [{"speaker": "other", "content": "你好", "said_at": None}],
                "facts": [],
                "events": [],
                "ledgers": [],
            },
            raw="{}",
            provider="test",
            model="test",
        )

    monkeypatch.setattr(vision, "extract", _extract_pending)
    await extract_service.extract_from_raw_input(raw_id, single_user.id)

    async with rls_session(single_user.id) as session:
        refreshed = await session.get(RawInput, raw_id)
        assert refreshed is not None and refreshed.person_id is not None
        resolved_person_id = refreshed.person_id

    assert await _last_interaction(single_user.id, resolved_person_id) == created


async def test_assign_person_advances_last_interaction_and_respects_rls(
    two_users: tuple[Account, Account],
) -> None:
    """指派归属人时推进 last_interaction_at（优先 max(said_at)，兜底 created_at），且 RLS 隔离。"""
    user_a, user_b = two_users
    person_id = await _person(user_a, "周姐")
    seg_t1 = datetime(2026, 7, 1, 9, 0, tzinfo=UTC)
    seg_t2 = datetime(2026, 7, 2, 15, 0, tzinfo=UTC)
    older_created = datetime(2026, 6, 1, 8, 0, tzinfo=UTC)
    newer_created = datetime(2026, 7, 10, 20, 0, tzinfo=UTC)

    async with rls_session(user_a.id) as session:
        raw_with_segs = RawInput(
            user_id=user_a.id, kind="screenshot", status="done", created_at=older_created
        )
        raw_older = RawInput(
            user_id=user_a.id, kind="text", status="done", created_at=older_created
        )
        raw_newer_fallback = RawInput(
            user_id=user_a.id, kind="text", status="done", created_at=newer_created
        )
        session.add_all([raw_with_segs, raw_older, raw_newer_fallback])
        await session.flush()
        session.add_all(
            [
                ChatSegment(
                    user_id=user_a.id,
                    raw_input_id=raw_with_segs.id,
                    person_id=None,
                    speaker="other",
                    content="第一句",
                    said_at=seg_t1,
                    seq=0,
                ),
                ChatSegment(
                    user_id=user_a.id,
                    raw_input_id=raw_with_segs.id,
                    person_id=None,
                    speaker="me",
                    content="第二句",
                    said_at=seg_t2,
                    seq=1,
                ),
            ]
        )
        await session.commit()
        id_segs, id_old, id_new = raw_with_segs.id, raw_older.id, raw_newer_fallback.id
    assert id_segs is not None and id_old is not None and id_new is not None

    # 1) 有 said_at → 取 max(said_at)
    async with rls_session(user_a.id) as session:
        await ingest_service.assign_person(session, id_segs, user_a.id, person_id)
    assert await _last_interaction(user_a.id, person_id) == seg_t2

    # 2) 更早的材料 → 不倒退
    async with rls_session(user_a.id) as session:
        await ingest_service.assign_person(session, id_old, user_a.id, person_id)
    assert await _last_interaction(user_a.id, person_id) == seg_t2

    # 3) 更新的无 said_at 材料 → 兜底用 created_at 推进
    async with rls_session(user_a.id) as session:
        await ingest_service.assign_person(session, id_new, user_a.id, person_id)
    assert await _last_interaction(user_a.id, person_id) == newer_created

    # 4) RLS 隔离：用户 B 调用 advance_last_interaction 无法改动用户 A 的关系
    async with rls_session(user_b.id) as session:
        await person_service.advance_last_interaction(
            session, person_id, newer_created + timedelta(days=30)
        )
        await session.commit()
    assert await _last_interaction(user_a.id, person_id) == newer_created
