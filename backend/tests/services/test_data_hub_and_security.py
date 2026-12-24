"""数据中台、脱敏管线、24h 只读排障与安全硬红线单元测试（v1.1.0）。

覆盖：
  1. redactor 确定性脱敏（通讯录实名/别名、手机、微信、邮箱、地址、长数字、金额、哈希）
  2. harness TurnTracker 落库 4 新列（cache_read_tokens / llm_steps / first_step_ms / stop_reason）
  3. 零 BYPASSRLS 与 SET TRANSACTION READ ONLY 引擎级物理阻断写入
  4. support_inspect 强写 admin_audit_logs & CONSENT 双模式开关
  5. 双账号 RLS 隔离（telemetry_daily_rollups / support_access_grants）
  6. 30d TTL 过期 Bad Case 清理与 Prompt Git 真源只读盘点
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import InternalError

from app.config import settings
from app.core.clock import local_today
from app.core.errors import AppError
from app.db import SessionLocal, scoped_session
from app.models.agent_run import AgentRun
from app.models.data_hub import TelemetryDailyRollup
from app.models.eval_platform import EvalBadCaseReport
from app.models.log import ExtractionLog
from app.services import agent_runs, data_hub, redactor, support_access
from tests.conftest import create_user, delete_users


def test_redactor_strips_all_pii_deterministically() -> None:
    name_map: dict[str, str] = {}
    sample_in = (
        "帮我给张伟发消息，他小号微信: zhangwei_888，电话 138-1234-5678，"
        "邮箱 zhangwei@example.com，收货地址：上海市浦东新区世纪大道100号，"
        "身份证 310115199001011234，预算 ¥1200，李总也一起。"
    )
    sample_out = "已记录张伟喜欢乌龙茶，建议联系他确认。"

    res_in = redactor.redact_text(sample_in, known_names=["张伟", "老张"], name_map=name_map)
    res_out = redactor.redact_text(sample_out, known_names=["张伟", "老张"], name_map=name_map)

    assert "张伟" not in res_in.text
    assert "张伟" not in res_out.text
    assert "[PERSON_1]" in res_in.text
    assert "[PERSON_1]" in res_out.text  # 跨文本同一实体保持稳定映射
    assert "138-1234-5678" not in res_in.text and "[PHONE]" in res_in.text
    assert "zhangwei_888" not in res_in.text and "[WECHAT]" in res_in.text
    assert "zhangwei@example.com" not in res_in.text and "[EMAIL]" in res_in.text
    assert "世纪大道100号" not in res_in.text and "[ADDRESS]" in res_in.text
    assert "310115199001011234" not in res_in.text and "[ID_NUM]" in res_in.text
    assert "¥1200" not in res_in.text and "[AMOUNT]" in res_in.text
    assert "李总" not in res_in.text


def test_reporter_hash_is_irreversible_and_deterministic() -> None:
    h1 = redactor.compute_reporter_hash(42)
    h2 = redactor.compute_reporter_hash(42)
    h3 = redactor.compute_reporter_hash(43)
    assert h1 == h2
    assert h1 != h3
    assert len(h1) == 64
    assert "42" not in h1


@pytest.mark.asyncio
async def test_turn_tracker_persists_v110_telemetry_columns() -> None:
    user = create_user("tele")
    try:
        tracker = agent_runs.TurnTracker(
            user_id=user.id, user_text="查一下客户", prompt_version="v3"
        )
        tracker.observe(
            {
                "type": "telemetry",
                "prompt_tokens": 1200,
                "completion_tokens": 180,
                "total_tokens": 1380,
                "cache_read_tokens": 900,
                "llm_steps": 3,
                "first_step_ms": 420,
                "stop_reason": "completed",
            }
        )
        tracker.observe({"type": "final", "text": "好的"})
        await tracker.persist()

        async with scoped_session(user.id) as session:
            row = (
                await session.execute(select(AgentRun).where(AgentRun.run_id == tracker.run_id))
            ).scalar_one()
        assert row.cache_read_tokens == 900
        assert row.llm_steps == 3
        assert row.first_step_ms == 420
        assert row.stop_reason == "completed"
    finally:
        delete_users(user.id)


@pytest.mark.asyncio
async def test_readonly_transaction_blocks_writes_and_no_bypassrls() -> None:
    user = create_user("ro")
    try:
        async with scoped_session(user.id) as session:
            role_row = (
                await session.execute(
                    text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
                )
            ).one()
            assert role_row[0] is False
            assert role_row[1] is False

            await session.execute(text("SET TRANSACTION READ ONLY"))
            session.add(
                AgentRun(
                    user_id=user.id,
                    run_id=f"should-fail-{user.id}",
                    channel="harness",
                    user_text="hi",
                    status="ok",
                )
            )
            with pytest.raises(InternalError):
                await session.flush()
            await session.rollback()
    finally:
        delete_users(user.id)


@pytest.mark.asyncio
async def test_rls_isolation_on_rollups_and_support_grants() -> None:
    user_a = create_user("rlsa")
    user_b = create_user("rlsb")
    try:
        today = local_today()
        async with scoped_session(user_a.id) as sa:
            sa.add(
                TelemetryDailyRollup(
                    user_id=user_a.id,
                    rollup_date=today,
                    channel="harness",
                    prompt_version="v3",
                    model="deepseek-flash",
                    run_count=5,
                    ok_count=5,
                )
            )
            await sa.commit()
            await support_access.enable_support_access(sa, user_id=user_a.id, hours=24, note="排查")

        # user_b 绝看不到 user_a 的预聚合行与授权记录
        async with scoped_session(user_b.id) as sb:
            rollups = (await sb.execute(select(TelemetryDailyRollup))).scalars().all()
            status_b = await support_access.get_support_access_status(sb, user_b.id)
            assert rollups == []
            assert status_b["active_grant"] is None
            assert status_b["recent_grants"] == []
    finally:
        delete_users(user_a.id, user_b.id)


@pytest.mark.asyncio
async def test_support_inspect_consent_modes_and_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    owner = create_user("own", role="owner")
    member = create_user("mem")
    try:
        async with scoped_session(member.id) as sm:
            sm.add(
                AgentRun(
                    user_id=member.id,
                    run_id=f"insp-{member.id}",
                    channel="harness",
                    model="deepseek-flash",
                    prompt_version="v3",
                    user_text="敏感客户原话",
                    assistant_text="敏感回答",
                    tool_calls=[{"tool": "keeper_person", "ok": True, "args": {"name": "张伟"}}],
                    tool_count=1,
                    latency_ms=320,
                    cache_read_tokens=500,
                    llm_steps=2,
                    first_step_ms=150,
                    stop_reason="completed",
                    status="ok",
                )
            )
            await sm.commit()

        # ① 商业化严格模式：未授权必须 403
        monkeypatch.setattr(settings, "support_require_user_consent", True)
        with pytest.raises(AppError) as exc_info:
            await support_access.inspect_user_readonly(
                actor_id=owner.id, target_user_id=member.id, reason="测试拦截"
            )
        assert exc_info.value.status_code == 403

        # ② 用户开启 24h 授权后放行，且脱敏工具参数并强写审计日志
        async with scoped_session(member.id) as sm:
            await support_access.enable_support_access(sm, user_id=member.id, hours=24)
        res = await support_access.inspect_user_readonly(
            actor_id=owner.id, target_user_id=member.id, reason="协助排查"
        )
        assert res["readonly_tx"] is True
        assert res["grant_id"] is not None
        assert res["agent_runs"][0]["tool_calls"][0] == {"tool": "keeper_person", "ok": True}
        assert "张伟" not in str(res["agent_runs"])

        async with scoped_session(owner.id) as so:
            audits, total = await support_access.list_support_audit_logs(so)
            # P1-2：无论被拒（403）还是成功均强写审计日志，因此共 2 条
            assert total == 2
            assert audits[0].action == "support_inspect"
            assert audits[0].target_id == member.id
            assert audits[0].detail.get("outcome") == "ok"
            assert audits[1].detail.get("outcome") == "denied"

        # ③ 撤销后立刻失效返 403
        async with scoped_session(member.id) as sm:
            revoked = await support_access.revoke_support_access(sm, user_id=member.id)
            assert revoked == 1
        with pytest.raises(AppError) as exc_revoked:
            await support_access.inspect_user_readonly(
                actor_id=owner.id, target_user_id=member.id, reason="撤销后测试"
            )
        assert exc_revoked.value.status_code == 403

        # ④ 内测模式（support_require_user_consent=False）：无需授权可只读排障并记审计
        monkeypatch.setattr(settings, "support_require_user_consent", False)
        res2 = await support_access.inspect_user_readonly(
            actor_id=owner.id, target_user_id=member.id, reason="内测排查"
        )
        assert res2["readonly_tx"] is True
        async with scoped_session(owner.id) as so:
            _, total2 = await support_access.list_support_audit_logs(so)
            # 2 次 403 denied + 2 次成功 ok = 4 条完整审计记录
            assert total2 == 4
    finally:
        delete_users(owner.id, member.id)


@pytest.mark.asyncio
async def test_data_hub_rollup_overview_purge_and_prompts() -> None:
    user = create_user("hub")
    expired_id: int | None = None
    try:
        today: date = local_today()
        async with scoped_session(user.id) as session:
            session.add(
                AgentRun(
                    user_id=user.id,
                    run_id=f"hub-run-{user.id}",
                    channel="harness",
                    model="deepseek-flash",
                    prompt_version="v3",
                    user_text="hi",
                    tool_calls=[
                        {"tool": "keeper_person", "ok": True, "business_ok": True},
                        {"tool": "keeper_recommendations", "ok": True, "business_ok": True},
                    ],
                    tool_count=2,
                    latency_ms=450,
                    prompt_tokens=1000,
                    completion_tokens=200,
                    total_tokens=1200,
                    cache_read_tokens=600,
                    llm_steps=2,
                    first_step_ms=180,
                    stop_reason="completed",
                    status="ok",
                )
            )
            session.add(
                ExtractionLog(
                    user_id=user.id,
                    model_name="deepseek-flash",
                    prompt_version="v8",
                    confidence_avg=0.92,
                    user_action="edited",
                    user_edits={
                        "counts": {"accepted": 2, "edited": 1, "rejected": 0, "revoked": 0},
                        "category_diffs": {"situation->permanent": 1},
                    },
                    latency_ms=800,
                )
            )
            await session.commit()

        summary = await data_hub.rollup_daily_telemetry(today)
        assert summary["rows_written"] >= 2

        overview = await data_hub.get_data_hub_overview(days=7)
        assert overview["rollup_rows"] >= 2
        assert overview["ai_cost"]["cache_read_tokens"] >= 600
        assert overview["confusion_matrix"]["category_diffs"]

        # 30d TTL 过期 Bad Case 自动清理
        async with SessionLocal() as raw:
            old_row = EvalBadCaseReport(
                reporter_hash=redactor.compute_reporter_hash(user.id),
                source_channel="assistant",
                feedback_type="other",
                redacted_input="expired test",
                expires_at=datetime.now(UTC) - timedelta(days=1),
            )
            raw.add(old_row)
            await raw.commit()
            await raw.refresh(old_row)
            expired_id = old_row.id

        purge_res = await data_hub.purge_expired_telemetry_and_bad_cases()
        assert purge_res["bad_cases_deleted"] >= 1

        # Prompt Git 真源只读盘点
        prompts = data_hub.list_prompt_versions()
        assert prompts
        assert all(p["readonly"] is True and len(p["sha256_hash"]) == 64 for p in prompts)
    finally:
        if expired_id is not None:
            async with SessionLocal() as raw:
                await raw.execute(
                    delete(EvalBadCaseReport).where(EvalBadCaseReport.id == expired_id)
                )
                await raw.commit()
        delete_users(user.id)
