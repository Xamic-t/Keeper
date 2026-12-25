"""Keeper v1.1.8 新增路由接口集成测试（含 CSRF、双账号 RLS 隔离与 Owner 权限校验）。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal

import httpx
import pytest
from fastapi import APIRouter, FastAPI

from app.api import admin_slo, auth, persons, persons_batch
from app.core.errors import register_exception_handlers
from app.models.fact import Fact
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.relationship import Relationship
from app.services import slo as slo_service
from tests.conftest import (
    Account,
    create_user,
    csrf_headers,
    delete_users,
    login,
    rls_session,
)


def _build_v118_app() -> FastAPI:
    """按生产挂载顺序装配测试 FastAPI（persons_batch 在 persons 之前）。"""
    app = FastAPI()
    register_exception_handlers(app)
    api = APIRouter(prefix="/api")
    api.include_router(auth.router)
    api.include_router(persons_batch.router)
    api.include_router(persons.router)
    api.include_router(admin_slo.router)
    app.include_router(api)
    return app


@pytest.fixture
async def v118_client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=_build_v118_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
        yield http


async def test_persons_batch_duplicates_merge_api_and_rls(
    v118_client: httpx.AsyncClient,
    two_users: tuple[Account, Account],
) -> None:
    alice, bob = two_users

    async with rls_session(alice.id) as session_a:
        p1 = Person(
            user_id=alice.id,
            nickname="王姐",
            aliases=["王总"],
            persona_tags=["老客户"],
            status="confirmed",
        )
        p2 = Person(
            user_id=alice.id,
            nickname="王姐（杭州）",
            aliases=["王总"],
            persona_tags=["宝妈"],
            status="confirmed",
        )
        session_a.add_all([p1, p2])
        await session_a.flush()
        p1_id, p2_id = int(p1.id or 0), int(p2.id or 0)
        session_a.add_all(
            [
                Relationship(user_id=alice.id, person_id=p1_id, circle="pool"),
                Relationship(user_id=alice.id, person_id=p2_id, circle="pool"),
                Fact(
                    user_id=alice.id,
                    person_id=p2_id,
                    content="住杭州西湖区",
                    category="structure",
                    confidence=0.95,
                    source_type="manual",
                    status="confirmed",
                ),
                Ledger(
                    user_id=alice.id,
                    person_id=p2_id,
                    direction="in",
                    kind="order",
                    amount=Decimal("880.00"),
                    occurred_at=date.today(),
                    status="confirmed",
                ),
            ]
        )
        await session_a.commit()

    async with rls_session(bob.id) as session_b:
        pb = Person(user_id=bob.id, nickname="Bob客户", status="confirmed")
        session_b.add(pb)
        await session_b.flush()
        pb_id = int(pb.id or 0)
        session_b.add(Relationship(user_id=bob.id, person_id=pb_id, circle="pool"))
        await session_b.commit()

    csrf = await login(v118_client, alice)

    # 1) 缺 CSRF 拒绝写操作
    no_csrf = await v118_client.post(
        "/api/persons/batch",
        json={"person_ids": [p1_id], "circle": "core"},
    )
    assert no_csrf.status_code == 403

    # 2) 批量打标 + 切核心圈（混入 Bob ID 被 RLS 静默跳过）
    batch_res = await v118_client.post(
        "/api/persons/batch",
        json={
            "person_ids": [p1_id, p2_id, pb_id],
            "add_persona_tags": ["重点跟进"],
            "circle": "core",
        },
        headers=csrf_headers(csrf),
    )
    assert batch_res.status_code == 200
    batch_data = batch_res.json()["data"]
    assert batch_data["updated_count"] == 2
    assert batch_data["skipped_ids"] == [pb_id]

    # 3) 查重路由命中（不被 /persons/{person_id} 拦截）
    dup_res = await v118_client.get("/api/persons/duplicates")
    assert dup_res.status_code == 200
    dup_list = dup_res.json()["data"]
    assert len(dup_list) == 1
    assert "alias_overlap" in dup_list[0]["reasons"]

    # 4) 跨账号合并越权返回 404
    cross_merge = await v118_client.post(
        "/api/persons/merge",
        json={"primary_id": p1_id, "duplicate_id": pb_id},
        headers=csrf_headers(csrf),
    )
    assert cross_merge.status_code == 404

    # 5) 正常无损合并
    merge_res = await v118_client.post(
        "/api/persons/merge",
        json={"primary_id": p1_id, "duplicate_id": p2_id},
        headers=csrf_headers(csrf),
    )
    assert merge_res.status_code == 200
    merge_data = merge_res.json()["data"]
    assert merge_data["primary_id"] == p1_id
    assert merge_data["merged_from_id"] == p2_id
    assert merge_data["moved"]["facts"] == 1
    assert merge_data["moved"]["ledger"] == 1
    assert "重点跟进" in merge_data["persona_tags"]
    assert "宝妈" in merge_data["persona_tags"]

    # 合并后查重归零
    dup_after = await v118_client.get("/api/persons/duplicates")
    assert dup_after.status_code == 200
    assert dup_after.json()["data"] == []


async def test_admin_slo_health_owner_only(
    v118_client: httpx.AsyncClient,
    single_user: Account,
) -> None:
    slo_service.clear_api_samples()
    slo_service.record_api_sample(200, 45)
    owner = create_user("owner-slo", role="owner")
    try:
        # 未登录 401
        unauth = await v118_client.get("/api/admin/slo/health")
        assert unauth.status_code == 401

        # 普通成员 403
        await login(v118_client, single_user)
        forbidden = await v118_client.get("/api/admin/slo/health")
        assert forbidden.status_code == 403

        # Owner 200 OK
        await login(v118_client, owner)
        res = await v118_client.get("/api/admin/slo/health", params={"window_hours": 24})
        assert res.status_code == 200
        body = res.json()["data"]
        assert body["overall_status"] in ("healthy", "degraded", "critical")
        assert body["window_hours"] == 24
        assert body["api"]["sample_count"] == 1
        assert body["api"]["p95_ms"] == 45
        assert "postgres" in body
        assert "job_queue" in body
    finally:
        slo_service.clear_api_samples()
        delete_users(owner.id)
