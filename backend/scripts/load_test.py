"""商业化 10 并发用户混跑压测脚本（今日 + 人列表 + 档案 + 温度 + 检索 + 批量确认）。

用法（确保本地后端已在 127.0.0.1:8000 启动）：
    cd backend && uv run python scripts/load_test.py

特性：
  - 创建 10 个隔离压测账号（loadtest-u0 ~ loadtest-u9），不碰任何真实账号；
  - 压测覆盖：10 并发用户混跑（GET /today、/persons、/persons/:id、/temperature、/search、
    POST /confirmations/batch）+ 单次 200 条批量确认专项计时；
  - 无论成功或失败，`finally` 自动清空全部 `loadtest-*` 账号及级联数据，零脏数据残留。
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import statistics
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.db import scoped_session  # noqa: E402
from app.models.fact import Fact  # noqa: E402
from app.models.ledger import Ledger  # noqa: E402
from app.models.person import Person  # noqa: E402
from app.models.relationship import Relationship  # noqa: E402
from app.models.todo import Todo  # noqa: E402
from app.models.vector import VectorChunk  # noqa: E402
from app.services import temperature as temp_service  # noqa: E402

BASE_URL = os.environ.get("LOAD_TEST_BASE_URL", "http://127.0.0.1:8000")
CONCURRENCY = int(os.environ.get("LOAD_TEST_USERS", "10"))
ROUNDS_PER_USER = int(os.environ.get("LOAD_TEST_ROUNDS", "5"))
PASSWORD = "LoadTest-Pass-2026!"
USER_PREFIX = "loadtest-u"


@dataclass
class SeededUser:
    user_id: int
    username: str
    person_ids: list[int]
    batch_fact_ids: list[int]
    benchmark_200_ids: list[int] = field(default_factory=list)


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(p * len(ordered)) - 1))
    return ordered[idx]


async def _purge_loadtest_users() -> int:
    """用迁移 owner 角色彻底清理所有 loadtest-* 压测账号（级联清除全部业务表）。"""
    assert settings.database_url_migrate is not None
    engine = create_async_engine(settings.database_url_migrate, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            res = await conn.execute(
                text("DELETE FROM users WHERE username LIKE :pat"),
                {"pat": f"{USER_PREFIX}%"},
            )
            return int(res.rowcount or 0)
    finally:
        await engine.dispose()


async def _create_user_row(username: str) -> int:
    assert settings.database_url_migrate is not None
    engine = create_async_engine(settings.database_url_migrate, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            row = (
                await conn.execute(
                    text(
                        """
                        INSERT INTO users (username, password_hash, display_name, role, is_active)
                        VALUES (:u, :ph, :dn, 'member', true)
                        RETURNING id
                        """
                    ),
                    {"u": username, "ph": hash_password(PASSWORD), "dn": f"压测用户{username}"},
                )
            ).one()
            return int(row[0])
    finally:
        await engine.dispose()


async def _seed_user(idx: int) -> SeededUser:
    username = f"{USER_PREFIX}{idx}"
    uid = await _create_user_row(username)
    person_ids: list[int] = []
    batch_fact_ids: list[int] = []
    benchmark_200_ids: list[int] = []

    today = date.today()
    async with scoped_session(uid) as session:
        for p_idx in range(5):
            person = Person(
                user_id=uid,
                nickname=f"客户{idx}-{p_idx}",
                aliases=[f"老{p_idx}"],
                status="confirmed",
            )
            session.add(person)
            await session.flush()
            assert person.id is not None
            person_ids.append(person.id)

            rel = Relationship(
                user_id=uid,
                person_id=person.id,
                roles=["customer"],
                circle="core" if p_idx < 3 else "pool",
                stage="familiar",
                taboo=["海鲜"] if p_idx == 0 else [],
            )
            session.add(rel)

            # 每人 6 条已确认事实（带检索切片）
            for f_idx in range(6):
                fact = Fact(
                    user_id=uid,
                    person_id=person.id,
                    content=f"喜欢清淡白茶和普洱样本 {p_idx}-{f_idx}",
                    category="preference" if f_idx % 2 == 0 else "structure",
                    confidence=0.92,
                    weight=1.0,
                    source_type="manual",
                    evidence="压测种子",
                    status="confirmed",
                    last_confirmed_at=datetime.now(UTC),
                )
                session.add(fact)
                await session.flush()
                if f_idx == 0:
                    session.add(
                        VectorChunk(
                            user_id=uid,
                            person_id=person.id,
                            scope="memory",
                            content=fact.content,
                            source_type="fact",
                            source_id=int(fact.id or 0),
                            layer="attitude",
                            category=fact.category,
                        )
                    )

        # 每人 1 条待办 + 1 条确认往来 + 1 条当天温度快照（压测新鲜读路径）
        session.add(
            Todo(
                user_id=uid,
                person_id=person_ids[0],
                title=f"跟进客户{idx}-0",
                source="manual",
                due_date=today,
                status="open",
            )
        )
        session.add(
            Ledger(
                user_id=uid,
                person_id=person_ids[0],
                direction="in",
                kind="order",
                amount=Decimal("680.00"),
                occurred_at=today,
                status="confirmed",
            )
        )

        # 20 条待确认事实用于 10 并发用户同时批量确认
        for b_idx in range(20):
            pf = Fact(
                user_id=uid,
                person_id=person_ids[b_idx % len(person_ids)],
                content=f"并发批量确认待审事实 {idx}-{b_idx}",
                category="preference" if b_idx % 2 == 0 else "structure",
                confidence=0.88,
                source_type="manual",
                evidence="压测",
                status="pending",
            )
            session.add(pf)
            await session.flush()
            assert pf.id is not None
            batch_fact_ids.append(pf.id)

        # u0 额外造 200 条待确认事实用于 200 条极限批量确认计时
        if idx == 0:
            for k in range(200):
                pf200 = Fact(
                    user_id=uid,
                    person_id=person_ids[k % len(person_ids)],
                    content=f"200条极限批量确认样本 {k}",
                    category="preference" if k % 3 == 0 else "structure",
                    confidence=0.9,
                    source_type="manual",
                    evidence="压测",
                    status="pending",
                )
                session.add(pf200)
                await session.flush()
                assert pf200.id is not None
                benchmark_200_ids.append(pf200.id)

        await session.commit()
        await temp_service.snapshot(session, uid, person_ids[0], today)

    return SeededUser(
        user_id=uid,
        username=username,
        person_ids=person_ids,
        batch_fact_ids=batch_fact_ids,
        benchmark_200_ids=benchmark_200_ids,
    )


async def _login_user(client: httpx.AsyncClient, username: str) -> str:
    resp = await client.post(
        "/api/auth/login",
        json={"username": username, "password": PASSWORD},
    )
    resp.raise_for_status()
    return str(resp.json()["data"]["csrf_token"])


async def _record(
    bucket: dict[str, list[tuple[bool, float]]],
    name: str,
    coro: Any,
) -> None:
    started = time.perf_counter()
    ok = False
    try:
        resp = await coro
        ok = 200 <= resp.status_code < 300
    except Exception:  # noqa: BLE001
        ok = False
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    bucket.setdefault(name, []).append((ok, elapsed_ms))


async def _run_user_session(
    user: SeededUser,
    csrf_token: str,
    client: httpx.AsyncClient,
    bucket: dict[str, list[tuple[bool, float]]],
) -> None:
    headers = {"X-CSRF-Token": csrf_token}
    primary_pid = user.person_ids[0]

    for _ in range(ROUNDS_PER_USER):
        await _record(bucket, "GET /api/today", client.get("/api/today"))
        await _record(
            bucket,
            "GET /api/persons",
            client.get("/api/persons", params={"size": 100, "circle": "core"}),
        )
        await _record(
            bucket,
            "GET /api/persons/:id",
            client.get(f"/api/persons/{primary_pid}"),
        )
        await _record(
            bucket,
            "GET /api/persons/:id/temperature",
            client.get(f"/api/persons/{primary_pid}/temperature"),
        )
        await _record(
            bucket,
            "GET /api/search",
            client.get("/api/search", params={"q": "白茶"}),
        )

    # 10 用户并发批量确认（各 20 条）
    await _record(
        bucket,
        "POST /api/confirmations/batch (20)",
        client.post(
            "/api/confirmations/batch",
            json={"fact_ids": user.batch_fact_ids},
            headers=headers,
        ),
    )


async def main() -> None:
    await _purge_loadtest_users()
    users: list[SeededUser] = []
    clients: list[httpx.AsyncClient] = []
    try:
        print(f"==> Seeding {CONCURRENCY} isolated load-test users...")
        for i in range(CONCURRENCY):
            users.append(await _seed_user(i))

        # 依次登录拿 Cookie + CSRF（登录成功会重置 IP 限流计数）
        tokens: list[str] = []
        for u in users:
            c = httpx.AsyncClient(base_url=BASE_URL, timeout=30.0)
            clients.append(c)
            tokens.append(await _login_user(c, u.username))

        print(
            f"==> Running {CONCURRENCY} concurrent users x {ROUNDS_PER_USER} mixed rounds "
            "+ concurrent batch_confirm..."
        )
        bucket: dict[str, list[tuple[bool, float]]] = {}
        wall_start = time.perf_counter()
        await asyncio.gather(
            *(
                _run_user_session(u, tok, c, bucket)
                for u, tok, c in zip(users, tokens, clients, strict=True)
            )
        )
        wall_s = time.perf_counter() - wall_start

        # 专项：单次 200 条批量确认端到端 HTTP 计时
        b200_start = time.perf_counter()
        b200_resp = await clients[0].post(
            "/api/confirmations/batch",
            json={"fact_ids": users[0].benchmark_200_ids},
            headers={"X-CSRF-Token": tokens[0]},
        )
        b200_ms = (time.perf_counter() - b200_start) * 1000.0
        b200_ok = b200_resp.status_code == 200 and b200_resp.json()["data"]["confirmed"] == 200

        # 汇总指标
        summary: dict[str, Any] = {
            "base_url": BASE_URL,
            "concurrent_users": CONCURRENCY,
            "rounds_per_user": ROUNDS_PER_USER,
            "mixed_wall_seconds": round(wall_s, 3),
            "endpoints": {},
            "batch_confirm_200_ms": round(b200_ms, 1),
            "batch_confirm_200_ok": b200_ok,
        }
        total_reqs = 0
        total_ok = 0
        all_latencies: list[float] = []
        for name, records in bucket.items():
            lats = [ms for _, ms in records]
            oks = sum(1 for ok, _ in records if ok)
            total_reqs += len(records)
            total_ok += oks
            all_latencies.extend(lats)
            summary["endpoints"][name] = {
                "count": len(records),
                "success_rate": round(100.0 * oks / len(records), 2),
                "p50_ms": round(statistics.median(lats), 1),
                "p95_ms": round(_percentile(lats, 0.95), 1),
                "max_ms": round(max(lats), 1),
            }

        summary["total_requests"] = total_reqs
        summary["overall_success_rate"] = round(100.0 * total_ok / max(total_reqs, 1), 2)
        summary["overall_p50_ms"] = round(statistics.median(all_latencies), 1)
        summary["overall_p95_ms"] = round(_percentile(all_latencies, 0.95), 1)
        summary["throughput_rps"] = round(total_reqs / max(wall_s, 0.001), 1)

        print(json.dumps(summary, ensure_ascii=False, indent=2))
        if summary["overall_success_rate"] < 100.0 or not b200_ok:
            raise SystemExit(1)
    finally:
        for c in clients:
            await c.aclose()
        deleted = await _purge_loadtest_users()
        print(f"==> Cleaned up {deleted} load-test user(s) (zero leftover data).")


if __name__ == "__main__":
    asyncio.run(main())
