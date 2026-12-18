"""数据库连接。引擎只建一次，session 按请求注入（见 deps.py）。

注意：echo 会把 SQL 连同参数一起打进日志，可能带出隐私数据，默认关闭。
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from weakref import WeakKeyDictionary

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session

from app.config import settings

logger = logging.getLogger(__name__)

engine: AsyncEngine = create_async_engine(
    settings.database_url,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_recycle=settings.db_pool_recycle,
    pool_timeout=settings.db_pool_timeout,
    pool_pre_ping=True,
    echo=settings.db_echo,
)

# 后台任务并发护栏（默认 Semaphore(4)），按事件循环隔离，防止同时开过多独立 session 挤爆连接池
_BG_SEMAPHORES: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    WeakKeyDictionary()
)


def get_bg_semaphore() -> asyncio.Semaphore:
    """获取当前事件循环下的后台抽取/异步刷新并发信号量（默认 4）。"""
    loop = asyncio.get_running_loop()
    sem = _BG_SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(settings.bg_task_concurrency)
        _BG_SEMAPHORES[loop] = sem
    return sem

SessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


@event.listens_for(Session, "after_begin")
def _inject_rls_user_id(
    session: Session,
    transaction: object,  # noqa: ARG001 — 事件签名固定
    connection: object,
) -> None:
    """每次事务开始时重放 RLS 变量。

    为什么需要：`set_config(..., is_local=true)` 与事务同生共死。service 里
    commit 之后事务结束，变量随之失效；同一 session 再查库会拿到空字符串，
    Postgres 会报 `invalid input syntax for type bigint: ""`。

    用 SQLAlchemy 官方事件（after_begin）在每次新事务开头补一次，
    调用方只需要在 `session.info["rls_user_id"]` 里放上当前用户。
    没放这个 key 的 session（系统级 session）不受影响。
    """
    user_id = session.info.get("rls_user_id")
    if user_id is None:
        return
    connection.exec_driver_sql(  # type: ignore[attr-defined]
        "SELECT set_config('app.user_id', %s, true)", (str(user_id),)
    )


async def check_database() -> dict[str, str]:
    """探测数据库连通性，供健康检查使用。不抛异常，只返回状态。"""
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return {"status": "ok"}
    except Exception as exc:  # noqa: BLE001 — 健康检查不该因为探测失败而崩
        # 只暴露异常类型，绝不返回连接串或堆栈
        logger.warning("database check failed: %s", type(exc).__name__)
        return {"status": "down", "reason": type(exc).__name__}


async def dispose_engine() -> None:
    """关闭连接池，在应用退出时调用。"""
    await engine.dispose()


@asynccontextmanager
async def scoped_session(user_id: int) -> AsyncIterator[AsyncSession]:
    """**唯一**登记 RLS 变量的地方（`docs/29` D-22）。

    以前 `session.info["rls_user_id"] = ...` 在 8 个文件里各写一遍，
    与 `AGENTS.md`「RLS 入口只有一处」不符；漏写一处就会报
    `invalid input syntax for type bigint: ""`，而且只在跑到那条路径时才发现。

    现在所有需要 RLS 的地方统一：

        async with scoped_session(user_id) as session:
            ...

    登记实现只有这一处，调用点可以有多处；`tests/test_architecture.py` 会断言
    `app/db.py` 之外不许再出现 `rls_user_id =` 赋值。
    """
    async with SessionLocal() as session:
        session.info["rls_user_id"] = user_id
        yield session
