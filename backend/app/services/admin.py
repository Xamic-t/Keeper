"""管理账号的业务规则，以及管理后台的汇总数据。API 层只取参数、调这里、返回。"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.clock import local_today
from app.core.errors import AppError, ErrorCode
from app.core.security import hash_password
from app.db import SessionLocal, scoped_session
from app.models.audit import AdminAuditLog
from app.models.user import User


async def list_users(session: AsyncSession) -> list[User]:
    """全部账号，按 id 排序。"""
    stmt = select(User).order_by(User.id)
    return list((await session.execute(stmt)).scalars().all())


async def record_audit(
    session: AsyncSession,
    *,
    actor_id: int,
    action: str,
    target_id: int | None,
    detail: dict[str, Any] | None = None,
) -> AdminAuditLog:
    """记一条管理员操作（D-8）。**不 commit**，跟主操作同一个事务提交。

    `detail` 只放结构化摘要：改了哪些字段、是否停用。
    **绝不放密码 / password_hash / 令牌**（`docs/06` §14.1）。
    """
    row = AdminAuditLog(
        user_id=actor_id,
        actor_id=actor_id,
        action=action,
        target_id=target_id,
        detail=detail or {},
    )
    session.add(row)
    return row


async def list_audit_logs(
    session: AsyncSession, *, offset: int = 0, limit: int = 50
) -> tuple[list[AdminAuditLog], int]:
    """审计列表，新的在前。"""
    total = (await session.execute(select(func.count()).select_from(AdminAuditLog))).scalar_one()
    rows = list(
        (
            await session.execute(
                select(AdminAuditLog)
                .order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return rows, total


async def _count_other_active_owners(session: AsyncSession, user_id: int) -> int:
    """除指定账号外，还剩几个可用 owner。"""
    return (
        await session.execute(
            select(func.count())
            .select_from(User)
            .where(User.role == "owner", User.is_active.is_(True), User.id != user_id)
        )
    ).scalar_one()


async def create_user(
    session: AsyncSession,
    *,
    actor_id: int,
    username: str,
    display_name: str | None,
    role: str,
    password: str,
) -> User:
    """新建账号；登录名重复返回 409。"""
    normalized = username.strip()
    existing = (
        await session.execute(select(User).where(User.username == normalized))
    ).scalar_one_or_none()
    if existing is not None:
        raise AppError(
            ErrorCode.CONFLICT,
            "这个登录名已经有了",
            status_code=409,
            detail={"field": "username"},
        )

    user = User(
        username=normalized,
        display_name=display_name,
        role=role,
        password_hash=hash_password(password),
        is_active=True,
    )
    session.add(user)
    # 先 flush 拿到 user.id 再写审计，保证 target_id 不为空；同一事务提交
    await session.flush()
    await record_audit(
        session,
        actor_id=actor_id,
        action="create_user",
        target_id=user.id,
        detail={"role": role},
    )
    await session.commit()
    return user


async def update_user(
    session: AsyncSession,
    user_id: int,
    *,
    actor_id: int,
    display_name: str | None = None,
    is_active: bool | None = None,
    role: str | None = None,
    password: str | None = None,
) -> User:
    """改账号状态、角色或密码；守住最后一个 owner。"""
    user = await session.get(User, user_id)
    if user is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个账号", status_code=404)

    if is_active is False:
        if user.id == actor_id:
            raise AppError(ErrorCode.INVALID_STATE, "不能禁用自己", status_code=400)
        if user.role == "owner" and await _count_other_active_owners(session, user_id) == 0:
            raise AppError(ErrorCode.INVALID_STATE, "不能禁用最后一个 owner", status_code=400)

    if role == "member" and user.role == "owner":
        if await _count_other_active_owners(session, user_id) == 0:
            raise AppError(
                ErrorCode.INVALID_STATE,
                "不能把最后一个 owner 改成 member",
                status_code=400,
            )

    # 审计要在改之前判断「变了什么」，改完再写行（D-8）
    audit_actions: list[tuple[str, dict[str, Any]]] = []
    if display_name is not None:
        user.display_name = display_name
        audit_actions.append(("update_user", {"display_name_changed": True}))
    if role is not None and role != user.role:
        user.role = role
        audit_actions.append(("update_role", {"role": role}))
    if is_active is not None and is_active != user.is_active:
        user.is_active = is_active
        audit_actions.append(
            ("enable_user" if is_active else "disable_user", {"is_active": is_active})
        )
    if password is not None:
        user.password_hash = hash_password(password)
        user.failed_attempts = 0
        user.locked_until = None
        # 只记「重置过」，绝不记密码本身
        audit_actions.append(("reset_password", {"password_reset": True}))

    session.add(user)
    for action, detail in audit_actions:
        await record_audit(
            session, actor_id=actor_id, action=action, target_id=user_id, detail=detail
        )
    await session.commit()
    return user


# ── 后台概览：账号 + 每个账号的行为量 ─────────────────────


async def overview(session: AsyncSession) -> dict[str, Any]:
    """管理后台的汇总数据：账号状态 + 每个账号的业务量与最近活动。

    为什么按账号逐个开 session：
      RLS 是按 `app.user_id` 隔离的，一次查询只能看到一个人的数据。
      后台要看"所有人的量"，就只能一个人一个人地数——20 人规模，
      每人一条 SQL（子查询合在一次往返里），总共 20 次往返，够快。
      **不给 RLS 开后门**（不加 is_owner 之类的旁路）：那等于把隔离交给一个开关，
      以后谁都能拿它越权。这里用的是"以该用户身份去数他自己的数"，
      数出来的是**数量**，不是内容。
    """
    users = await list_users(session)

    rows: list[dict[str, Any]] = []
    totals = {
        "persons": 0,
        "facts": 0,
        "todos_open": 0,
        "ledger": 0,
        "reminders_sent": 0,
        "raw_inputs": 0,
        "chat_messages": 0,
        "pending_confirmations": 0,
    }

    async with SessionLocal() as raw:
        revision = (await raw.execute(text("SELECT version_num FROM alembic_version"))).scalar()

    for user in users:
        stats = await _user_stats(user.id or 0)
        for key in totals:
            totals[key] += int(stats[key])
        rows.append(
            {
                "id": user.id,
                "username": user.username,
                "display_name": user.display_name,
                "role": user.role,
                "is_active": user.is_active,
                "created_at": user.created_at,
                "last_login_at": user.last_login_at,
                "last_active_at": _latest(
                    user.last_login_at, stats["last_chat_at"], stats["last_input_at"]
                ),
                **{key: int(stats[key]) for key in totals},
            }
        )

    # B-09：最近活跃账号排最前，从未活跃（None）排最后
    rows.sort(
        key=lambda row: (
            row["last_active_at"] is None,
            -(row["last_active_at"].timestamp()) if row["last_active_at"] is not None else 0.0,
            row["id"] or 0,
        )
    )

    return {
        "accounts": {
            "total": len(users),
            "owners": sum(1 for user in users if user.role == "owner"),
            "active": sum(1 for user in users if user.is_active),
            "disabled": sum(1 for user in users if not user.is_active),
        },
        "totals": totals,
        "users": rows,
        "system": {
            "app_env": settings.app_env,
            "app_version": settings.app_version,
            "migration": revision,
            "today": local_today().isoformat(),
        },
    }


async def _user_stats(user_id: int) -> dict[str, Any]:
    """以这个账号的身份数他自己的数（RLS 生效，只能看到自己的行）。"""
    stmt = text(
        """
        SELECT
            (SELECT count(*) FROM persons) AS persons,
            (SELECT count(*) FROM facts) AS facts,
            (
                (SELECT count(*) FROM facts WHERE status = 'pending')
                + (SELECT count(*) FROM events WHERE status = 'pending')
                + (SELECT count(*) FROM ledger WHERE status = 'pending')
                + (SELECT count(*) FROM persons WHERE status = 'pending')
            ) AS pending_confirmations,
            (SELECT count(*) FROM todos WHERE status = 'open') AS todos_open,
            (SELECT count(*) FROM ledger) AS ledger,
            (SELECT count(*) FROM reminders WHERE status = 'sent') AS reminders_sent,
            (SELECT count(*) FROM raw_inputs) AS raw_inputs,
            (SELECT count(*) FROM chat_messages) AS chat_messages,
            (SELECT max(created_at) FROM chat_messages) AS last_chat_at,
            (SELECT max(created_at) FROM raw_inputs) AS last_input_at
        """
    )
    async with scoped_session(user_id) as scoped:
        row = (await scoped.execute(stmt)).mappings().one()
    return dict(row)


async def _user_health_counts(user_id: int) -> dict[str, int]:
    """按单用户 RLS 统计队列、切片向量覆盖率与材料异常计数（零原文/零姓名）。"""
    stmt = text(
        """
        SELECT
            (SELECT count(*) FROM background_jobs WHERE status = 'pending') AS jobs_pending,
            (SELECT count(*) FROM background_jobs WHERE status = 'running') AS jobs_running,
            (SELECT count(*) FROM background_jobs WHERE status = 'failed') AS jobs_failed,
            (
                SELECT count(*) FROM background_jobs
                WHERE status = 'running'
                  AND locked_at IS NOT NULL
                  AND locked_at < (now() - interval '5 minutes')
            ) AS jobs_stale_running,
            (SELECT count(*) FROM vector_chunks) AS chunks_total,
            (
                SELECT count(*) FROM vector_chunks WHERE embedding IS NOT NULL
            ) AS chunks_embedded,
            (SELECT count(*) FROM raw_inputs WHERE status = 'pending') AS raw_pending,
            (SELECT count(*) FROM raw_inputs WHERE status = 'processing') AS raw_processing,
            (SELECT count(*) FROM raw_inputs WHERE status = 'failed') AS raw_failed
        """
    )
    async with scoped_session(user_id) as scoped:
        row = (await scoped.execute(stmt)).mappings().one()
    return {k: int(v or 0) for k, v in row.items()}


async def system_health(session: AsyncSession) -> dict[str, Any]:
    """Owner 只读系统健康聚合：后台队列积压、RAG 向量覆盖率、知识卡数与异常材料数。"""
    users = await list_users(session)
    agg = {
        "jobs_pending": 0,
        "jobs_running": 0,
        "jobs_failed": 0,
        "jobs_stale_running": 0,
        "chunks_total": 0,
        "chunks_embedded": 0,
        "raw_pending": 0,
        "raw_processing": 0,
        "raw_failed": 0,
    }
    for user in users:
        if user.id is None:
            continue
        counts = await _user_health_counts(user.id)
        for key in agg:
            agg[key] += counts[key]

    async with SessionLocal() as raw:
        catalog_chunks = int(
            (await raw.execute(text("SELECT count(*) FROM catalog_chunks"))).scalar() or 0
        )

    total_chunks = agg["chunks_total"]
    coverage_pct = (
        round((agg["chunks_embedded"] / total_chunks) * 100.0, 1) if total_chunks > 0 else 100.0
    )
    return {
        "jobs": {
            "pending": agg["jobs_pending"],
            "running": agg["jobs_running"],
            "failed": agg["jobs_failed"],
            "stale_running": agg["jobs_stale_running"],
        },
        "rag": {
            "total_chunks": total_chunks,
            "embedded_chunks": agg["chunks_embedded"],
            "coverage_pct": coverage_pct,
            "catalog_chunks": catalog_chunks,
        },
        "raw_inputs": {
            "pending": agg["raw_pending"],
            "processing": agg["raw_processing"],
            "failed": agg["raw_failed"],
        },
        "generated_at": datetime.now(UTC).isoformat(),
    }


async def retry_failed_jobs(session: AsyncSession, *, actor_id: int) -> int:
    """将所有失败的持久化后台任务重置为 pending 并记录管理员审计日志。"""
    users = await list_users(session)
    requeued = 0
    for user in users:
        if user.id is None:
            continue
        async with scoped_session(user.id) as scoped:
            res = await scoped.execute(
                text(
                    """
                    UPDATE background_jobs
                    SET status = 'pending',
                        attempts = 0,
                        locked_at = NULL,
                        finished_at = NULL,
                        last_error = NULL,
                        run_after = now()
                    WHERE status = 'failed'
                    """
                )
            )
            requeued += int(res.rowcount or 0)
            await scoped.commit()

    await record_audit(
        session,
        actor_id=actor_id,
        action="retry_failed_jobs",
        target_id=None,
        detail={"requeued": requeued},
    )
    await session.commit()
    return requeued


def _latest(*values: datetime | None) -> datetime | None:
    """取最近的一个时间点。全部为空就返回 None（前端显示"还没用过"）。"""
    candidates = [value for value in values if value is not None]
    return max(candidates) if candidates else None
