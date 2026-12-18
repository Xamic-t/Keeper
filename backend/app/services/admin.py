"""管理账号的业务规则，以及管理后台的汇总数据。API 层只取参数、调这里、返回。"""

import csv
import io
import math
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.clock import local_today
from app.core.errors import AppError, ErrorCode
from app.core.sanitize import neutralize_formula_cell
from app.core.security import hash_password
from app.db import SessionLocal, scoped_session
from app.models.audit import AdminAuditLog
from app.models.invite import InviteCode
from app.models.quota import TenantQuota
from app.models.user import User
from app.services import quota as quota_service

# 估算单次 API 成本（CNY，用于商业毛利与单客单位经济效益核算）
UNIT_COST_EXTRACT_CNY = 0.015
UNIT_COST_CHAT_CNY = 0.008
UNIT_COST_ASR_PER_MIN_CNY = 0.030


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


async def update_user_quota(
    session: AsyncSession,
    target_user_id: int,
    *,
    actor_id: int,
    plan_tier: str | None = None,
    daily_extract_limit: int | None = None,
    monthly_extract_limit: int | None = None,
    daily_chat_limit: int | None = None,
    monthly_chat_limit: int | None = None,
    daily_asr_limit: int | None = None,
    monthly_asr_limit: int | None = None,
    monthly_asr_minutes_limit: int | None = None,
) -> TenantQuota:
    """Owner 调整指定账号的套餐档位或日/月额度上限并记审计日志。"""
    target = await session.get(User, target_user_id)
    if target is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个账号", status_code=404)

    updated = await quota_service.update_user_quota(
        target_user_id,
        plan_tier=plan_tier,
        daily_extract_limit=daily_extract_limit,
        monthly_extract_limit=monthly_extract_limit,
        daily_chat_limit=daily_chat_limit,
        monthly_chat_limit=monthly_chat_limit,
        daily_asr_limit=daily_asr_limit,
        monthly_asr_limit=monthly_asr_limit,
        monthly_asr_minutes_limit=monthly_asr_minutes_limit,
    )
    await record_audit(
        session,
        actor_id=actor_id,
        action="update_quota",
        target_id=target_user_id,
        detail={
            "plan_tier": updated.plan_tier,
            "daily_extract_limit": updated.daily_extract_limit,
            "monthly_extract_limit": updated.monthly_extract_limit,
            "daily_chat_limit": updated.daily_chat_limit,
            "monthly_chat_limit": updated.monthly_chat_limit,
            "monthly_asr_minutes_limit": updated.monthly_asr_minutes_limit,
        },
    )
    await session.commit()
    return updated


async def _user_commercial_slice(
    user: User,
    *,
    day_7: Any,
    day_30: Any,
    fallback_model: str,
) -> dict[str, Any]:
    """在单用户 RLS 上下文下汇总脱敏商业指标（严禁读取原文、人名、聊天内容）。"""
    uid = user.id or 0
    async with scoped_session(uid) as scoped:
        tq = await quota_service.ensure_quota(scoped, user_id=uid)
        await scoped.commit()

        usage_row = (
            await scoped.execute(
                text(
                    """
                    SELECT
                        COALESCE(SUM(extract_count), 0) AS extract_30d,
                        COALESCE(SUM(chat_turns), 0) AS chat_30d,
                        COALESCE(SUM(asr_count), 0) AS asr_30d,
                        COALESCE(SUM(asr_seconds), 0) AS asr_seconds_30d,
                        COUNT(DISTINCT usage_date) FILTER (WHERE usage_date >= :d7) AS days_7d,
                        COUNT(DISTINCT usage_date) AS days_30d
                    FROM ai_usage_daily
                    WHERE usage_date >= :d30
                    """
                ),
                {"d7": day_7, "d30": day_30},
            )
        ).mappings().one()

        activity_row = (
            await scoped.execute(
                text(
                    """
                    SELECT
                        (SELECT count(*) FROM raw_inputs WHERE created_at >= :dt7) AS raw_7d,
                        (SELECT count(*) FROM raw_inputs WHERE created_at >= :dt30) AS raw_30d,
                        (SELECT count(*) FROM raw_inputs
                         WHERE created_at >= :dt30 AND status = 'failed') AS raw_failed_30d,
                        (SELECT count(*) FROM chat_messages
                         WHERE created_at >= :dt7) AS chat_msg_7d,
                        (SELECT count(*) FROM chat_messages
                         WHERE created_at >= :dt30) AS chat_msg_30d,
                        (SELECT max(day) FROM temperature_snapshots) AS last_temp_day,
                        (SELECT max(sent_at) FROM reminders WHERE status = 'sent') AS last_rem_at
                    """
                ),
                {
                    "dt7": datetime.now(UTC) - timedelta(days=7),
                    "dt30": datetime.now(UTC) - timedelta(days=30),
                },
            )
        ).mappings().one()

        ext_rows = (
            await scoped.execute(
                text(
                    """
                    SELECT model_name, user_action, user_edits
                    FROM extraction_logs
                    WHERE created_at >= :dt30
                    """
                ),
                {"dt30": datetime.now(UTC) - timedelta(days=30)},
            )
        ).mappings().all()

        run_row = (
            await scoped.execute(
                text(
                    """
                    SELECT
                        count(*) FILTER (WHERE channel = 'harness') AS harness_runs,
                        count(*) FILTER (WHERE channel = 'native') AS native_runs,
                        count(*) FILTER (WHERE status = 'degraded') AS degraded_runs,
                        count(*) FILTER (WHERE status = 'failed') AS failed_runs
                    FROM agent_runs
                    WHERE started_at >= :dt30
                    """
                ),
                {"dt30": datetime.now(UTC) - timedelta(days=30)},
            )
        ).mappings().one()

    confirmed_cnt = 0
    rejected_cnt = 0
    edited_cnt = 0
    ext_fallback = 0
    for er in ext_rows:
        mname = str(er["model_name"] or "")
        if fallback_model and mname == fallback_model:
            ext_fallback += 1
        edits = er["user_edits"] if isinstance(er["user_edits"], dict) else {}
        counts = edits.get("counts") if isinstance(edits.get("counts"), dict) else None
        if counts:
            confirmed_cnt += int(counts.get("confirmed", 0))
            rejected_cnt += int(counts.get("rejected", 0))
            edited_cnt += int(counts.get("edited", 0))
        else:
            act = er["user_action"]
            if act == "confirmed":
                confirmed_cnt += 1
            elif act == "rejected":
                rejected_cnt += 1
            elif act == "edited":
                edited_cnt += 1

    decided = confirmed_cnt + edited_cnt + rejected_cnt
    acceptance_pct = (
        round(((confirmed_cnt + edited_cnt) / decided) * 100.0, 1) if decided > 0 else None
    )

    extract_30d = int(usage_row["extract_30d"] or 0)
    chat_30d = int(usage_row["chat_30d"] or 0)
    asr_30d = int(usage_row["asr_30d"] or 0)
    asr_min_30d = math.ceil(int(usage_row["asr_seconds_30d"] or 0) / 60)
    est_cost = round(
        extract_30d * UNIT_COST_EXTRACT_CNY
        + chat_30d * UNIT_COST_CHAT_CNY
        + asr_min_30d * UNIT_COST_ASR_PER_MIN_CNY,
        2,
    )

    now_utc = datetime.now(UTC)
    active_7d = bool(
        int(usage_row["days_7d"] or 0) > 0
        or int(activity_row["raw_7d"] or 0) > 0
        or int(activity_row["chat_msg_7d"] or 0) > 0
        or (user.last_login_at is not None and user.last_login_at >= now_utc - timedelta(days=7))
    )
    active_30d = bool(
        active_7d
        or int(usage_row["days_30d"] or 0) > 0
        or int(activity_row["raw_30d"] or 0) > 0
        or int(activity_row["chat_msg_30d"] or 0) > 0
        or (user.last_login_at is not None and user.last_login_at >= now_utc - timedelta(days=30))
    )

    return {
        "user": {
            "id": uid,
            "username": user.username,
            "display_name": user.display_name,
            "role": user.role,
            "is_active": user.is_active,
            "plan_tier": tq.plan_tier,
            "daily_extract_limit": tq.daily_extract_limit,
            "monthly_extract_limit": tq.monthly_extract_limit,
            "daily_chat_limit": tq.daily_chat_limit,
            "monthly_chat_limit": tq.monthly_chat_limit,
            "daily_asr_limit": tq.daily_asr_limit,
            "monthly_asr_limit": tq.monthly_asr_limit,
            "monthly_asr_minutes_limit": tq.monthly_asr_minutes_limit,
            "active_7d": active_7d,
            "active_30d": active_30d,
            "active_days_30d": int(usage_row["days_30d"] or 0),
            "extract_30d": extract_30d,
            "chat_30d": chat_30d,
            "asr_30d": asr_30d,
            "asr_minutes_30d": asr_min_30d,
            "extraction_confirmed": confirmed_cnt,
            "extraction_edited": edited_cnt,
            "extraction_rejected": rejected_cnt,
            "acceptance_rate_pct": acceptance_pct,
            "estimated_cost_cny": est_cost,
        },
        "sys": {
            "harness_runs": int(run_row["harness_runs"] or 0),
            "native_runs": int(run_row["native_runs"] or 0),
            "degraded_runs": int(run_row["degraded_runs"] or 0),
            "failed_runs": int(run_row["failed_runs"] or 0),
            "ext_total": len(ext_rows),
            "ext_fallback": ext_fallback,
            "raw_failed_30d": int(activity_row["raw_failed_30d"] or 0),
            "last_temp_day": activity_row["last_temp_day"],
            "last_rem_at": activity_row["last_rem_at"],
        },
    }


async def commercial_metrics(session: AsyncSession) -> dict[str, Any]:
    """Owner 商业运营 & AI 成本驾驶舱聚合（严格零隐私原文，只输出聚合数字）。"""
    users = await list_users(session)
    today = local_today()
    day_7 = today - timedelta(days=6)
    day_30 = today - timedelta(days=29)

    user_rows: list[dict[str, Any]] = []
    harness_runs = 0
    native_runs = 0
    degraded_runs = 0
    failed_runs = 0
    ext_total = 0
    ext_fallback = 0
    raw_failed_30d = 0
    last_temp_day: Any = None
    last_rem_at: datetime | None = None

    for user in users:
        sliced = await _user_commercial_slice(
            user,
            day_7=day_7,
            day_30=day_30,
            fallback_model=settings.fallback_model,
        )
        user_rows.append(sliced["user"])
        s = sliced["sys"]
        harness_runs += s["harness_runs"]
        native_runs += s["native_runs"]
        degraded_runs += s["degraded_runs"]
        failed_runs += s["failed_runs"]
        ext_total += s["ext_total"]
        ext_fallback += s["ext_fallback"]
        raw_failed_30d += s["raw_failed_30d"]
        if s["last_temp_day"] is not None and (
            last_temp_day is None or s["last_temp_day"] > last_temp_day
        ):
            last_temp_day = s["last_temp_day"]
        if s["last_rem_at"] is not None and (
            last_rem_at is None or s["last_rem_at"] > last_rem_at
        ):
            last_rem_at = s["last_rem_at"]

    # 邀请码汇总与系统队列状态
    inv_rows = list((await session.execute(select(InviteCode))).scalars().all())
    now_utc = datetime.now(UTC)
    active_invites = sum(
        1
        for i in inv_rows
        if i.revoked_at is None
        and i.used_by is None
        and (i.expires_at is None or i.expires_at > now_utc)
    )
    used_invites = sum(1 for i in inv_rows if i.used_by is not None)

    health = await system_health(session)

    total_runs = harness_runs + native_runs
    harness_ratio_pct = round((harness_runs / total_runs) * 100.0, 1) if total_runs > 0 else 0.0
    fallback_rate_pct = round((ext_fallback / ext_total) * 100.0, 1) if ext_total > 0 else 0.0
    ext_fail_denom = ext_total + raw_failed_30d
    failure_rate_pct = (
        round((raw_failed_30d / ext_fail_denom) * 100.0, 1) if ext_fail_denom > 0 else 0.0
    )

    tot_conf = sum(r["extraction_confirmed"] + r["extraction_edited"] for r in user_rows)
    tot_decided = tot_conf + sum(r["extraction_rejected"] for r in user_rows)
    avg_accept_pct = round((tot_conf / tot_decided) * 100.0, 1) if tot_decided > 0 else None

    sched_status = "healthy"
    if health["jobs"]["failed"] > 0 or health["jobs"]["stale_running"] > 0:
        sched_status = "attention"
    elif last_temp_day is None and last_rem_at is None:
        sched_status = "idle"

    user_rows.sort(key=lambda r: (-r["estimated_cost_cny"], -r["extract_30d"], r["id"]))

    return {
        "totals": {
            "total_users": len(user_rows),
            "active_users_7d": sum(1 for r in user_rows if r["active_7d"]),
            "active_users_30d": sum(1 for r in user_rows if r["active_30d"]),
            "total_extract_30d": sum(r["extract_30d"] for r in user_rows),
            "total_chat_30d": sum(r["chat_30d"] for r in user_rows),
            "total_asr_minutes_30d": sum(r["asr_minutes_30d"] for r in user_rows),
            "total_estimated_cost_cny": round(
                sum(r["estimated_cost_cny"] for r in user_rows), 2
            ),
            "avg_acceptance_rate_pct": avg_accept_pct,
            "active_invites": active_invites,
            "used_invites": used_invites,
        },
        "runtime": {
            "harness_runs": harness_runs,
            "native_runs": native_runs,
            "degraded_runs": degraded_runs,
            "failed_runs": failed_runs,
            "harness_ratio_pct": harness_ratio_pct,
            "extraction_total": ext_total,
            "extraction_fallback": ext_fallback,
            "extraction_failed": raw_failed_30d,
            "fallback_rate_pct": fallback_rate_pct,
            "failure_rate_pct": failure_rate_pct,
            "scheduler_status": sched_status,
            "last_temperature_snapshot_day": last_temp_day.isoformat() if last_temp_day else None,
            "last_reminder_sent_at": last_rem_at.isoformat() if last_rem_at else None,
            "jobs_pending": health["jobs"]["pending"],
            "jobs_failed": health["jobs"]["failed"],
        },
        "users": user_rows,
        "generated_at": now_utc.isoformat(),
    }


async def export_commercial_csv(session: AsyncSession) -> str:
    """导出脱敏商业运营汇总 CSV（全单元格做防公式注入中和，不含任何客户原文隐私）。"""
    metrics = await commercial_metrics(session)
    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM 方便 Excel 直接打开不乱码
    writer = csv.writer(buf)
    writer.writerow(
        [
            "账号ID",
            "登录名",
            "显示名",
            "角色",
            "状态",
            "套餐档位",
            "7日活跃",
            "30日活跃",
            "30日抽取次数",
            "30日对话轮次",
            "30日语音分钟",
            "抽取采纳率(%)",
            "30日预估成本(CNY)",
        ]
    )
    for row in metrics["users"]:
        raw_cells = [
            row["id"],
            row["username"],
            row["display_name"] or "",
            row["role"],
            "启用" if row["is_active"] else "停用",
            row["plan_tier"],
            "是" if row["active_7d"] else "否",
            "是" if row["active_30d"] else "否",
            row["extract_30d"],
            row["chat_30d"],
            row["asr_minutes_30d"],
            "" if row["acceptance_rate_pct"] is None else row["acceptance_rate_pct"],
            f"{row['estimated_cost_cny']:.2f}",
        ]
        writer.writerow([neutralize_formula_cell(c) for c in raw_cells])
    return buf.getvalue()
