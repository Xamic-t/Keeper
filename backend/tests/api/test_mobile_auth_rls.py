"""移动端双端认证（Bearer Session Token）、CORS 预检与跨租户 FORCE RLS 隔离测试。

覆盖 Stage 3 契约（`docs/技术架构/后端接口设计.md`、`specs/01-auth.md`）：
  1. `issue_bearer=True` / `X-Client-Platform: mobile` 登录与注册返回 `access_token`
  2. 仅携 `Authorization: Bearer`（无 Cookie/CSRF）可正常执行 GET/POST/PATCH/DELETE
  3. 携带无效/格式错误/过期 Bearer 时即便有合法 Cookie 也立即 401，绝不静默回退 Cookie
  4. 伪造 Bearer 绝不能绕过 CSRF 校验（403 FORBIDDEN）
  5. 双账号 Bearer 跨租户 FORCE RLS 严格隔离（A 建人 → B 列表空、详情/改/删全 404）
  6. 后台停用账号（`is_active=False`）后原 Bearer 令牌下一次请求立即 401
  7. `CORS_ALLOW_ORIGINS` 解析与 `OPTIONS` 预检放行白名单源、拦截非法源
"""

from __future__ import annotations

import uuid

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import text

from app.config import Settings
from app.core.security import create_session_token
from app.main import create_app
from app.models.user import User
from tests.conftest import (
    TEST_PASSWORD,
    Account,
    _sync_engine,
    create_user,
    csrf_headers,
    delete_users,
    login,
    new_client,
    raw_session,
)


def _bearer_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_settings_cors_origins_list_parses_comma_separated() -> None:
    cfg = Settings(
        secret_key="test-secret-key-for-cors-unit-check-32chars",
        cors_allow_origins=" capacitor://localhost , https://localhost, ,http://localhost ",
    )
    assert cfg.cors_origins_list == [
        "capacitor://localhost",
        "https://localhost",
        "http://localhost",
    ]

    empty_cfg = Settings(
        secret_key="test-secret-key-for-cors-unit-check-32chars",
        cors_allow_origins="",
    )
    assert empty_cfg.cors_origins_list == []

    with pytest.raises(ValidationError):
        Settings(
            secret_key="test-secret-key-for-cors-unit-check-32chars",
            cors_allow_origins="*",
        )

    with pytest.raises(ValidationError):
        Settings(
            secret_key="test-secret-key-for-cors-unit-check-32chars",
            cors_allow_origins="capacitor://localhost, *",
        )

    with pytest.raises(ValueError, match="通配符"):
        create_app(app_env="prod", cors_allow_origins=["*"])


@pytest.mark.asyncio
async def test_cors_preflight_allows_configured_origins_and_blocks_others() -> None:
    cors_app = create_app(
        app_env="prod",
        cors_allow_origins=["capacitor://localhost", "https://localhost"],
    )
    transport = httpx.ASGITransport(app=cors_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://corstest") as http:
        allowed = await http.options(
            "/api/auth/login",
            headers={
                "Origin": "capacitor://localhost",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization, Content-Type, X-Client-Platform",
            },
        )
        assert allowed.status_code == 200
        assert allowed.headers.get("access-control-allow-origin") == "capacitor://localhost"
        assert allowed.headers.get("access-control-allow-credentials") == "true"

        disallowed = await http.options(
            "/api/auth/login",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization, Content-Type",
            },
        )
        assert disallowed.headers.get("access-control-allow-origin") is None


async def test_login_issue_bearer_and_mobile_header(
    client: httpx.AsyncClient, single_user: Account
) -> None:
    # 1. 默认 Web 登录：不返回 access_token，仅种 Cookie + csrf_token
    web_resp = await client.post(
        "/api/auth/login",
        json={"username": single_user.username, "password": single_user.password},
    )
    assert web_resp.status_code == 200
    web_data = web_resp.json()["data"]
    assert web_data["access_token"] is None
    assert web_data["token_type"] is None

    # 2. issue_bearer=True 登录：返回 access_token + token_type="bearer"
    async with new_client() as c_body:
        resp_body = await c_body.post(
            "/api/auth/login",
            json={
                "username": single_user.username,
                "password": single_user.password,
                "issue_bearer": True,
            },
        )
        assert resp_body.status_code == 200
        body_data = resp_body.json()["data"]
        assert body_data["access_token"]
        assert body_data["token_type"] == "bearer"

    # 3. X-Client-Platform: mobile 请求头登录：同样返回 access_token
    async with new_client() as c_hdr:
        resp_hdr = await c_hdr.post(
            "/api/auth/login",
            json={"username": single_user.username, "password": single_user.password},
            headers={"X-Client-Platform": "mobile"},
        )
        assert resp_hdr.status_code == 200
        hdr_data = resp_hdr.json()["data"]
        assert hdr_data["access_token"]
        assert hdr_data["token_type"] == "bearer"


async def test_register_with_invite_returns_bearer_token_for_mobile() -> None:
    owner = create_user("own-mob", role="owner")
    created_user_id: int | None = None
    try:
        async with new_client() as owner_client:
            csrf = await login(owner_client, owner)
            inv_resp = await owner_client.post(
                "/api/admin/invites",
                json={"count": 1, "tier": "free", "expires_days": 7},
                headers=csrf_headers(csrf),
            )
            assert inv_resp.status_code in (200, 201), inv_resp.text
            code = inv_resp.json()["data"][0]["code"]

        new_username = f"mobreg-{uuid.uuid4().hex[:8]}"
        async with new_client() as reg_client:
            reg_resp = await reg_client.post(
                "/api/auth/register",
                json={
                    "invite_code": code,
                    "username": new_username,
                    "password": TEST_PASSWORD,
                    "display_name": "移动新用户",
                },
                headers={"X-Client-Platform": "mobile"},
            )
            assert reg_resp.status_code == 201, reg_resp.text
            reg_data = reg_resp.json()["data"]
            created_user_id = int(reg_data["user"]["id"])
            token = reg_data["access_token"]
            assert token
            assert reg_data["token_type"] == "bearer"

        # 独立零 Cookie 客户端仅带 Bearer 即可访问 /api/auth/me
        async with new_client() as mobile_client:
            me_resp = await mobile_client.get("/api/auth/me", headers=_bearer_headers(token))
            assert me_resp.status_code == 200
            assert me_resp.json()["data"]["username"] == new_username
    finally:
        ids = [owner.id]
        if created_user_id is not None:
            ids.append(created_user_id)
        delete_users(*ids)


async def test_bearer_only_requests_succeed_without_cookies_or_csrf(
    single_user: Account,
) -> None:
    async with new_client() as login_client:
        resp = await login_client.post(
            "/api/auth/login",
            json={
                "username": single_user.username,
                "password": single_user.password,
                "issue_bearer": True,
            },
        )
        assert resp.status_code == 200
        token = resp.json()["data"]["access_token"]

    # 全新客户端：零 Cookie、零 X-CSRF-Token，仅带 Authorization: Bearer
    async with new_client() as mobile_client:
        headers = _bearer_headers(token)

        me = await mobile_client.get("/api/auth/me", headers=headers)
        assert me.status_code == 200
        assert me.json()["data"]["id"] == single_user.id

        created = await mobile_client.post(
            "/api/persons",
            json={"nickname": "张总", "roles": ["decision_maker"]},
            headers=headers,
        )
        assert created.status_code == 201, created.text
        person_id = created.json()["data"]["id"]

        patched = await mobile_client.patch(
            f"/api/persons/{person_id}",
            json={"note": "季度汇报关键决策人"},
            headers=headers,
        )
        assert patched.status_code == 200
        assert patched.json()["data"]["note"] == "季度汇报关键决策人"

        deleted = await mobile_client.delete(f"/api/persons/{person_id}", headers=headers)
        assert deleted.status_code == 204


async def test_invalid_or_expired_bearer_returns_401_even_with_valid_cookie(
    client: httpx.AsyncClient, single_user: Account
) -> None:
    await login(client, single_user)
    assert (await client.get("/api/auth/me")).status_code == 200

    # 无效签名 Bearer：即便同请求带合法 Cookie，也必须 401，不许回退 Cookie
    bad_sig = await client.get("/api/auth/me", headers=_bearer_headers("tampered-token"))
    assert bad_sig.status_code == 401
    assert bad_sig.json()["error"]["code"] == "UNAUTHENTICATED"

    # 非 Bearer 方案的 Authorization 头：同样 401
    bad_scheme = await client.get("/api/auth/me", headers={"Authorization": "Basic dXNlcjpwYXNz"})
    assert bad_scheme.status_code == 401
    assert bad_scheme.json()["error"]["code"] == "UNAUTHENTICATED"

    # 已过期 Bearer 令牌：同样 401
    expired = create_session_token(single_user.id, max_age=-10)
    expired_resp = await client.get("/api/auth/me", headers=_bearer_headers(expired))
    assert expired_resp.status_code == 401
    assert expired_resp.json()["error"]["code"] == "UNAUTHENTICATED"


async def test_forged_bearer_does_not_bypass_csrf(
    client: httpx.AsyncClient, single_user: Account
) -> None:
    """攻击者伪造 Authorization: Bearer fake 企图跳过 Cookie 写请求的 CSRF 校验 → 必须 403。"""
    await login(client, single_user)
    resp = await client.post(
        "/api/persons",
        json={"nickname": "CSRF伪造测试"},
        headers=_bearer_headers("forged-invalid-bearer-token"),
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "FORBIDDEN"


async def test_dual_account_force_rls_isolation_via_bearer(
    two_users: tuple[Account, Account],
) -> None:
    """双账号均仅用 Bearer Token（无 Cookie/无 CSRF），验证 PostgreSQL FORCE RLS 严格隔离。"""
    user_a, user_b = two_users

    async with new_client() as login_a, new_client() as login_b:
        resp_a = await login_a.post(
            "/api/auth/login",
            json={"username": user_a.username, "password": user_a.password, "issue_bearer": True},
        )
        resp_b = await login_b.post(
            "/api/auth/login",
            json={"username": user_b.username, "password": user_b.password, "issue_bearer": True},
        )
        token_a = resp_a.json()["data"]["access_token"]
        token_b = resp_b.json()["data"]["access_token"]

    async with new_client() as mobile_a, new_client() as mobile_b:
        created = await mobile_a.post(
            "/api/persons",
            json={"nickname": "A的老板", "roles": ["decision_maker"]},
            headers=_bearer_headers(token_a),
        )
        assert created.status_code == 201
        person_a_id = created.json()["data"]["id"]

        # Account B 看不到 Account A 的人，且越权查/改/删一律 404
        list_b = await mobile_b.get("/api/persons", headers=_bearer_headers(token_b))
        assert list_b.status_code == 200
        assert list_b.json()["data"] == []
        assert list_b.json()["meta"]["total"] == 0

        detail_b = await mobile_b.get(
            f"/api/persons/{person_a_id}", headers=_bearer_headers(token_b)
        )
        assert detail_b.status_code == 404

        patch_b = await mobile_b.patch(
            f"/api/persons/{person_a_id}",
            json={"note": "越权写入"},
            headers=_bearer_headers(token_b),
        )
        assert patch_b.status_code == 404

        del_b = await mobile_b.delete(
            f"/api/persons/{person_a_id}", headers=_bearer_headers(token_b)
        )
        assert del_b.status_code == 404


async def test_disabled_account_bearer_rejected_immediately(single_user: Account) -> None:
    async with new_client() as login_client:
        resp = await login_client.post(
            "/api/auth/login",
            json={
                "username": single_user.username,
                "password": single_user.password,
                "issue_bearer": True,
            },
        )
        token = resp.json()["data"]["access_token"]

    async with new_client() as mobile_client:
        ok_resp = await mobile_client.get("/api/auth/me", headers=_bearer_headers(token))
        assert ok_resp.status_code == 200

        # 后台停用账号
        with _sync_engine.begin() as conn:
            conn.execute(
                text("UPDATE users SET is_active = false WHERE id = :uid"),
                {"uid": single_user.id},
            )

        # 立即被拒绝 401
        denied = await mobile_client.get("/api/auth/me", headers=_bearer_headers(token))
        assert denied.status_code == 401
        assert denied.json()["error"]["code"] == "UNAUTHENTICATED"

        # 复核用户表确实处于停用状态
        async with raw_session() as session:
            row = await session.get(User, single_user.id)
            assert row is not None and row.is_active is False
