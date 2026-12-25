"""v1.1.7 回收站、示例工作区与月度简报 API 集成测试（真 Postgres + Cookie/CSRF + RLS）。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal

import httpx
from fastapi import FastAPI

from app.api import trash_sample as trash_sample_api
from app.main import create_app
from app.models.product import Product
from app.services.person import create_person
from tests.conftest import Account, csrf_headers, login, rls_session


def _build_v117_app() -> FastAPI:
    """复用主应用工厂；若 router.py 尚未挂载 trash_sample，则于测试隔离实例下补挂 /api。"""
    instance = create_app()
    existing_paths = {getattr(route, "path", "") for route in instance.routes}
    if "/api/trash" not in existing_paths:
        instance.include_router(trash_sample_api.router, prefix="/api")
    return instance


@asynccontextmanager
async def _v117_client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=_build_v117_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
        yield http


async def _make_real_person_and_product(user: Account) -> tuple[int, int]:
    async with rls_session(user.id) as session:
        summary = await create_person(session, user.id, nickname="真实客户李总", roles=["customer"])
        assert summary.person.id is not None
        prod = Product(
            user_id=user.id,
            name="真实在售礼盒",
            category="茶礼",
            price_min=Decimal("200.00"),
            price_max=Decimal("300.00"),
            status="active",
            is_sample=False,
        )
        session.add(prod)
        await session.commit()
        await session.refresh(prod)
        assert prod.id is not None
        return summary.person.id, prod.id


async def test_trash_soft_delete_and_restore_api_flow(single_user: Account) -> None:
    person_id, product_id = await _make_real_person_and_product(single_user)

    async with _v117_client() as client:
        # 未登录 401
        unauth = await client.get("/api/trash")
        assert unauth.status_code == 401

        csrf = await login(client, single_user)
        headers = csrf_headers(csrf)

        # 缺 CSRF 403
        no_csrf = await client.post(f"/api/trash/product/{product_id}")
        assert no_csrf.status_code == 403

        # 软删除联系人与产品
        r1 = await client.post(f"/api/trash/person/{person_id}", headers=headers)
        assert r1.status_code == 200, r1.text
        body1 = r1.json()["data"]
        assert body1["entity_type"] == "person"
        assert body1["entity_id"] == person_id
        assert body1["days_remaining"] == 30

        r2 = await client.post(f"/api/trash/product/{product_id}", headers=headers)
        assert r2.status_code == 200

        # 查询回收站列表 + 按类型筛选
        listed = await client.get("/api/trash")
        assert listed.status_code == 200
        list_data = listed.json()["data"]
        assert list_data["total"] == 2
        assert list_data["retention_days"] == 30

        only_prod = await client.get("/api/trash?entity_type=product")
        assert only_prod.status_code == 200
        assert only_prod.json()["data"]["total"] == 1

        # 一键恢复（5s UndoToast 与回收站列表复用此接口）
        restored = await client.post(f"/api/trash/person/{person_id}/restore", headers=headers)
        assert restored.status_code == 200
        assert restored.json()["data"]["entity_id"] == person_id

        # 再次恢复已恢复的记录返回 400 INVALID_STATE
        dup_restore = await client.post(f"/api/trash/person/{person_id}/restore", headers=headers)
        assert dup_restore.status_code == 400
        assert dup_restore.json()["error"]["code"] == "INVALID_STATE"

        after = await client.get("/api/trash")
        assert after.json()["data"]["total"] == 1


async def test_sample_workspace_api_load_preview_and_strict_clear(single_user: Account) -> None:
    real_person_id, real_product_id = await _make_real_person_and_product(single_user)

    async with _v117_client() as client:
        csrf = await login(client, single_user)
        headers = csrf_headers(csrf)

        # 加载前预览为 0
        pre0 = await client.get("/api/workspace/sample/preview-clear")
        assert pre0.status_code == 200
        assert pre0.json()["data"]["has_sample"] is False
        assert pre0.json()["data"]["total"] == 0

        # 加载示例工作区（3 联系人 + 5 产品 + 示例事实/日程/待办/往来）
        loaded = await client.post("/api/workspace/sample/load", headers=headers)
        assert loaded.status_code == 200, loaded.text
        load_data = loaded.json()["data"]
        assert load_data["already_loaded"] is False
        assert load_data["counts"]["persons"] == 3
        assert load_data["counts"]["products"] == 5
        assert load_data["counts"]["facts"] >= 4
        assert load_data["counts"]["events"] >= 2

        # 幂等再次加载
        loaded2 = await client.post("/api/workspace/sample/load", headers=headers)
        assert loaded2.status_code == 200
        assert loaded2.json()["data"]["already_loaded"] is True

        # 预览清空只报示例行，不含真实人/真实产品
        pre1 = await client.get("/api/workspace/sample/preview-clear")
        assert pre1.status_code == 200
        assert pre1.json()["data"]["has_sample"] is True
        assert pre1.json()["data"]["counts"]["persons"] == 3
        assert pre1.json()["data"]["counts"]["products"] == 5

        # 清空示例工作区
        cleared = await client.delete("/api/workspace/sample", headers=headers)
        assert cleared.status_code == 200
        assert cleared.json()["data"]["deleted"]["persons"] == 3
        assert cleared.json()["data"]["deleted"]["products"] == 5

        # 清空后预览归零
        pre2 = await client.get("/api/workspace/sample/preview-clear")
        assert pre2.json()["data"]["has_sample"] is False
        assert pre2.json()["data"]["total"] == 0

    # 真实数据 100% 完好存在
    async with rls_session(single_user.id) as session:
        assert await session.get(Product, real_product_id) is not None
        from app.models.person import Person

        assert await session.get(Person, real_person_id) is not None


async def test_monthly_summary_api_and_validation(single_user: Account) -> None:
    await _make_real_person_and_product(single_user)
    current_month = date.today().strftime("%Y-%m")

    async with _v117_client() as client:
        await login(client, single_user)

        resp = await client.get(f"/api/workspace/monthly-summary?month={current_month}")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["month"] == current_month
        assert data["persons_maintained"] >= 1
        assert "facts_recorded" in data
        assert "followups_completed" in data
        assert "reminders_acted_on" in data
        assert "ledger_entries" in data
        assert isinstance(data["note"], str) and data["note"]

        # 非法月份格式返回 400 VALIDATION_ERROR
        bad = await client.get("/api/workspace/monthly-summary?month=bad-month")
        assert bad.status_code == 400
        assert bad.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_cross_user_rls_isolation_returns_404_via_api(
    two_users: tuple[Account, Account],
) -> None:
    user_a, user_b = two_users
    person_a_id, product_a_id = await _make_real_person_and_product(user_a)

    async with _v117_client() as client_a, _v117_client() as client_b:
        csrf_a = await login(client_a, user_a)
        csrf_b = await login(client_b, user_b)
        headers_a = csrf_headers(csrf_a)
        headers_b = csrf_headers(csrf_b)

        # A 软删自己的联系人并加载示例工作区
        r_a_del = await client_a.post(f"/api/trash/person/{person_a_id}", headers=headers_a)
        assert r_a_del.status_code == 200
        r_a_load = await client_a.post("/api/workspace/sample/load", headers=headers_a)
        assert r_a_load.status_code == 200

        # B 看不到 A 的回收站和示例数据
        assert (await client_b.get("/api/trash")).json()["data"]["total"] == 0
        preview_b = await client_b.get("/api/workspace/sample/preview-clear")
        assert preview_b.json()["data"]["total"] == 0

        # B 越权操作 A 的记录一律 404（绝不 403 泄露存在性）
        r_del = await client_b.post(f"/api/trash/product/{product_a_id}", headers=headers_b)
        assert r_del.status_code == 404
        assert r_del.json()["error"]["code"] == "NOT_FOUND"

        r_res = await client_b.post(f"/api/trash/person/{person_a_id}/restore", headers=headers_b)
        assert r_res.status_code == 404
        assert r_res.json()["error"]["code"] == "NOT_FOUND"
