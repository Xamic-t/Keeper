"""Day 11 定向测试：Owner 商业运营与 AI 成本驾驶舱（权限、零隐私、调配额、CSV 防公式注入）。"""

import pytest

from app.models.input import RawInput
from app.models.log import ExtractionLog
from app.models.user import User
from app.services import person as person_service
from app.services import quota as quota_service
from tests.conftest import (
    create_user,
    csrf_headers,
    delete_users,
    login,
    new_client,
    raw_session,
    rls_session,
)


@pytest.mark.asyncio
async def test_commercial_cockpit_permissions_metrics_quota_and_csv_sanitization() -> None:
    """member 403 / owner 200 + 零隐私泄漏 + 调配额审计 + CSV 防公式注入转义。"""
    owner = create_user("comm-owner", role="owner")
    member = create_user("comm-member", role="member")
    secret_client = "绝密客户林先生"
    secret_note = "绝密备注高净值隐私内容"

    try:
        # 故意把 member 的 display_name 设为恶意公式载荷，验证 CSV 导出会被中和
        async with raw_session() as raw:
            u = await raw.get(User, member.id)
            assert u is not None
            u.display_name = "=CMD|' /C calc'!A0"
            raw.add(u)
            await raw.commit()

        # 给 member 造隐私档案、AI 用量与抽取反馈日志
        async with rls_session(member.id) as sm:
            await person_service.create_person(
                sm, member.id, nickname=secret_client, roles=["customer"], note=secret_note
            )
            await quota_service.check_and_consume(
                sm, user_id=member.id, kind="extract", amount=10, commit=True
            )
            await quota_service.check_and_consume(
                sm, user_id=member.id, kind="chat", amount=5, commit=True
            )
            raw_in = RawInput(user_id=member.id, kind="text", raw_text=secret_note)
            sm.add(raw_in)
            await sm.flush()
            sm.add(
                ExtractionLog(
                    user_id=member.id,
                    raw_input_id=raw_in.id,
                    model_name="primary-vision",
                    prompt_version="v5",
                    user_action="confirmed",
                    user_edits={"counts": {"confirmed": 3, "edited": 1, "rejected": 1}},
                    latency_ms=150,
                )
            )
            await sm.commit()

        # 1. member 访问所有商业化管理端点一律 403
        async with new_client() as m_http:
            m_csrf = await login(m_http, member)
            assert (await m_http.get("/api/admin/commercial-metrics")).status_code == 403
            assert (await m_http.get("/api/admin/commercial-metrics/export")).status_code == 403
            assert (
                await m_http.patch(
                    f"/api/admin/users/{member.id}/quota",
                    json={"plan_tier": "pro"},
                    headers=csrf_headers(m_csrf),
                )
            ).status_code == 403

        # 2. owner 读取商业运营与 AI 成本驾驶舱（200 + 零隐私）
        async with new_client() as o_http:
            o_csrf = await login(o_http, owner)
            resp = await o_http.get("/api/admin/commercial-metrics")
            assert resp.status_code == 200, resp.text
            body_text = resp.text
            assert secret_client not in body_text
            assert secret_note not in body_text

            data = resp.json()["data"]
            u_map = {row["id"]: row for row in data["users"]}
            m_row = u_map[member.id]
            assert m_row["extract_30d"] == 10
            assert m_row["chat_30d"] == 5
            assert m_row["acceptance_rate_pct"] == pytest.approx(80.0, abs=0.1)
            assert m_row["estimated_cost_cny"] > 0

            # 3. owner 调整 member 配额并校验审计
            q_patch = await o_http.patch(
                f"/api/admin/users/{member.id}/quota",
                json={"plan_tier": "pro", "daily_extract_limit": 250},
                headers=csrf_headers(o_csrf),
            )
            assert q_patch.status_code == 200, q_patch.text
            q_out = q_patch.json()["data"]
            assert q_out["plan_tier"] == "pro"
            assert q_out["daily_extract_limit"] == 250
            assert q_out["monthly_extract_limit"] == 5000

            audits = await o_http.get("/api/admin/audit-logs")
            assert audits.status_code == 200
            actions = [a["action"] for a in audits.json()["data"]]
            assert "update_quota" in actions

            # 4. CSV 导出防公式注入转义
            csv_resp = await o_http.get("/api/admin/commercial-metrics/export")
            assert csv_resp.status_code == 200
            assert "text/csv" in csv_resp.headers["content-type"]
            csv_body = csv_resp.text
            assert secret_client not in csv_body
            assert secret_note not in csv_body
            assert "'=CMD|' /C calc'!A0" in csv_body
            assert ",=CMD|" not in csv_body
    finally:
        delete_users(owner.id, member.id)
