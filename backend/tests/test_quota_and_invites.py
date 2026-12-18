"""Day 8 定向测试：租户级 AI 配额闸门（80% 软预警 + 100% 硬拦截 + RLS）与一次性邀请码注册。"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from app.core.errors import AppError, ErrorCode
from app.models.invite import InviteCode
from app.models.quota import AiUsageDaily, TenantQuota
from app.services import quota as quota_service
from tests.conftest import (
    Account,
    create_user,
    csrf_headers,
    delete_users,
    login,
    new_client,
    raw_session,
    rls_session,
)


@pytest.mark.asyncio
async def test_quota_rls_isolation_between_two_users(two_users: tuple[Account, Account]) -> None:
    """租户配额与按日用量表受 FORCE RLS 隔离，A 看不到也改不到 B 的数据。"""
    user_a, user_b = two_users

    async with rls_session(user_a.id) as sa:
        await quota_service.check_and_consume(
            sa, user_id=user_a.id, kind="extract", amount=3, commit=True
        )

    async with rls_session(user_b.id) as sb:
        await quota_service.check_and_consume(
            sb, user_id=user_b.id, kind="extract", amount=1, commit=True
        )
        rows_b = list((await sb.execute(select(AiUsageDaily))).scalars().all())
        quotas_b = list((await sb.execute(select(TenantQuota))).scalars().all())
        assert len(rows_b) == 1
        assert rows_b[0].user_id == user_b.id
        assert rows_b[0].extract_count == 1
        assert len(quotas_b) == 1
        assert quotas_b[0].user_id == user_b.id

    async with rls_session(user_a.id) as sa:
        rows_a = list((await sa.execute(select(AiUsageDaily))).scalars().all())
        assert len(rows_a) == 1
        assert rows_a[0].user_id == user_a.id
        assert rows_a[0].extract_count == 3


@pytest.mark.asyncio
async def test_quota_80pct_soft_warning_and_100pct_hard_block(single_user: Account) -> None:
    """80% 触发软预警（放行），100% 触发硬拦截（429 QUOTA_EXCEEDED + 人话提示）。"""
    async with rls_session(single_user.id) as session:
        tq = await quota_service.ensure_quota(session, user_id=single_user.id, plan_tier="trial")
        tq.daily_extract_limit = 5
        tq.daily_chat_limit = 4
        tq.monthly_asr_minutes_limit = 2
        session.add(tq)
        await session.commit()

        # 1..3 次：未到 80%（60%）
        r1 = await quota_service.check_and_consume(
            session, user_id=single_user.id, kind="extract", amount=3, commit=True
        )
        assert r1.warning is None

        # 第 4 次：4/5 = 80% 触发软预警但仍放行
        r2 = await quota_service.check_and_consume(
            session, user_id=single_user.id, kind="extract", amount=1, commit=True
        )
        assert r2.warning is not None
        assert "80%" in r2.warning

        # 第 5 次：5/5 = 100% 放行并带预警
        r3 = await quota_service.check_and_consume(
            session, user_id=single_user.id, kind="extract", amount=1, commit=True
        )
        assert r3.warning is not None

        # 第 6 次：超限硬拦截 429
        with pytest.raises(AppError) as exc_info:
            await quota_service.check_and_consume(
                session, user_id=single_user.id, kind="extract", amount=1, commit=True
            )
        assert exc_info.value.code == ErrorCode.QUOTA_EXCEEDED
        assert exc_info.value.status_code == 429
        assert "今日AI 抽取额度已用满" in exc_info.value.message or "今日" in exc_info.value.message

        # ASR 分钟上限硬拦截
        await quota_service.check_and_consume(
            session, user_id=single_user.id, kind="asr", amount=1, audio_seconds=110, commit=True
        )
        with pytest.raises(AppError) as asr_exc:
            await quota_service.check_and_consume(
                session, user_id=single_user.id, kind="asr", amount=1, audio_seconds=60, commit=True
            )
        assert asr_exc.value.code == ErrorCode.QUOTA_EXCEEDED
        assert asr_exc.value.status_code == 429


@pytest.mark.asyncio
async def test_quota_api_blocks_ingest_and_stream_and_reports_status(
    single_user: Account,
) -> None:
    """API 入口（/ingest/text、/conversation/turn/stream）与 /settings/quota 全链路校验。"""
    async with rls_session(single_user.id) as session:
        tq = await quota_service.ensure_quota(session, user_id=single_user.id, plan_tier="trial")
        tq.daily_extract_limit = 1
        tq.daily_chat_limit = 1
        session.add(tq)
        await session.commit()

    async with new_client() as http:
        csrf = await login(http, single_user)
        # 第一次文本投喂通过（202）
        ok_resp = await http.post(
            "/api/ingest/text",
            json={"text": "王姐喜欢喝铁观音"},
            headers=csrf_headers(csrf),
        )
        assert ok_resp.status_code == 202, ok_resp.text

        # 第二次文本投喂硬拦截 429 QUOTA_EXCEEDED
        blocked = await http.post(
            "/api/ingest/text",
            json={"text": "王姐下周过生日"},
            headers=csrf_headers(csrf),
        )
        assert blocked.status_code == 429, blocked.text
        assert blocked.json()["error"]["code"] == "QUOTA_EXCEEDED"

        # 查 /api/settings/quota
        q_resp = await http.get("/api/settings/quota")
        assert q_resp.status_code == 200
        q_data = q_resp.json()["data"]
        assert q_data["plan_tier"] == "trial"
        assert q_data["extract"]["daily"]["used"] == 1
        assert q_data["extract"]["daily"]["exceeded"] is True
        assert any("已用尽" in w for w in q_data["warnings"])

        # 先消费完 chat 额度，再调 /api/conversation/turn/stream → 直接 429
        async with rls_session(single_user.id) as session:
            await quota_service.check_and_consume(
                session, user_id=single_user.id, kind="chat", amount=1, commit=True
            )
        stream_blocked = await http.post(
            "/api/conversation/turn/stream",
            json={"text": "帮我看看今天做什么"},
            headers=csrf_headers(csrf),
        )
        assert stream_blocked.status_code == 429
        assert stream_blocked.json()["error"]["code"] == "QUOTA_EXCEEDED"


@pytest.mark.asyncio
async def test_invite_code_lifecycle_and_one_time_registration() -> None:
    """Owner 签发/作废邀请码 + member 403 + 新用户凭码自助注册并激活套餐 + 不可复用。"""
    owner = create_user("inv-owner", role="owner")
    member = create_user("inv-member", role="member")
    created_user_ids: list[int] = []
    created_invite_ids: list[int] = []

    try:
        # member 访问 /api/admin/invites 必须 403
        async with new_client() as m_http:
            m_csrf = await login(m_http, member)
            r_list = await m_http.get("/api/admin/invites")
            assert r_list.status_code == 403
            r_create = await m_http.post(
                "/api/admin/invites",
                json={"count": 1, "plan_tier": "pro"},
                headers=csrf_headers(m_csrf),
            )
            assert r_create.status_code == 403

        # owner 生成 3 个 pro 邀请码
        async with new_client() as o_http:
            o_csrf = await login(o_http, owner)
            resp = await o_http.post(
                "/api/admin/invites",
                json={"count": 3, "plan_tier": "pro", "expires_in_days": 7, "note": "首批付费"},
                headers=csrf_headers(o_csrf),
            )
            assert resp.status_code == 201, resp.text
            invites = resp.json()["data"]
            assert len(invites) == 3
            created_invite_ids.extend(item["id"] for item in invites)
            code_use, code_revoke, code_expire = (
                invites[0]["code"],
                invites[1]["code"],
                invites[2]["code"],
            )

            # 作废第 2 个码
            rev = await o_http.post(
                f"/api/admin/invites/{invites[1]['id']}/revoke",
                headers=csrf_headers(o_csrf),
            )
            assert rev.status_code == 200
            assert rev.json()["data"]["status"] == "revoked"

            # 手动把第 3 个码置为过期
            async with raw_session() as raw:
                inv3 = await raw.get(InviteCode, invites[2]["id"])
                assert inv3 is not None
                inv3.expires_at = datetime.now(UTC) - timedelta(minutes=5)
                raw.add(inv3)
                await raw.commit()

        # 用已作废 / 已过期邀请码注册 → 400 INVALID_INVITE_CODE
        async with new_client() as reg_http:
            bad_rev = await reg_http.post(
                "/api/auth/register",
                json={
                    "invite_code": code_revoke,
                    "username": f"u-{uuid.uuid4().hex[:8]}",
                    "password": "Password-123",
                },
            )
            assert bad_rev.status_code == 400
            assert bad_rev.json()["error"]["code"] == "INVALID_INVITE_CODE"

            bad_exp = await reg_http.post(
                "/api/auth/register",
                json={
                    "invite_code": code_expire,
                    "username": f"u-{uuid.uuid4().hex[:8]}",
                    "password": "Password-123",
                },
            )
            assert bad_exp.status_code == 400
            assert bad_exp.json()["error"]["code"] == "INVALID_INVITE_CODE"

            # 用户名冲突（409）不得消费邀请码
            dup = await reg_http.post(
                "/api/auth/register",
                json={
                    "invite_code": code_use,
                    "username": member.username,
                    "password": "Password-123",
                },
            )
            assert dup.status_code == 409

            # 换新用户名凭同一个邀请码成功注册（大小写不敏感）
            new_uname = f"paid-{uuid.uuid4().hex[:8]}"
            ok_reg = await reg_http.post(
                "/api/auth/register",
                json={
                    "invite_code": code_use.lower(),
                    "username": new_uname,
                    "password": "Password-123",
                    "display_name": "付费新用户",
                },
            )
            assert ok_reg.status_code == 201, ok_reg.text
            new_uid = ok_reg.json()["data"]["user"]["id"]
            created_user_ids.append(new_uid)
            assert ok_reg.json()["data"]["user"]["role"] == "member"

            # 注册后自动激活 pro 套餐且自动登录生效
            q_me = await reg_http.get("/api/settings/quota")
            assert q_me.status_code == 200
            assert q_me.json()["data"]["plan_tier"] == "pro"
            assert q_me.json()["data"]["extract"]["daily"]["limit"] == 300

        # 再次使用同一邀请码必须被拒（一次性消费）
        async with new_client() as reg2:
            reused = await reg2.post(
                "/api/auth/register",
                json={
                    "invite_code": code_use,
                    "username": f"second-{uuid.uuid4().hex[:8]}",
                    "password": "Password-123",
                },
            )
            assert reused.status_code == 400
            assert reused.json()["error"]["code"] == "INVALID_INVITE_CODE"

        # 已使用的邀请码不允许作废
        async with new_client() as o_http:
            o_csrf = await login(o_http, owner)
            cannot_revoke = await o_http.post(
                f"/api/admin/invites/{invites[0]['id']}/revoke",
                headers=csrf_headers(o_csrf),
            )
            assert cannot_revoke.status_code == 400
            assert cannot_revoke.json()["error"]["code"] == "INVALID_STATE"
    finally:
        if created_invite_ids:
            async with raw_session() as raw:
                await raw.execute(
                    text("DELETE FROM invite_codes WHERE id = ANY(:ids)"),
                    {"ids": created_invite_ids},
                )
                await raw.commit()
        delete_users(owner.id, member.id, *created_user_ids)
