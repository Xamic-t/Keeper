"""一次性邀请码管理与自助注册核销（v1.5.0 Day 8）。

核心安全不变量：
  1. 核销时使用 `SELECT ... FOR UPDATE` 行锁，保证同一邀请码在高并发下只能成功注册 1 次；
  2. 注册失败（如用户名冲突）绝不消费邀请码；
  3. 仅 owner 可创建与作废邀请码，全部写操作记入 `admin_audit_logs`；
  4. 新账号注册成功后自动按邀请码 `plan_tier` 激活 `tenant_quotas`。
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.security import hash_password
from app.models.invite import InviteCode
from app.models.user import User
from app.services import admin as admin_service
from app.services import quota as quota_service

logger = logging.getLogger(__name__)

# 去掉易混淆字符 0/O/1/I
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
ALLOWED_INVITE_TIERS = frozenset({"trial", "standard", "pro"})


def _generate_code() -> str:
    part1 = "".join(secrets.choice(_ALPHABET) for _ in range(4))
    part2 = "".join(secrets.choice(_ALPHABET) for _ in range(4))
    return f"KPR-{part1}-{part2}"


def compute_invite_status(invite: InviteCode, *, now: datetime | None = None) -> str:
    """计算邀请码当前展示状态：active / used / expired / revoked。"""
    if invite.revoked_at is not None:
        return "revoked"
    if invite.used_by is not None or invite.used_at is not None:
        return "used"
    ref_now = now or datetime.now(UTC)
    if invite.expires_at is not None and invite.expires_at <= ref_now:
        return "expired"
    return "active"


async def create_invites(
    session: AsyncSession,
    *,
    actor_id: int,
    count: int = 1,
    plan_tier: str = "standard",
    expires_in_days: int | None = 30,
    note: str | None = None,
) -> list[InviteCode]:
    """Owner 生成 1-20 个一次性邀请码，并记录审计日志。"""
    if plan_tier not in ALLOWED_INVITE_TIERS:
        raise AppError(ErrorCode.VALIDATION_ERROR, "套餐档位不支持", status_code=400)
    if count < 1 or count > 20:
        raise AppError(ErrorCode.VALIDATION_ERROR, "单次最多生成 20 个邀请码", status_code=400)

    expires_at = (
        datetime.now(UTC) + timedelta(days=expires_in_days)
        if expires_in_days is not None and expires_in_days > 0
        else None
    )
    clean_note = (note or "").strip()[:120] or None

    created: list[InviteCode] = []
    for _ in range(count):
        code = _generate_code()
        row = InviteCode(
            code=code,
            plan_tier=plan_tier,
            note=clean_note,
            expires_at=expires_at,
            created_by=actor_id,
        )
        session.add(row)
        created.append(row)

    await session.flush()
    await admin_service.record_audit(
        session,
        actor_id=actor_id,
        action="create_invite",
        target_id=None,
        detail={"count": count, "plan_tier": plan_tier, "expires_in_days": expires_in_days},
    )
    await session.commit()
    return created


async def list_invites(session: AsyncSession, *, limit: int = 100) -> list[dict[str, Any]]:
    """列出邀请码及使用状态（仅 owner 调用）。"""
    rows = list(
        (
            await session.execute(
                select(InviteCode)
                .order_by(InviteCode.created_at.desc(), InviteCode.id.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    user_ids = {u for row in rows for u in (row.created_by, row.used_by) if u is not None}
    username_map: dict[int, str] = {}
    if user_ids:
        users = (
            await session.execute(select(User.id, User.username).where(User.id.in_(user_ids)))
        ).all()
        username_map = {int(uid): uname for uid, uname in users if uid is not None}

    now = datetime.now(UTC)
    return [
        {
            "id": row.id or 0,
            "code": row.code,
            "plan_tier": row.plan_tier,
            "note": row.note,
            "status": compute_invite_status(row, now=now),
            "expires_at": row.expires_at,
            "created_by_username": username_map.get(row.created_by or 0),
            "used_by": row.used_by,
            "used_by_username": username_map.get(row.used_by or 0),
            "used_at": row.used_at,
            "revoked_at": row.revoked_at,
            "created_at": row.created_at,
        }
        for row in rows
    ]


async def revoke_invite(
    session: AsyncSession,
    *,
    invite_id: int,
    actor_id: int,
) -> InviteCode:
    """作废一个未使用的邀请码。已使用的邀请码不可作废。"""
    row = await session.get(InviteCode, invite_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个邀请码", status_code=404)
    if row.used_by is not None or row.used_at is not None:
        raise AppError(ErrorCode.INVALID_STATE, "这个邀请码已被使用，不能作废", status_code=400)
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
        session.add(row)
        await admin_service.record_audit(
            session,
            actor_id=actor_id,
            action="revoke_invite",
            target_id=None,
            detail={"invite_id": invite_id, "code_prefix": row.code[:8]},
        )
        await session.commit()
    return row


async def register_with_invite(
    session: AsyncSession,
    *,
    invite_code: str,
    username: str,
    password: str,
    display_name: str | None = None,
) -> tuple[User, str]:
    """凭一次性邀请码注册新账号并自动激活对应套餐配额。"""
    normalized_code = invite_code.strip().upper()
    normalized_user = username.strip()
    if not normalized_code:
        raise AppError(ErrorCode.INVALID_INVITE_CODE, "请输入有效的邀请码", status_code=400)
    if not normalized_user:
        raise AppError(ErrorCode.VALIDATION_ERROR, "登录名不能为空", status_code=400)

    # 行锁防止同一邀请码被并发请求核销两次
    invite = (
        await session.execute(
            select(InviteCode).where(InviteCode.code == normalized_code).with_for_update()
        )
    ).scalar_one_or_none()
    if invite is None:
        raise AppError(ErrorCode.INVALID_INVITE_CODE, "邀请码不存在，请核对后再试", status_code=400)

    now = datetime.now(UTC)
    if invite.revoked_at is not None:
        raise AppError(ErrorCode.INVALID_INVITE_CODE, "该邀请码已作废", status_code=400)
    if invite.used_by is not None or invite.used_at is not None:
        raise AppError(ErrorCode.INVALID_INVITE_CODE, "该邀请码已被使用", status_code=400)
    if invite.expires_at is not None and invite.expires_at <= now:
        raise AppError(ErrorCode.INVALID_INVITE_CODE, "该邀请码已过期", status_code=400)

    existing = (
        await session.execute(select(User).where(User.username == normalized_user))
    ).scalar_one_or_none()
    if existing is not None:
        raise AppError(
            ErrorCode.CONFLICT,
            "这个登录名已经被注册了，请换一个",
            status_code=409,
            detail={"field": "username"},
        )

    user = User(
        username=normalized_user,
        display_name=(display_name or "").strip()[:100] or None,
        password_hash=hash_password(password),
        role="member",
        is_active=True,
        last_login_at=now,
    )
    session.add(user)
    await session.flush()

    invite.used_by = user.id
    invite.used_at = now
    session.add(invite)
    plan_tier = invite.plan_tier
    await session.commit()

    if user.id is not None:
        await quota_service.provision_quota_for_new_user(user.id, plan_tier)
        logger.info("invite registered user_id=%s tier=%s", user.id, plan_tier)

    return user, plan_tier
