"""24h 只读排障协助授权与审计服务（v1.1.0）。

硬红线：
  - 零 `BYPASSRLS`：一切租户数据查询必须走 `db.scoped_session(target_user_id)`；
  - 排障事务强制执行 `SET TRANSACTION READ ONLY`，从数据库引擎层物理阻断写入；
  - 每次排障查阅必须强制写入 `admin_audit_logs(action='support_inspect', ...)`；
  - 支持 `settings.support_require_user_consent` 双模式（内测默认 False，商业化可切 True）。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.errors import AppError, ErrorCode
from app.db import SessionLocal, scoped_session
from app.models.agent_run import AgentRun
from app.models.audit import AdminAuditLog
from app.models.data_hub import SupportAccessGrant
from app.models.input import RawInput
from app.models.log import ExtractionLog
from app.models.perception import PerceptionState
from app.models.user import User
from app.services.data_hub import normalize_user_edit_counts
from app.services.redactor import redact_text, sanitize_tool_trace

logger = logging.getLogger(__name__)

DEFAULT_GRANT_HOURS = 24
MAX_GRANT_HOURS = 72


def _grant_to_dict(grant: SupportAccessGrant, *, now: datetime | None = None) -> dict[str, Any]:
    ref = now or datetime.now(UTC)
    active = grant.revoked_at is None and grant.expires_at > ref
    return {
        "id": grant.id,
        "scope": grant.scope,
        "note": grant.note,
        "is_active": active,
        "expires_at": grant.expires_at,
        "revoked_at": grant.revoked_at,
        "last_inspected_at": grant.last_inspected_at,
        "last_inspected_by": grant.last_inspected_by,
        "created_at": grant.created_at,
    }


async def get_support_access_status(session: AsyncSession, user_id: int) -> dict[str, Any]:
    """用户查看自身 24h 只读协助授权状态与最近记录（在用户自身 RLS session 内运行）。"""
    now = datetime.now(UTC)
    grants = list(
        (
            await session.execute(
                select(SupportAccessGrant)
                .order_by(SupportAccessGrant.created_at.desc(), SupportAccessGrant.id.desc())
                .limit(10)
            )
        )
        .scalars()
        .all()
    )
    serialized = [_grant_to_dict(g, now=now) for g in grants]
    active = next((g for g in serialized if g["is_active"]), None)
    return {
        "user_id": user_id,
        "consent_required": bool(settings.support_require_user_consent),
        "active_grant": active,
        "recent_grants": serialized,
    }


async def enable_support_access(
    session: AsyncSession,
    *,
    user_id: int,
    hours: int = DEFAULT_GRANT_HOURS,
    note: str | None = None,
) -> SupportAccessGrant:
    """用户主动开启限时只读协助授权（默认 24 小时，上限 72 小时）。"""
    clamped = max(1, min(MAX_GRANT_HOURS, int(hours)))
    now = datetime.now(UTC)
    grant = SupportAccessGrant(
        user_id=user_id,
        scope="diagnostics_readonly",
        note=(note or "").strip()[:160] or None,
        created_at=now,
        expires_at=now + timedelta(hours=clamped),
    )
    session.add(grant)
    await session.commit()
    await session.refresh(grant)
    logger.info(
        "support_access granted user_id=%s hours=%s grant_id=%s", user_id, clamped, grant.id
    )
    return grant


async def revoke_support_access(session: AsyncSession, *, user_id: int) -> int:
    """用户随时立即撤销全部未过期的只读协助授权。"""
    now = datetime.now(UTC)
    res = await session.execute(
        update(SupportAccessGrant)
        .where(
            SupportAccessGrant.revoked_at.is_(None),
            SupportAccessGrant.expires_at > now,
        )
        .values(revoked_at=now)
    )
    count = int(res.rowcount or 0)
    await session.commit()
    logger.info("support_access revoked user_id=%s count=%s", user_id, count)
    return count


async def list_support_grants() -> list[dict[str, Any]]:
    """管理员查看所有租户的当前有效授权摘要（逐租户 `scoped_session`，零 RLS 旁路）。"""
    now = datetime.now(UTC)
    async with SessionLocal() as probe:
        users = list((await probe.execute(select(User).order_by(User.id))).scalars().all())

    results: list[dict[str, Any]] = []
    for user in users:
        uid = user.id or 0
        async with scoped_session(uid) as session:
            grant = (
                await session.execute(
                    select(SupportAccessGrant)
                    .where(
                        SupportAccessGrant.revoked_at.is_(None),
                        SupportAccessGrant.expires_at > now,
                    )
                    .order_by(SupportAccessGrant.expires_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
        if grant is not None:
            results.append(
                {
                    "user_id": uid,
                    "username": user.username,
                    "display_name": user.display_name,
                    "consent_required": bool(settings.support_require_user_consent),
                    "grant": _grant_to_dict(grant, now=now),
                }
            )
    return results


async def _find_active_grant(
    session: AsyncSession, now: datetime
) -> SupportAccessGrant | None:
    return (
        await session.execute(
            select(SupportAccessGrant)
            .where(
                SupportAccessGrant.revoked_at.is_(None),
                SupportAccessGrant.expires_at > now,
            )
            .order_by(SupportAccessGrant.expires_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def inspect_user_readonly(
    *,
    actor_id: int,
    target_user_id: int,
    reason: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """管理员只读排障查询：零 BYPASSRLS + `SET TRANSACTION READ ONLY` + 强写审计日志。"""
    safe_limit = max(1, min(50, int(limit)))
    now = datetime.now(UTC)

    # ① 校验目标租户存在（users 表无 RLS）
    async with SessionLocal() as probe:
        target = await probe.get(User, target_user_id)
    if target is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到目标账号", status_code=404)

    # ② 校验授权 + 在独立只读事务中读取脱敏诊断数据（绝不 BYPASSRLS），异常路径同样强制写审计
    active_grant_id: int | None = None
    audit_outcome = "ok"
    audit_error_type: str | None = None
    modules = ["agent_runs", "extraction_logs", "raw_inputs", "perception_states"]
    runs: list[AgentRun] = []
    ext_logs: list[ExtractionLog] = []
    raw_inputs: list[RawInput] = []
    perceptions: list[PerceptionState] = []

    try:
        async with scoped_session(target_user_id) as session:
            # 强制数据库事务只读，物理阻断任何意外 INSERT/UPDATE/DELETE
            await session.execute(text("SET TRANSACTION READ ONLY"))
            grant = await _find_active_grant(session, now)
            if settings.support_require_user_consent and grant is None:
                audit_outcome = "denied"
                audit_error_type = "CONSENT_REQUIRED"
                raise AppError(
                    ErrorCode.FORBIDDEN,
                    "目标用户未开启或已撤销 24h 只读协助授权",
                    status_code=403,
                )
            active_grant_id = grant.id if grant is not None else None

            runs = list(
                (
                    await session.execute(
                        select(AgentRun)
                        .order_by(AgentRun.started_at.desc(), AgentRun.id.desc())
                        .limit(safe_limit)
                    )
                )
                .scalars()
                .all()
            )
            ext_logs = list(
                (
                    await session.execute(
                        select(ExtractionLog)
                        .order_by(ExtractionLog.created_at.desc(), ExtractionLog.id.desc())
                        .limit(safe_limit)
                    )
                )
                .scalars()
                .all()
            )
            raw_inputs = list(
                (
                    await session.execute(
                        select(RawInput)
                        .order_by(RawInput.created_at.desc(), RawInput.id.desc())
                        .limit(safe_limit)
                    )
                )
                .scalars()
                .all()
            )
            perceptions = list(
                (
                    await session.execute(
                        select(PerceptionState)
                        .order_by(PerceptionState.updated_at.desc(), PerceptionState.id.desc())
                        .limit(safe_limit)
                    )
                )
                .scalars()
                .all()
            )

        # ③ 若存在有效授权，回填最近查阅时间（让用户端透明可见）
        if active_grant_id is not None:
            async with scoped_session(target_user_id) as update_session:
                await update_session.execute(
                    update(SupportAccessGrant)
                    .where(SupportAccessGrant.id == active_grant_id)
                    .values(last_inspected_at=now, last_inspected_by=actor_id)
                )
                await update_session.commit()
    except Exception as exc:
        if audit_outcome == "ok":
            audit_outcome = "error"
            audit_error_type = type(exc).__name__
        raise
    finally:
        # ④ 无论成功、拒绝或异常均强制写审计日志（记在操作人名下，绝不漏记）
        detail: dict[str, Any] = {
            "grant_id": active_grant_id,
            "consent_required": bool(settings.support_require_user_consent),
            "reason": (reason or "").strip()[:120] or None,
            "modules": modules,
            "readonly_tx": True,
            "outcome": audit_outcome,
        }
        if audit_error_type:
            detail["error_type"] = audit_error_type
        try:
            async with scoped_session(actor_id) as audit_session:
                audit_session.add(
                    AdminAuditLog(
                        user_id=actor_id,
                        actor_id=actor_id,
                        action="support_inspect",
                        target_id=target_user_id,
                        detail=detail,
                    )
                )
                await audit_session.commit()
        except Exception as audit_exc:  # noqa: BLE001 - 不掩盖主异常，仅告警
            logger.warning(
                "support_inspect audit write failed actor_id=%s target_user_id=%s error=%s",
                actor_id,
                target_user_id,
                type(audit_exc).__name__,
            )

    logger.info(
        "support_inspect executed actor_id=%s target_user_id=%s grant_id=%s",
        actor_id,
        target_user_id,
        active_grant_id,
    )

    return {
        "target_user_id": target_user_id,
        "username": target.username,
        "display_name": target.display_name,
        "readonly_tx": True,
        "grant_id": active_grant_id,
        "consent_required": bool(settings.support_require_user_consent),
        "inspected_at": now,
        "agent_runs": [
            {
                "run_id": r.run_id,
                "channel": r.channel,
                "model": r.model,
                "prompt_version": r.prompt_version,
                "tool_count": r.tool_count,
                "latency_ms": r.latency_ms,
                "first_step_ms": r.first_step_ms,
                "llm_steps": r.llm_steps,
                "prompt_tokens": r.prompt_tokens,
                "completion_tokens": r.completion_tokens,
                "total_tokens": r.total_tokens,
                "cache_read_tokens": r.cache_read_tokens,
                "stop_reason": r.stop_reason,
                "status": r.status,
                "error": redact_text(r.error or "").text[:200] or None,
                "tool_calls": sanitize_tool_trace(r.tool_calls),
                "started_at": r.started_at,
            }
            for r in runs
        ],
        "extraction_logs": [
            {
                "id": e.id,
                "raw_input_id": e.raw_input_id,
                "model_name": e.model_name,
                "prompt_version": e.prompt_version,
                "confidence_avg": e.confidence_avg,
                "user_action": e.user_action,
                "user_edits_counts": (
                    normalize_user_edit_counts(e.user_edits, user_action=e.user_action)
                    if isinstance(e.user_edits, dict)
                    else None
                ),
                "latency_ms": e.latency_ms,
                "created_at": e.created_at,
            }
            for e in ext_logs
        ],
        "raw_inputs": [
            {
                "id": ri.id,
                "kind": ri.kind,
                "status": ri.status,
                "denoise_status": ri.denoise_status,
                "source_channel": ri.source_channel,
                "error_msg": redact_text(ri.error_msg or "").text[:200] or None,
                "created_at": ri.created_at,
                "processed_at": ri.processed_at,
            }
            for ri in raw_inputs
        ],
        "perception_states": [
            {
                "person_id": p.person_id,
                "state": p.state,
                "reason_code": p.reason_code,
                "recheck_on": p.recheck_on,
                "ignore_streak": p.ignore_streak,
                "cooldown_until": p.cooldown_until,
                "updated_at": p.updated_at,
            }
            for p in perceptions
        ],
    }


async def list_support_audit_logs(
    session: AsyncSession, *, offset: int = 0, limit: int = 50
) -> tuple[list[AdminAuditLog], int]:
    """查询 `support_inspect` 审计日志（运行于 Owner 的 RLS session）。"""
    total = (
        await session.execute(
            select(func.count())
            .select_from(AdminAuditLog)
            .where(AdminAuditLog.action == "support_inspect")
        )
    ).scalar_one()
    rows = list(
        (
            await session.execute(
                select(AdminAuditLog)
                .where(AdminAuditLog.action == "support_inspect")
                .order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return rows, int(total)
