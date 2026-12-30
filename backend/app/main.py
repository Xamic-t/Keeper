"""应用入口。启动、中间件、异常处理、路由挂载都在这里。"""

import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from app.api.router import api_router
from app.config import settings
from app.core.errors import register_exception_handlers
from app.core.http import close_http_client
from app.core.logging import setup_logging
from app.db import dispose_engine, engine
from app.services import harness
from app.services import slo as slo_service

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """应用生命周期。启动时初始化日志并做安全配置检查，退出时释放连接池。"""
    setup_logging()
    logger.info(
        "app starting name=%s env=%s version=%s",
        settings.app_name,
        settings.app_env,
        settings.app_version,
    )
    _assert_secret_key_is_safe()
    db_role = await _assert_database_role_respects_rls()
    logger.info(
        "runtime posture worker_mode=single app_env=%s rls_role=%s docs_enabled=%s "
        "openapi_enabled=%s secure_cookie=%s harness_enabled=%s harness_max_procs=%s "
        "harness_prewarm=%s harness_heap_mb=%s db_pool=%s+%s "
        "bg_concurrency=%s persistent_state=postgres(quotas,jobs,lockout,ratelimit)",
        settings.app_env,
        db_role,
        settings.is_dev,
        settings.app_env != "prod",
        settings.effective_cookie_secure,
        harness.available(),
        settings.harness_max_procs,
        settings.harness_prewarm,
        settings.harness_node_max_old_space_mb,
        settings.db_pool_size,
        settings.db_max_overflow,
        settings.bg_task_concurrency,
    )
    await _schedule_startup_harness_prewarm()
    yield
    await harness.shutdown_all()
    await close_http_client()
    await dispose_engine()
    logger.info("app stopped")


async def _schedule_startup_harness_prewarm() -> None:
    """应用启动时在后台预热主账号 Harness，让用户打开页面即命中热进程（0ms 等待）。

    仅在 `harness_prewarm=True` 且 Harness 可用时触发；单测环境 `harness_prewarm=False`
    自动跳过，任何异常只记日志，绝不阻塞应用启动。
    """
    if not settings.harness_prewarm or not harness.available():
        return
    try:
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT id FROM users WHERE is_active = true "
                        "ORDER BY (role = 'owner') DESC, id ASC LIMIT 1"
                    )
                )
            ).first()
        if row is not None:
            harness.schedule_prewarm(int(row.id))
            logger.info("harness startup prewarm scheduled user_id=%s", int(row.id))
    except Exception as exc:  # noqa: BLE001 - 启动预热是纯优化，绝不阻断服务启动
        logger.info("harness startup prewarm skipped reason=%s", type(exc).__name__)


def _assert_secret_key_is_safe() -> None:
    """SECRET_KEY 是伪造会话的钥匙：生产环境太短/占位必须拒启动。"""
    value = settings.secret_key.get_secret_value()
    placeholder_markers = ("change-me", "dev-only", "example")
    if settings.is_dev:
        if len(value) < 32 or any(marker in value.lower() for marker in placeholder_markers):
            logger.warning("SECRET_KEY 太弱或是占位值；开发环境放行，生产必须更换")
        return

    if len(value) < 32 or any(marker in value.lower() for marker in placeholder_markers):
        raise RuntimeError(
            "SECRET_KEY 未配置为强随机值。生成：\n"
            'python -c "import secrets;print(secrets.token_urlsafe(32))"'
        )


async def _assert_database_role_respects_rls() -> str:
    """确认应用连接角色不能绕过 RLS，并返回当前数据库角色名供启动日志记录。

    keeper（owner）在 Postgres 里是 BYPASSRLS，用它跑应用会让多用户隔离静默失效。
    开发环境只告警（本地可能还没建 keeper_app），生产环境直接拒启动。
    """
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT current_user, rolsuper, rolbypassrls "
                    "FROM pg_roles WHERE rolname = current_user"
                )
            )
        ).first()

    if row is None:
        return "unknown"
    role_name = str(row.current_user)
    if not (bool(row.rolsuper) or bool(row.rolbypassrls)):
        return role_name

    message = (
        "应用正在用可绕过 RLS 的数据库角色运行（current_user 是 superuser/owner）。"
        "请把 DATABASE_URL 改为 keeper_app，迁移用 DATABASE_URL_MIGRATE。"
    )
    if settings.is_dev:
        logger.warning(message)
        return role_name
    raise RuntimeError(message)


_CORS_ALLOWED_HEADERS = [
    "Authorization",
    "Content-Type",
    "X-CSRF-Token",
    "X-Client-Platform",
    "X-Idempotency-Key",
    "X-Sync-Token",
]


def create_app(
    *,
    app_env: str | None = None,
    cors_allow_origins: list[str] | None = None,
) -> FastAPI:
    """构造 FastAPI 实例；prod 环境关闭 /docs、/redoc 与 /openapi.json 减少暴露面。"""
    env = app_env or settings.app_env
    is_dev = env == "dev"
    is_prod = env == "prod"
    instance = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="私域关系维护 Agent —— 投喂、记住、判断、提醒",
        lifespan=lifespan,
        docs_url="/docs" if is_dev else None,
        redoc_url=None,
        openapi_url=None if is_prod else "/openapi.json",
    )
    configured_origins = (
        list(cors_allow_origins) if cors_allow_origins is not None else settings.cors_origins_list
    )
    dev_origins = ["http://localhost:5173", "http://127.0.0.1:5173"] if is_dev else []
    merged_origins = list(dict.fromkeys([*dev_origins, *configured_origins]))
    if "*" in merged_origins:
        raise ValueError("CORS allow_origins 不允许包含通配符 '*'（已启用 allow_credentials=True）")
    if merged_origins:
        instance.add_middleware(
            CORSMiddleware,
            allow_origins=merged_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=_CORS_ALLOWED_HEADERS,
        )

    @instance.middleware("http")
    async def access_log(request: Request, call_next: RequestResponseEndpoint) -> Response:
        trace_id = uuid.uuid4().hex[:12]
        request.state.trace_id = trace_id
        started = time.perf_counter()

        response = await call_next(request)

        duration = int((time.perf_counter() - started) * 1000)
        if request.url.path.startswith("/api/") and request.method != "OPTIONS":
            slo_service.record_api_sample(response.status_code, duration)
        logger.info(
            "request",
            extra={
                "trace_id": trace_id,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": duration,
            },
        )
        response.headers["X-Trace-Id"] = trace_id
        return response

    register_exception_handlers(instance)
    instance.include_router(api_router)
    return instance


app = create_app()
