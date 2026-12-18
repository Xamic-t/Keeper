"""Batch A（路线图 §1.1 B-02 / B-05 / B-06 / B-07 / B-08 / B-09）回归测试。"""

import shutil
import zipfile
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import mkdtemp

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.config import settings
from app.core.errors import AppError
from app.models.event import Event, Reminder
from app.models.fact import Fact, Tag
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.product import Product
from app.models.relationship import Relationship
from app.models.todo_reminder import TodoReminder
from app.models.user import User
from app.models.vector import VectorChunk
from app.services import (
    admin as admin_service,
)
from app.services import (
    event as event_service,
)
from app.services import (
    export as export_service,
)
from app.services import (
    extract as extract_service,
)
from app.services import (
    facts as facts_service,
)
from app.services import (
    ingest as ingest_service,
)
from app.services import (
    notify as notify_service,
)
from app.services import (
    person as person_service,
)
from app.services import (
    reminder as reminder_service,
)
from app.services import (
    today as today_service,
)
from app.services import (
    todo as todo_service,
)
from tests.conftest import Account, create_user, delete_users, rls_session


async def test_b02_drop_image_defers_when_unassigned_and_writes_ocr_text(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_dir = Path(mkdtemp(prefix="keeper-b02-"))
    monkeypatch.setattr(settings, "data_dir", str(tmp_dir))
    try:
        img_abs = tmp_dir / "uploads" / str(single_user.id) / "sample.png"
        img_abs.parent.mkdir(parents=True, exist_ok=True)
        img_abs.write_bytes(b"\x89PNG\r\n\x1a\nfake")

        async with rls_session(single_user.id) as session:
            user = await session.get(User, single_user.id)
            assert user is not None
            user.keep_original_images = False
            session.add(user)

            raw = RawInput(
                user_id=single_user.id,
                person_id=None,
                kind="screenshot",
                file_path=str(img_abs),
                status="done",
            )
            session.add(raw)
            await session.flush()
            assert raw.id is not None
            seg = ChatSegment(
                user_id=single_user.id,
                raw_input_id=raw.id,
                person_id=None,
                speaker="other",
                content="下周寄两盒白茶过来",
                seq=0,
            )
            session.add(seg)
            await session.commit()

            # 关「保留原图」后立即删磁盘原图，但删前必落 ocr_text，后续指派重抽绝不丢原文
            await extract_service._drop_image_if_disabled(session, raw, single_user.id, [seg])
            assert not img_abs.exists()
            assert raw.file_path is None
            assert raw.ocr_text and "下周寄两盒白茶过来" in raw.ocr_text
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def test_b05_replace_plans_skips_sent_day_and_to_todo_creates_plan(
    single_user: Account,
) -> None:
    async with rls_session(single_user.id) as session:
        today = date.today()
        todo = await todo_service.create_todo(
            session,
            single_user.id,
            title="发中秋礼盒",
            due_date=today + timedelta(days=3),
            remind_policy="custom",
            remind_offsets=[3, 0],
        )
        assert todo.id is not None
        # 模拟今天那条计划已经 sent
        sent_plan = (
            await session.execute(
                select(TodoReminder).where(
                    TodoReminder.todo_id == todo.id, TodoReminder.remind_on == today
                )
            )
        ).scalar_one()
        sent_plan.status = "sent"
        session.add(sent_plan)
        await session.commit()

        # 修改策略仍包含今天，绝不撞唯一约束 409
        await todo_service.update_todo(
            session,
            todo.id,
            {"remind_policy": "daily", "due_date": today + timedelta(days=2)},
        )
        plans = await todo_service.list_reminders(session, todo.id)
        assert any(p.remind_on == today and p.status == "sent" for p in plans)
        assert any(
            p.remind_on == today + timedelta(days=1) and p.status == "pending" for p in plans
        )

        # reminder.to_todo 必须同步建 todo_reminders 计划
        person = Person(user_id=single_user.id, nickname="王姐", status="confirmed")
        session.add(person)
        await session.flush()
        ev = Event(
            user_id=single_user.id,
            person_id=person.id,
            type="birthday",
            title="王姐生日",
            occurs_on=today + timedelta(days=5),
            status="confirmed",
        )
        session.add(ev)
        await session.flush()
        rem = Reminder(
            user_id=single_user.id,
            event_id=ev.id,
            person_id=person.id,
            level="d3",
            remind_on=today + timedelta(days=2),
            payload={"headline": "准备王姐生日礼", "suggestion": "送白茶"},
            status="sent",
        )
        session.add(rem)
        await session.commit()
        assert rem.id is not None

        converted = await reminder_service.to_todo(
            session, reminder_id=rem.id, user_id=single_user.id
        )
        assert converted.id is not None
        rem_plans = await todo_service.list_reminders(session, converted.id)
        assert len(rem_plans) == 1
        assert rem_plans[0].remind_on == today + timedelta(days=2)


async def test_b06_recent_block_does_not_starve_ledgers_when_facts_full(
    single_user: Account,
) -> None:
    async with rls_session(single_user.id) as session:
        person = Person(user_id=single_user.id, nickname="老周", status="confirmed")
        session.add(person)
        await session.flush()
        assert person.id is not None
        base_time = datetime.now(UTC) - timedelta(hours=2)
        for i in range(12):
            session.add(
                Fact(
                    user_id=single_user.id,
                    person_id=person.id,
                    content=f"旧事实 {i}",
                    category="preference",
                    confidence=0.9,
                    source_type="manual",
                    status="confirmed",
                    created_at=base_time + timedelta(minutes=i),
                )
            )
        session.add(
            Ledger(
                user_id=single_user.id,
                person_id=person.id,
                direction="in",
                kind="order",
                amount=Decimal("680"),
                occurred_at=date.today(),
                status="confirmed",
                created_at=datetime.now(UTC),
            )
        )
        await session.commit()

        recent = await today_service._recent_block(session)
        assert len(recent) == today_service.RECENT_LIMIT
        assert recent[0]["kind"] == "ledger"
        assert "680" in recent[0]["content"]


async def test_b07_env_fallback_chains_wecom_to_pushplus(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "wecom_webhook", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x")
    monkeypatch.setattr(settings, "pushplus_token", SecretStr("pp-tok"))
    tried: list[str] = []

    async def _fake_send(channel, message) -> bool:
        tried.append(channel.kind)
        return channel.kind == "pushplus"

    monkeypatch.setattr(notify_service, "send_via", _fake_send)
    async with rls_session(single_user.id) as session:
        used = await notify_service.push(
            session, single_user.id, notify_service.Outgoing("t", "m", "x")
        )
    assert tried == ["wecom", "pushplus"]
    assert used == "环境变量·PushPlus"


async def test_b08_dismiss_cleans_pending_events_ledgers_chunks_and_facts_sync_tags(
    single_user: Account,
) -> None:
    async with rls_session(single_user.id) as session:
        person = Person(user_id=single_user.id, nickname="李姐", status="confirmed")
        session.add(person)
        await session.flush()
        assert person.id is not None

        raw = RawInput(
            user_id=single_user.id,
            person_id=person.id,
            kind="text",
            raw_text="随便聊聊",
            status="done",
        )
        session.add(raw)
        await session.flush()
        assert raw.id is not None

        ev = Event(
            user_id=single_user.id,
            person_id=person.id,
            type="custom",
            title="待确认事件",
            occurs_on=date.today(),
            source_type="text",
            source_id=raw.id,
            status="pending",
        )
        ld = Ledger(
            user_id=single_user.id,
            person_id=person.id,
            direction="in",
            kind="order",
            amount=Decimal("100"),
            occurred_at=date.today(),
            source_type="text",
            source_id=raw.id,
            status="pending",
        )
        chunk = VectorChunk(
            user_id=single_user.id,
            person_id=person.id,
            scope="knowledge",
            content="随便聊聊",
            source_type="raw_input",
            source_id=raw.id,
        )
        session.add_all([ev, ld, chunk])
        await session.commit()

        await ingest_service.dismiss(session, raw.id)
        await session.refresh(ev)
        await session.refresh(ld)
        assert ev.status == "rejected"
        assert ld.status == "rejected"
        chunks_left = (
            await session.execute(
                select(VectorChunk).where(
                    VectorChunk.source_type == "raw_input", VectorChunk.source_id == raw.id
                )
            )
        ).scalars().all()
        assert chunks_left == []

        # 手填事实派生标签，删除事实同步清理标签并标 summary_stale
        f = await facts_service.create_manual_fact(
            session,
            user_id=single_user.id,
            person_id=person.id,
            content="喜欢喝白茶",
            category="preference",
            layer="attitude",
        )
        assert f.id is not None
        tags_after_create = (
            await session.execute(select(Tag).where(Tag.person_id == person.id))
        ).scalars().all()
        assert any("白茶" in t.value for t in tags_after_create)

        # 等待 create_manual_fact 触发的异步综述刷新任务完成，避免竞态干扰 delete_fact 断言
        from app.services import profile as profile_service

        pending_task = profile_service._SUMMARY_REFRESH_TASKS.get((single_user.id, person.id))
        if pending_task is not None:
            await pending_task

        person.summary_stale = False
        session.add(person)
        await session.commit()

        await facts_service.delete_fact(session, f.id)
        await session.refresh(person)
        assert person.summary_stale is True
        tags_after_delete = (
            await session.execute(select(Tag).where(Tag.person_id == person.id))
        ).scalars().all()
        assert tags_after_delete == []


async def test_b09_event_rrule_validation_lunar_sync_export_and_admin_sort(
    single_user: Account,
) -> None:
    async with rls_session(single_user.id) as session:
        summary = await person_service.create_person(
            session, single_user.id, nickname="苏总", roles=["customer"], circle="core"
        )
        pid = int(summary.person.id or 0)

        # 非法 rrule 报 400
        with pytest.raises(AppError) as exc:
            await event_service.create_event(
                session,
                single_user.id,
                type="custom",
                title="坏规则",
                occurs_on=date(2026, 12, 20),
                rrule="NOT_A_VALID_RRULE",
            )
        assert exc.value.status_code == 400

        # update_event 同步农历生日到 relationships
        ev = await event_service.create_event(
            session,
            single_user.id,
            type="birthday",
            title="苏总生日",
            occurs_on=date(2026, 10, 1),
            person_id=pid,
        )
        assert ev.id is not None
        await event_service.update_event(
            session,
            ev.id,
            {"lunar": {"month": 8, "day": 15, "is_leap": False}},
        )
        rel = (
            await session.execute(select(Relationship).where(Relationship.person_id == pid))
        ).scalar_one()
        assert rel.birthday_type == "lunar"
        assert rel.birthday_lunar == {"month": 8, "day": 15, "is_leap": False}

        # export_person + build_archive 包含新字段与全量表
        session.add(
            Product(
                user_id=single_user.id,
                name="导出品白茶",
                category="茶饮",
                status="active",
            )
        )
        await session.commit()
        exported = await person_service.export_person(session, pid)
        assert exported["relationship"]["circle"] == "core"
        assert "subject_type" in exported["person"]
        assert "person_tags" in exported
        assert "inferred_preferences" in exported

        archive_buf = await export_service.build_archive(session)
        with zipfile.ZipFile(archive_buf) as zf:
            names = set(zf.namelist())
            assert {"todos.json", "profile_fields.json", "products.json", "events.json"}.issubset(
                names
            )
        archive_buf.close()

    # admin.overview 活跃时间倒序（最近活跃排最前，None 排最后）
    u_old = create_user("ao-old")
    u_new = create_user("ao-new")
    try:
        async with rls_session(u_old.id) as s_old:
            s_old.add(
                RawInput(
                    user_id=u_old.id,
                    kind="text",
                    raw_text="old",
                    status="done",
                    created_at=datetime.now(UTC) - timedelta(days=5),
                )
            )
            await s_old.commit()
        async with rls_session(u_new.id) as s_new:
            s_new.add(
                RawInput(
                    user_id=u_new.id,
                    kind="text",
                    raw_text="new",
                    status="done",
                    created_at=datetime.now(UTC),
                )
            )
            await s_new.commit()

        async with rls_session(single_user.id) as session:
            ov = await admin_service.overview(session)
        order = [
            r["username"]
            for r in ov["users"]
            if r["username"] in {u_old.username, u_new.username}
        ]
        assert order == [u_new.username, u_old.username]
    finally:
        delete_users(u_old.id, u_new.id)
