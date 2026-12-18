"""测试公用夹具。

**需要真实 Postgres**——RLS 只能在真库上验证，mock 掉了等于没测。
跑之前：`docker compose up -d db`。

三条约定：
  ① 每个用例用独立账号（随机用户名），teardown 删账号，级联清干净别人的数据
  ② 建账号走同步 engine —— 密码哈希是同步的，也避免把连接绑到错误的循环上
  ③ 业务查询走 rls_session()，它替路由做同一件事：SET LOCAL app.user_id
"""

import os

# D-9：**必须在 import app.config 之前**置位，否则 Settings 会把 dev 库的连接串缓存下来。
os.environ.setdefault("APP_ENV", "test")

import asyncio  # noqa: E402
import pathlib  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import uuid  # noqa: E402
from collections.abc import AsyncIterator, Iterator  # noqa: E402
from contextlib import asynccontextmanager  # noqa: E402
from dataclasses import dataclass  # noqa: E402

import httpx
import pytest
from sqlalchemy import bindparam, create_engine, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.ratelimit import login_limiter
from app.core.security import hash_password
from app.db import SessionLocal
from app.main import app
from app.services import idempotency
from app.services import preference_inference as pref_service
from app.services import profile as profile_service

TEST_PASSWORD = "Test-pass-123"
BACKEND_ROOT = pathlib.Path(__file__).resolve().parents[1]
_SESSION_LOOP: asyncio.AbstractEventLoop | None = None


@pytest.fixture(scope="session", autouse=True)
async def _capture_session_loop() -> AsyncIterator[None]:
    """记录 pytest-asyncio 的 session 事件循环，供同步 teardown 清理后台任务防锁死。"""
    global _SESSION_LOOP
    _SESSION_LOOP = asyncio.get_running_loop()
    yield
    _SESSION_LOOP = None


async def _cancel_bg_tasks_for(user_ids: set[int]) -> None:
    tasks: list[asyncio.Task[None]] = []
    for registry in (profile_service._SUMMARY_REFRESH_TASKS, pref_service._PREF_REFRESH_TASKS):
        for (uid, _pid), task in list(registry.items()):
            if uid in user_ids and not task.done():
                task.cancel()
                tasks.append(task)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture(autouse=True)
def _no_harness_prewarm(monkeypatch: pytest.MonkeyPatch) -> None:
    """测试里不许预热 Harness。

    每个用例都会建号登录，而登录会顺手预热助理进程——那意味着跑一次测试
    要起几十个 Node 子进程、往 data/harness 里拉几十个目录。预热是线上体验优化，
    测试里没有任何价值，直接关掉。
    """
    monkeypatch.setattr(settings, "harness_prewarm", False)


@pytest.fixture(autouse=True)
def _clean_idempotency() -> Iterator[None]:
    """写操作幂等缓存是进程内全局的，用例之间必须清干净。

    不清的话，前一个用例建的待办会把后一个用例的同参数请求「命中」掉，
    测试会莫名其妙少一条数据，而且只在全量跑时偶发。
    """
    idempotency.clear()
    yield
    idempotency.clear()


# 建账号/清账号用的同步引擎。psycopg 同时支持同步与异步驱动，
# 这里用同步是为了不跟 pytest 的事件循环纠缠。
_sync_engine = create_engine(settings.database_url, pool_pre_ping=True)


@pytest.fixture(scope="session", autouse=True)
def _migrate_test_database() -> None:
    """把 `keeper_test` 迁到 head（D-9）。

    为什么不 `metadata.create_all`：那会和迁移文件漂移——
    测试库结构必须和生产用**同一份迁移**建出来，否则 RLS 策略、索引、CHECK
    都可能对不上，测出来的绿是假的。

    幂等：已经是 head 时 alembic 直接返回，代价一次进程一次。
    """
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(BACKEND_ROOT),
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"测试库迁移失败：\n{result.stderr[-1200:]}")


@dataclass(frozen=True)
class Account:
    """测试账号。密码统一，方便接口测试直接登录。"""

    id: int
    username: str
    password: str = TEST_PASSWORD


def create_user(prefix: str = "t", role: str = "member") -> Account:
    """建一个账号。默认 member，需要验证 owner 权限时传 role="owner"。

    直接写 SQL 而不用 ORM：users 表没有开 RLS，也不该为测试引入额外封装。
    """
    username = f"{prefix}-{uuid.uuid4().hex[:10]}"
    with _sync_engine.begin() as conn:
        row = conn.execute(
            text(
                """
                INSERT INTO users
                    (username, password_hash, display_name, role, is_active,
                     failed_attempts, keep_original_images)
                VALUES (:username, :password_hash, :display_name, :role, true, 0, true)
                RETURNING id
                """
            ),
            {
                "username": username,
                "password_hash": hash_password(TEST_PASSWORD),
                "display_name": username,
                "role": role,
            },
        ).one()
    return Account(id=row[0], username=username)


def delete_users(*user_ids: int) -> None:
    """删账号。persons 等表靠外键 ON DELETE CASCADE 跟着清。"""
    if not user_ids:
        return
    if (
        _SESSION_LOOP is not None
        and not _SESSION_LOOP.is_running()
        and not _SESSION_LOOP.is_closed()
    ):
        _SESSION_LOOP.run_until_complete(_cancel_bg_tasks_for(set(user_ids)))
    with _sync_engine.begin() as conn:
        conn.execute(
            text("DELETE FROM users WHERE id IN :ids").bindparams(bindparam("ids", expanding=True)),
            {"ids": list(user_ids)},
        )


@asynccontextmanager
async def rls_session(user_id: int) -> AsyncIterator[AsyncSession]:
    """带 RLS 变量的 session，等价于路由里的 get_session。

    变量由 db.py 的 after_begin 事件下发，这里只往 session.info 放 user_id。
    """
    async with SessionLocal() as session:
        session.info["rls_user_id"] = user_id
        yield session


@asynccontextmanager
async def raw_session() -> AsyncIterator[AsyncSession]:
    """系统级 session（不设 RLS 变量），等价于 deps.get_raw_session。"""
    async with SessionLocal() as session:
        yield session


@pytest.fixture(autouse=True)
def _reset_rate_limiter() -> None:
    """登录限流（内存 + 持久化桶）在用例之间清干净，防止互相干扰。"""
    login_limiter.clear()
    with _sync_engine.begin() as conn:
        conn.execute(text("DELETE FROM rate_limit_buckets"))


@pytest.fixture
def two_users() -> Iterator[tuple[Account, Account]]:
    """两个互不相关的账号，用来验证 RLS 隔离。"""
    user_a = create_user("a")
    user_b = create_user("b")
    yield user_a, user_b
    delete_users(user_a.id, user_b.id)


@pytest.fixture
def single_user() -> Iterator[Account]:
    """单个账号，给不需要隔离验证的用例省点开销。"""
    user = create_user("s")
    yield user
    delete_users(user.id)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """在同一个事件循环里跑 ASGI 应用，不走真实网络端口。"""
    async with new_client() as http:
        yield http


@asynccontextmanager
async def new_client() -> AsyncIterator[httpx.AsyncClient]:
    """另起一个客户端（独立 cookie 罐）。验证双账号时用它。"""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
        yield http


async def login(client: httpx.AsyncClient, user: Account) -> str:
    """登录并返回 CSRF token。cookie 由 client 自己记住。"""
    response = await client.post(
        "/api/auth/login",
        json={"username": user.username, "password": user.password},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["csrf_token"]


def csrf_headers(csrf_token: str) -> dict[str, str]:
    """写操作要带的头。"""
    return {"X-CSRF-Token": csrf_token}
