"""D-21 / D-3 / D-17 的回归测试（2026-12-08 批量拍板）。

- D-21：三个列表接口的 `limit` / `size` 必须有上限，`?limit=999999` 会把整表拉出来。
- D-3：`APP_ENV != dev` 且没配 `APP_DB_PASSWORD` 时必须拒启动。
- D-17：幂等缓存必须晚于事务提交落盘。
"""

import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.services import idempotency
from app.services import conversation as conversation_service
from tests.conftest import Account, create_user, csrf_headers, delete_users, login


@pytest.fixture
def account() -> Account:
    user = create_user("lim")
    yield user
    delete_users(user.id)


# ── D-21 ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "path",
    [
        "/api/raw-inputs?limit=101",
        "/api/reminders?limit=101",
        "/api/persons/1/ledger?size=101",
    ],
)
async def test_list_limit_is_capped(
    client: httpx.AsyncClient, account: Account, path: str
) -> None:
    await login(client, account)
    response = await client.get(path)
    # 项目把请求校验错误统一映射成 400（docs/07），不是 FastAPI 默认的 422
    assert response.status_code == 400, f"{path} 应该因超出上限被拒"


async def test_list_limit_boundary_is_allowed(
    client: httpx.AsyncClient, account: Account
) -> None:
    await login(client, account)
    response = await client.get("/api/reminders?limit=100")
    assert response.status_code == 200


# ── D-3 ─────────────────────────────────────────────────────────────


def test_prod_without_app_db_password_refuses_to_start() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_env="prod", secret_key="x" * 42)


def test_dev_keeps_default_password() -> None:
    settings = Settings(_env_file=None, app_env="dev", secret_key="x" * 42)
    assert settings.app_db_password.get_secret_value() == "keeper"


# ── D-17 ────────────────────────────────────────────────────────────


async def test_idempotency_is_not_cached_before_commit(single_user: Account) -> None:
    """传入 pending_cache 时，execute_actions 期间**不许**落缓存——
    否则提交失败会留下「已创建」，用户重试拿到「10 分钟内已记过」而库里其实没有。"""
    from tests.conftest import rls_session  # noqa: PLC0415 - 只在这个用例里用

    pending: list[tuple[str, dict]] = []
    async with rls_session(single_user.id) as session:
        results, _rejected = await conversation_service.execute_actions(
            session,
            single_user.id,
            [{"type": "create_todo", "title": "给王姐回电话", "due_date": "2026-12-31"}],
            idempotency_text="给王姐回电话",
            pending_cache=pending,
        )

    assert results and results[0].ok
    assert pending, "成功的动作应该进待缓存队列"
    key, _payload = pending[0]
    assert idempotency.get(key) is None, "commit 之前不许落幂等缓存"
