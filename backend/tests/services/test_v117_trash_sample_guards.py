"""DB-free unit regression tests for v1.1.7 trash/sample review fixes.

Safe to run under `uv run pytest -q --noconftest` while another branch holds local Postgres.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

# Allow importing models/config without reading .env or touching Postgres
os.environ.setdefault("SECRET_KEY", "test-only-dummy-secret-key-for-noconftest")

from sqlalchemy.dialects import postgresql

from app.services import trash_sample as svc


def _compile_clause(clause: object) -> str:
    return str(clause.compile(dialect=postgresql.dialect()))  # type: ignore[attr-defined]


def test_sample_person_deletable_clauses_guard_all_cascade_tables() -> None:
    clauses_sql = " AND ".join(_compile_clause(c) for c in svc._sample_person_deletable_clauses())
    for table in (
        "facts",
        "events",
        "ledger",
        "todos",
        "raw_inputs",
        "chat_segments",
        "perception_states",
        "inferred_preferences",
        "reminders",
        "vector_chunks",
    ):
        assert f"FROM {table}" in clauses_sql, f"missing CASCADE guard for {table}"
    assert "NOT (EXISTS" in clauses_sql
    assert "persons.is_sample IS true" in clauses_sql


def test_sample_product_deletable_clauses_guard_inferred_preferences() -> None:
    clauses_sql = " AND ".join(_compile_clause(c) for c in svc._sample_product_deletable_clauses())
    assert "products.is_sample IS true" in clauses_sql
    assert "FROM inferred_preferences" in clauses_sql
    assert "inferred_preferences.product_id = products.id" in clauses_sql


def test_purge_guard_clauses_protect_events_products_and_persons() -> None:
    event_sql = " AND ".join(_compile_clause(c) for c in svc._purge_guard_clauses("events", None))  # type: ignore[arg-type]
    assert "FROM reminders" in event_sql
    assert "reminders.event_id = events.id" in event_sql

    prod_sql = " AND ".join(_compile_clause(c) for c in svc._purge_guard_clauses("products", None))  # type: ignore[arg-type]
    assert "FROM inferred_preferences" in prod_sql
    assert "inferred_preferences.product_id = products.id" in prod_sql

    person_sql = " AND ".join(_compile_clause(c) for c in svc._purge_guard_clauses("persons", None))  # type: ignore[arg-type]
    for table in (
        "facts",
        "events",
        "ledger",
        "todos",
        "raw_inputs",
        "chat_segments",
        "perception_states",
        "inferred_preferences",
        "reminders",
        "vector_chunks",
    ):
        assert f"FROM {table}" in person_sql, f"missing purge guard for {table}"


async def test_preview_and_clear_share_exact_deletable_predicates() -> None:
    executed_sql: list[str] = []

    class FakeResult:
        rowcount = 0

        def scalar_one(self) -> int:
            return 0

    session = AsyncMock()

    async def capture(stmt: object) -> FakeResult:
        executed_sql.append(str(stmt.compile(dialect=postgresql.dialect())))  # type: ignore[attr-defined]
        return FakeResult()

    session.execute = AsyncMock(side_effect=capture)
    session.commit = AsyncMock()

    await svc.preview_clear_sample(session)
    preview_sql = list(executed_sql)
    executed_sql.clear()

    await svc.clear_sample_workspace(session)
    clear_sql = list(executed_sql)

    preview_person = next(s for s in preview_sql if "FROM persons" in s)
    clear_person = next(s for s in clear_sql if "DELETE FROM persons" in s)
    preview_product = next(s for s in preview_sql if "FROM products" in s)
    clear_product = next(s for s in clear_sql if "DELETE FROM products" in s)

    assert preview_person.split("WHERE ", 1)[1] == clear_person.split("WHERE ", 1)[1]
    assert preview_product.split("WHERE ", 1)[1] == clear_product.split("WHERE ", 1)[1]


async def test_count_trash_sums_all_six_tables_without_limit() -> None:
    vals = iter([10, 20, 30, 40, 50, 60])
    session = AsyncMock()

    def make_result() -> MagicMock:
        res = MagicMock()
        res.scalar_one.return_value = next(vals)
        return res

    session.execute = AsyncMock(side_effect=lambda _stmt: make_result())
    assert await svc.count_trash(session) == 210


async def test_monthly_summary_sql_excludes_deleted_parents_and_avoids_occurs_on() -> None:
    executed_sql: list[str] = []

    class FakeResult:
        def scalar_one(self) -> int:
            return 0

    session = AsyncMock()

    async def capture(stmt: object) -> FakeResult:
        executed_sql.append(str(stmt.compile(dialect=postgresql.dialect())))  # type: ignore[attr-defined]
        return FakeResult()

    session.execute = AsyncMock(side_effect=capture)
    await svc.get_monthly_summary(session, month="2026-12")
    assert len(executed_sql) == 5

    facts_sql, todos_sql, reminders_sql, ledger_sql, persons_sql = executed_sql
    assert "JOIN persons ON facts.person_id = persons.id" in facts_sql
    assert "persons.deleted_at IS NULL" in facts_sql
    assert "LEFT OUTER JOIN persons ON todos.person_id = persons.id" in todos_sql
    assert "reminders.remind_on" not in reminders_sql
    assert "coalesce(reminders.sent_at, reminders.created_at)" in reminders_sql
    assert "JOIN persons ON ledger.person_id = persons.id" in ledger_sql
    assert "events.occurs_on" not in persons_sql
    assert "coalesce(events.confirmed_at, events.created_at)" in persons_sql
    assert "reminders.status =" in persons_sql


def test_scheduler_and_api_pagination_and_soft_delete_filters_present() -> None:
    root = Path(__file__).resolve().parents[2]
    daily_src = (root / "app/jobs/daily.py").read_text(encoding="utf-8")
    assert "purge_expired_trash" in daily_src

    api_src = (root / "app/api/trash_sample.py").read_text(encoding="utf-8")
    assert "count_trash(" in api_src
    assert "total=len(items)" not in api_src

    for rel in (
        "app/services/person.py",
        "app/services/facts.py",
        "app/services/event.py",
        "app/services/todo.py",
        "app/services/product.py",
        "app/services/ledger.py",
        "app/services/today.py",
        "app/services/reminder.py",
        "app/services/export.py",
        "app/services/data_export.py",
        "app/services/rag.py",
    ):
        src = (root / rel).read_text(encoding="utf-8")
        assert "deleted_at" in src, f"missing soft-delete filter in {rel}"
