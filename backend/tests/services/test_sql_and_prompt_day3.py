"""Day 3 高频 SQL 瘦身、Harness Prompt 版本化与参数护栏定向单测。"""

from contextlib import contextmanager
from datetime import UTC, date, datetime

import httpx
import pytest
from sqlalchemy import event

from app.db import engine
from app.services import assistant_stream as stream_service
from app.services import facts as facts_service
from app.services import person as person_service
from app.services import profile as profile_service
from app.services import reminder as reminder_service
from app.services import temperature as temp_service
from app.services import today as today_service
from tests.conftest import Account, login, rls_session


@contextmanager
def _count_business_sql():
    """统计业务 SQL 次数（忽略 RLS 事务钩子的 set_config）。"""
    queries: list[str] = []

    def _on_execute(_conn, _cursor, statement: str, *_args) -> None:
        if "set_config('app.user_id'" in statement:
            return
        queries.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _on_execute)
    try:
        yield queries
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _on_execute)


async def test_temperature_is_stale_and_read_sql_budget(single_user: Account) -> None:
    """temperature._is_stale() 合并为单次 SQL；新鲜快照 read() ≤ 4 次 SQL。"""
    today = date(2026, 6, 1)
    async with rls_session(single_user.id) as session:
        person = (
            await person_service.create_person(
                session, single_user.id, nickname="温控测试", roles=["customer"]
            )
        ).person
        assert person.id is not None
        pid = person.id
        await temp_service.snapshot(session, single_user.id, pid, today)

    async with rls_session(single_user.id) as session:
        with _count_business_sql() as stale_sql:
            is_stale = await temp_service._is_stale(session, pid, datetime.now(UTC))
        assert is_stale is False
        assert len(stale_sql) == 1, f"_is_stale 应为 1 次 SQL，实际 {len(stale_sql)}"

    async with rls_session(single_user.id) as session:
        with _count_business_sql() as read_sql:
            data = await temp_service.read(session, pid, today)
        assert data["insufficient"] is True
        assert len(read_sql) <= 4, f"新鲜快照 read() 应 ≤ 4 次 SQL，实际 {len(read_sql)}"


async def test_today_pending_and_person_detail_sql_budget(single_user: Account) -> None:
    """today._pending_block 单次计数；get_person_detail 9→4 SQL；list_persons 省 COUNT。"""
    async with rls_session(single_user.id) as session:
        person = (
            await person_service.create_person(
                session, single_user.id, nickname="档案瘦身", roles=["customer"]
            )
        ).person
        assert person.id is not None
        pid = person.id

    async with rls_session(single_user.id) as session:
        with _count_business_sql() as pending_sql:
            cnt, preview = await today_service._pending_block(session)
        assert cnt == 0 and preview is None
        assert len(pending_sql) == 1, f"_pending_block 应为 1 SQL，实际 {len(pending_sql)}"

    async with rls_session(single_user.id) as session:
        with _count_business_sql() as detail_sql:
            detail = await person_service.get_person_detail(session, pid)
        assert detail.person.nickname == "档案瘦身"
        assert detail.counts == {"facts": 0, "ledger": 0, "events": 0, "todos": 0}
        assert len(detail_sql) == 4, f"get_person_detail 应为 4 次 SQL，实际 {len(detail_sql)}"

    async with rls_session(single_user.id) as session:
        with _count_business_sql() as list_sql:
            items, total = await person_service.list_persons(session, offset=0, limit=50)
        assert total == 1 and len(items) == 1
        # rows + person_tags + derived_tags = 3 次，省掉了 COUNT(*)
        assert len(list_sql) == 3, f"首页未满页 list_persons 应为 3 次 SQL，实际 {len(list_sql)}"


async def test_harness_prompt_versioned_with_temperature_sop_and_exposed_in_settings(
    client: httpx.AsyncClient,
    single_user: Account,
) -> None:
    """Harness 任务头已版本化到 v4_harness_task.md、含自然人话纪律与 keeper_temperature SOP。"""
    assert stream_service.PROMPT_VERSION == "v4"
    assert (stream_service.PROMPTS_DIR / "v2_harness_task.md").exists()
    prompt_path = stream_service.PROMPTS_DIR / f"{stream_service.PROMPT_VERSION}_harness_task.md"
    assert prompt_path.exists()

    task = stream_service.build_task("王姐最近适不适合联系？", "")
    assert "keeper_temperature" in task
    assert "hold" in task

    await login(client, single_user)
    resp = await client.get("/api/settings")
    assert resp.status_code == 200
    versions = resp.json()["data"]["prompt_versions"]
    assert versions["harness_task"] == "v4"


async def test_user_id_and_resource_id_are_keyword_only_guardrails(single_user: Account) -> None:
    """易传反 user_id / person_id / reminder_id 的 service 函数强制关键字参数，位置传参直接报错。"""
    async with rls_session(single_user.id) as session:
        with pytest.raises(TypeError):
            await profile_service.rebuild_tags(session, 1, 2)  # type: ignore[misc]
        with pytest.raises(TypeError):
            await reminder_service.to_todo(session, 1, 2)  # type: ignore[misc]
        with pytest.raises(TypeError):
            await facts_service.create_manual_fact(  # type: ignore[misc]
                session, 1, 2, content="x", category="preference"
            )
