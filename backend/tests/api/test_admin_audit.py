"""D-8：管理员操作审计——建号 / 停用 / 启用 / 重置密码都要留痕，且不记密码。

对应 `docs/29` D-8（用户 2026-12-08 拍板 B）、`ARCHITECTURE` v3.6 §23.5、`docs/06` §14.1。
"""

import httpx
import pytest

from tests.conftest import Account, create_user, csrf_headers, delete_users, login


@pytest.fixture
def owner() -> Account:
    account = create_user("aud", role="owner")
    yield account
    delete_users(account.id)


@pytest.fixture
def target() -> Account:
    account = create_user("tgt")
    yield account
    delete_users(account.id)


async def _logs(client: httpx.AsyncClient) -> list[dict]:
    response = await client.get("/api/admin/audit-logs", params={"size": 100})
    assert response.status_code == 200
    return response.json()["data"]


async def test_create_user_is_audited(client: httpx.AsyncClient, owner: Account) -> None:
    csrf = await login(client, owner)
    created = await client.post(
        "/api/admin/users",
        json={"username": f"aud-{owner.id}-x", "password": "Test-pass-123", "role": "member"},
        headers=csrf_headers(csrf),
    )
    assert created.status_code == 201

    logs = await _logs(client)
    assert any(row["action"] == "create_user" for row in logs)


async def test_password_reset_is_audited_without_password(
    client: httpx.AsyncClient, owner: Account, target: Account
) -> None:
    csrf = await login(client, owner)
    response = await client.patch(
        f"/api/admin/users/{target.id}",
        json={"password": "New-pass-123"},
        headers=csrf_headers(csrf),
    )
    assert response.status_code == 200

    logs = await _logs(client)
    reset = [row for row in logs if row["action"] == "reset_password"]
    assert reset, "重置密码必须留痕"
    # 隐私红线：审计里不许出现密码或哈希
    blob = str(reset[0])
    assert "New-pass-123" not in blob
    assert "argon2" not in blob.lower()


async def test_disable_and_enable_are_audited(
    client: httpx.AsyncClient, owner: Account, target: Account
) -> None:
    csrf = await login(client, owner)
    await client.patch(
        f"/api/admin/users/{target.id}", json={"is_active": False}, headers=csrf_headers(csrf)
    )
    await client.patch(
        f"/api/admin/users/{target.id}", json={"is_active": True}, headers=csrf_headers(csrf)
    )

    actions = [row["action"] for row in await _logs(client)]
    assert "disable_user" in actions and "enable_user" in actions


async def test_member_cannot_read_audit_logs(
    client: httpx.AsyncClient, target: Account
) -> None:
    await login(client, target)
    response = await client.get("/api/admin/audit-logs")
    assert response.status_code == 403


async def test_audit_logs_are_paginated(client: httpx.AsyncClient, owner: Account) -> None:
    csrf = await login(client, owner)
    for index in range(3):
        await client.post(
            "/api/admin/users",
            json={
                "username": f"aud-{owner.id}-p{index}",
                "password": "Test-pass-123",
                "role": "member",
            },
            headers=csrf_headers(csrf),
        )

    page = await client.get("/api/admin/audit-logs", params={"page": 1, "size": 2})
    body = page.json()
    assert len(body["data"]) == 2
    assert body["meta"]["total"] >= 3
    assert body["meta"]["total_pages"] >= 2
