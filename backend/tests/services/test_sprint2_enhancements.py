"""Sprint 2 能力单测：多图同批串联、v7 抽取/企业态度隔离、事实冲突检测、事件/往来去重、
提取反馈回写、v2 综述渲染、事实原图溯源与双账号 RLS 隔离。
"""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from app.models.event import Event
from app.models.fact import Fact, Tag
from app.models.input import RawInput
from app.models.ledger import Ledger
from app.models.log import ExtractionLog
from app.models.person import Person
from app.models.person_tag import PersonTag
from app.models.profile_field import ProfileField
from app.models.relationship import Relationship
from app.services import confirm as confirm_service
from app.services import denoise, extract, ingest
from app.services import facts as facts_service
from app.services import person as person_service
from app.services import profile as profile_service
from app.services.vision import ModelReply, vision
from tests.conftest import Account, rls_session


def test_find_conflicting_fact_detects_state_update() -> None:
    existing = [
        (10, "structure", "女儿正在上高二"),
        (11, "preference", "喜欢喝白茶"),
        (12, "situation", "中秋礼盒预算500元左右"),
    ]
    assert denoise.find_conflicting_fact("女儿正在上高三", "structure", existing) == 10
    assert denoise.find_conflicting_fact("中秋礼盒预算800元左右", "situation", existing) == 12
    # 完全相同应由查重压制，不算冲突
    assert denoise.find_conflicting_fact("女儿正在上高二", "structure", existing) is None
    # 无关事实不误报冲突
    assert denoise.find_conflicting_fact("平时开车通勤", "structure", existing) is None
    # 跨 category 不误报
    assert denoise.find_conflicting_fact("女儿正在上高三", "mood", existing) is None


def test_v7_prompt_and_tag_hint_parsing() -> None:
    prior = extract.PriorContext(
        person_id=7,
        detected_name="王姐",
        last_segments=[{"speaker": "other", "content": "上回聊的礼盒"}],
    )
    prompt = extract.build_prompt(
        [{"id": 7, "nickname": "王姐", "aliases": [], "subject_type": "person"}],
        "screenshot",
        prior_context=prior,
    )
    assert "上一张同批截图的上下文" in prompt
    assert "上回聊的礼盒" in prompt

    parsed = extract.parse_result(
        {
            "is_chat": True,
            "person_id": 7,
            "facts": [
                {
                    "content": "喜欢喝福鼎老白茶",
                    "category": "preference",
                    "layer": "attitude",
                    "tag_hint": "老白茶",
                    "confidence": 0.9,
                    "evidence": "最近最爱福鼎老白茶",
                },
                {
                    "content": "最近准备出差",
                    "category": "situation",
                    "layer": "behavior",
                    "tag_hint": "出差",
                    "confidence": 0.8,
                    "evidence": "下周去出差",
                },
            ],
        },
        [{"id": 7, "nickname": "王姐"}],
    )
    assert len(parsed.facts) == 2
    assert parsed.facts[0].tag_hint == "老白茶"
    # situation 不保留 tag_hint
    assert parsed.facts[1].tag_hint is None


async def test_batch_extraction_chains_prior_context(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received_priors: list[extract.PriorContext | None] = []

    async def fake_extract(
        raw_input_id: int,
        user_id: int,
        forced_person_id: int | None = None,
        *,
        skip_denoise: bool = False,
        prior_context: extract.PriorContext | None = None,
    ) -> extract.ExtractionResult:
        received_priors.append(prior_context)
        if raw_input_id == 101:
            return extract.ExtractionResult(
                person_id=42,
                detected_name="陈姐",
                is_chat=True,
                segments=[
                    extract.SegmentDraft(speaker="other", content="句1"),
                    extract.SegmentDraft(speaker="me", content="句2"),
                    extract.SegmentDraft(speaker="other", content="句3"),
                    extract.SegmentDraft(speaker="me", content="句4"),
                ],
            )
        return extract.ExtractionResult(person_id=42, detected_name="陈姐", is_chat=True)

    monkeypatch.setattr(extract, "extract_from_raw_input", fake_extract)
    await ingest.run_extraction_batch([101, 102], single_user.id)

    assert len(received_priors) == 2
    assert received_priors[0] is None
    assert received_priors[1] is not None
    assert received_priors[1].person_id == 42
    assert received_priors[1].detected_name == "陈姐"
    assert [s["content"] for s in received_priors[1].last_segments] == ["句2", "句3", "句4"]


async def test_persist_conflicts_company_guard_and_event_ledger_dedup(
    single_user: Account,
) -> None:
    async with rls_session(single_user.id) as session:
        comp = await person_service.create_person(
            session,
            single_user.id,
            nickname="青禾贸易",
            roles=["customer"],
            subject_type="company",
        )
        assert comp.person.id is not None
        pid = comp.person.id

        # 先落一条已确认事实 + 一条事件 + 一条往来
        old_fact = Fact(
            user_id=single_user.id,
            person_id=pid,
            content="年度茶歇预算5000元",
            category="structure",
            layer="meta",
            confidence=0.95,
            source_type="manual",
            status="confirmed",
        )
        session.add(old_fact)
        session.add(
            Event(
                user_id=single_user.id,
                person_id=pid,
                type="payment_due",
                title="货款结款",
                occurs_on=date(2026, 12, 25),
                source_type="manual",
                status="confirmed",
            )
        )
        session.add(
            Ledger(
                user_id=single_user.id,
                person_id=pid,
                direction="in",
                kind="payment",
                amount=Decimal("2000.00"),
                occurred_at=date(2026, 12, 10),
                source_type="manual",
                status="confirmed",
            )
        )
        raw = RawInput(
            user_id=single_user.id,
            person_id=pid,
            kind="text",
            raw_text="年度茶歇预算8000元",
            status="processing",
        )
        session.add(raw)
        await session.commit()
        await session.refresh(old_fact)
        await session.refresh(raw)
        assert raw.id is not None

        draft = extract.ExtractionResult(
            person_id=pid,
            facts=[
                extract.FactDraft(
                    content="年度茶歇预算8000元",
                    category="structure",
                    confidence=0.9,
                    evidence="今年茶歇预算提到8000元",
                    half_life_days=365,
                    layer="attitude",  # company 不允许 attitude，应被强制降为 behavior
                    tag_hint="企业茶歇",
                )
            ],
            events=[
                extract.EventDraft(
                    type="payment_due",
                    title="重复结款",
                    occurs_on=date(2026, 12, 25),
                    confidence=0.9,
                    evidence="25号结款",
                )
            ],
            ledgers=[
                extract.LedgerDraft(
                    direction="in",
                    kind="payment",
                    amount=Decimal("2000.00"),
                    occurred_at=date(2026, 12, 10),
                    confidence=0.9,
                    evidence="已打款2000",
                )
            ],
        )
        await extract.persist_candidates(
            session,
            user_id=single_user.id,
            raw_input_id=raw.id,
            person_id=pid,
            result=draft,
            source_type="text",
            auto_confirm=False,
        )
        await session.commit()

        pending_facts = list(
            (
                await session.execute(
                    select(Fact).where(Fact.person_id == pid, Fact.status == "pending")
                )
            )
            .scalars()
            .all()
        )
        assert len(pending_facts) == 1
        assert pending_facts[0].layer == "behavior"
        assert pending_facts[0].tag_hint == "企业茶歇"
        assert pending_facts[0].conflicts_with_fact_id == old_fact.id

        # 确认队列必须带出冲突提示，且 text 事实不拼破损缩略图
        groups = await confirm_service.list_confirmations(session)
        fact_items = [i for g in groups for i in g.items if i.kind == "fact"]
        assert len(fact_items) == 1
        assert fact_items[0].conflicts_with_fact_id == old_fact.id
        assert fact_items[0].conflicts_with_content == "年度茶歇预算5000元"
        assert fact_items[0].has_image is False

        # 重复事件与往来已被拦截
        pending_events = (
            await session.execute(
                select(Event).where(Event.person_id == pid, Event.status == "pending")
            )
        ).scalars().all()
        pending_ledgers = (
            await session.execute(
                select(Ledger).where(Ledger.person_id == pid, Ledger.status == "pending")
            )
        ).scalars().all()
        assert len(pending_events) == 0
        assert len(pending_ledgers) == 0


async def test_tag_hint_feedback_loop_and_inline_confirm_edits(
    single_user: Account,
    two_users: tuple[Account, Account],
) -> None:
    user_a, user_b = two_users
    async with rls_session(user_a.id) as session:
        p = await person_service.create_person(
            session, user_a.id, nickname="林姐", roles=["customer"]
        )
        assert p.person.id is not None
        pid = p.person.id

        raw = RawInput(
            user_id=user_a.id,
            person_id=pid,
            kind="text",
            raw_text="林姐说喜欢桂花乌龙，生日改到 10 月 18 号，付了 880 定金",
            status="done",
        )
        session.add(raw)
        await session.flush()
        assert raw.id is not None

        log_row = ExtractionLog(
            user_id=user_a.id,
            raw_input_id=raw.id,
            model_name="deepseek-chat",
            prompt_version="v7",
        )
        fact = Fact(
            user_id=user_a.id,
            person_id=pid,
            content="平时特别偏爱桂花乌龙茶",
            category="preference",
            layer="attitude",
            tag_hint="桂花乌龙",
            confidence=0.9,
            source_type="text",
            source_id=raw.id,
            evidence="喜欢桂花乌龙",
            status="pending",
        )
        ev = Event(
            user_id=user_a.id,
            person_id=pid,
            type="birthday",
            title="林姐生日",
            occurs_on=date(2026, 10, 15),
            source_type="text",
            source_id=raw.id,
            status="pending",
        )
        led = Ledger(
            user_id=user_a.id,
            person_id=pid,
            direction="in",
            kind="payment",
            amount=Decimal("800.00"),
            occurred_at=date(2026, 12, 16),
            source_type="text",
            source_id=raw.id,
            status="pending",
        )
        session.add_all([log_row, fact, ev, led])
        await session.commit()
        await session.refresh(fact)
        await session.refresh(ev)
        await session.refresh(led)
        assert fact.id and ev.id and led.id

        # 改 layer 后确认 → 优先用 tag_hint 派生标签，并回写 extraction_logs
        await confirm_service.reassign_fact(
            session, fact.id, user_a.id, layer="behavior"
        )
        tags = list(
            (await session.execute(select(Tag).where(Tag.person_id == pid))).scalars().all()
        )
        assert any(t.value == "桂花乌龙" for t in tags)

        await session.refresh(log_row)
        assert log_row.user_action == "edited"
        assert log_row.user_edits is not None

        # 事件与往来行内微调确认
        await confirm_service.confirm_event(
            session, ev.id, occurs_on=date(2026, 10, 18), title="林姐公历生日"
        )
        await confirm_service.confirm_ledger(
            session, led.id, amount=Decimal("880.00"), note="核对后定金"
        )
        await session.refresh(ev)
        await session.refresh(led)
        assert ev.occurs_on == date(2026, 10, 18)
        assert ev.title == "林姐公历生日"
        assert led.amount == Decimal("880.00")
        assert led.note == "核对后定金"

        # 事实溯源批次加载
        raw_map = await facts_service.raw_inputs_by_id(session, {raw.id})
        assert raw.id in raw_map

    # 双账号 RLS 隔离校验：user_b 查不到 user_a 的 raw_input
    async with rls_session(user_b.id) as session_b:
        raw_map_b = await facts_service.raw_inputs_by_id(session_b, {raw.id})
        assert raw_map_b == {}


async def test_v2_summary_includes_tags_fields_ledger_and_uses_thinking_false(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_complete(
        *, prompt: str, text: str | None = None, thinking: bool | None = None
    ) -> ModelReply:
        captured["prompt"] = prompt
        captured["thinking"] = thinking
        return ModelReply(
            parsed={"text": "老客户林总，常购礼盒。"},
            raw="老客户林总，常购礼盒。",
            provider="deepseek",
            model="deepseek-chat",
        )

    monkeypatch.setattr(vision, "complete", fake_complete)

    async with rls_session(single_user.id) as session:
        p = await person_service.create_person(
            session, single_user.id, nickname="林总", roles=["customer"]
        )
        assert p.person.id is not None
        pid = p.person.id
        person = await session.get(Person, pid)
        assert person is not None
        person.profile = {"city": "杭州"}
        session.add(person)
        rel = (
            await session.execute(select(Relationship).where(Relationship.person_id == pid))
        ).scalar_one()
        rel.total_in = Decimal("3000.00")
        session.add(rel)
        session.add(
            ProfileField(
                user_id=single_user.id,
                key="city",
                label="所在城市",
                type="text",
                is_active=True,
            )
        )
        session.add(PersonTag(user_id=single_user.id, person_id=pid, label="高价值老客"))
        session.add(
            Event(
                user_id=single_user.id,
                person_id=pid,
                type="birthday",
                title="林总生日",
                occurs_on=date(2026, 12, 30),
                source_type="manual",
                status="confirmed",
            )
        )
        await session.commit()

        summary = await profile_service.rewrite_summary(session, pid)
        assert "林总" in summary
        assert captured["thinking"] is False
        assert "高价值老客" in captured["prompt"]
        assert "所在城市" in captured["prompt"]
        assert "杭州" in captured["prompt"]
        assert "林总生日" in captured["prompt"]
        assert "有过客户付款/采购往来" in captured["prompt"]
