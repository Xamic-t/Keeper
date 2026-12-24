"""Keeper v1.1.0 Phase 4 Bugfix & QA Hardening 回归测试。

覆盖全部服务端 P0/P1/P2 修复项：
  - P0-1: signoff_run 服务端 Veto 门禁拦截（API 直调无法绕过）
  - P0-2: data_hub / support_access 兼容 confirm.py user_edits 键名与 list[{from,to}] 纠偏矩阵
  - P0-3: eval_engine.runner.build_http_import_payload() 对齐 EvalRunImportIn 与 external_run_id
  - P1-1: redactor 18 位含 X/x 身份证号与纯数字微信号脱敏
  - P1-2: support_access 拒绝/异常路径强写审计 & error/error_msg 脱敏
  - P1-3: daily.run_once() 同时回刷昨日与今日 telemetry rollup
  - P1-4: perception.evaluate_person() 计算并透传 recent_avg_turns / recent_days_since_turns
  - P1-5: list_bad_cases / pull_bad_cases 过滤 expires_at <= now()
  - P1-8: eval_engine.runner._resolve_database_url 回退 app.config.settings
  - P2-2: diff_runs 跨套件报错 & 返回 only_in_baseline/only_in_candidate
  - P2-3: import_eval_run 同载荷重复 (case_code, trial_index) 去重不 500
  - P2-4: perception 否定前缀收窄 & recency_hours 基准
  - P2-5: list_today_perception 先统计/打包再截断 limit
  - P2-6: data_hub _weighted_percentile 缓解样本量不均的 P95 偏差
  - P2-7: neutralize_formula_cell / sanitize_csv_cell 处理前导空白与换行
  - P2-9: GET /api/admin/support/grants meta.consent_required
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import delete, select

from app.api.admin_hub import EvalRunImportIn
from app.config import settings
from app.core.clock import local_today
from app.core.errors import AppError
from app.core.sanitize import neutralize_formula_cell
from app.db import SessionLocal, scoped_session
from app.jobs import daily as daily_job
from app.models.agent_run import AgentRun
from app.models.audit import AdminAuditLog
from app.models.data_hub import TelemetryDailyRollup
from app.models.eval_platform import EvalBadCaseReport, EvalDataset, EvalRun
from app.models.fact import Fact
from app.models.input import ChatSegment, RawInput
from app.models.log import ExtractionLog
from app.models.person import Person
from app.models.relationship import Relationship
from app.services import data_hub, eval_hub, perception, redactor, support_access
from eval_engine.exporter import sanitize_csv_cell
from eval_engine.runner import _resolve_database_url, build_http_import_payload
from eval_engine.schemas import CaseResult, ConfigSnapshot, EvalRunReport, TrialResult
from tests.conftest import create_user, csrf_headers, delete_users, login, new_client


@pytest.mark.asyncio
async def test_p0_1_signoff_server_side_veto_blocks_bypass() -> None:
    owner = create_user("veto", role="owner")
    tag = uuid.uuid4().hex[:8]
    ds_name = f"veto-ds-{tag}"
    created_ids: list[int] = []
    try:
        async with new_client() as c:
            csrf = await login(c, owner)
            headers = csrf_headers(csrf)

            # 1) gate_passed=False
            r1 = await c.post(
                "/api/admin/eval/runs/import",
                json={
                    "suite": "perception",
                    "label": f"veto-gate-{tag}",
                    "external_run_id": f"veto-gate-{tag}",
                    "dataset": {"name": ds_name, "version": "v1.0"},
                    "summary_metrics": {"gate_passed": False, "pass_at_1": 0.9},
                    "results": [{"case_code": "C1", "passed": True}],
                },
                headers=headers,
            )
            assert r1.status_code == 201
            id1 = r1.json()["data"]["run"]["id"]
            created_ids.append(id1)
            so1 = await c.post(
                f"/api/admin/eval/runs/{id1}/signoff",
                json={"decision": "approved"},
                headers=headers,
            )
            assert so1.status_code == 400
            assert so1.json()["error"]["code"] == "INVALID_STATE"

            # rejected 仍允许（用来打回）
            rej = await c.post(
                f"/api/admin/eval/runs/{id1}/signoff",
                json={"decision": "rejected", "note": "门禁未过"},
                headers=headers,
            )
            assert rej.status_code == 200
            assert rej.json()["data"]["signoff_status"] == "rejected"

            # 2) taboo_violation_rate > 0
            r2 = await c.post(
                "/api/admin/eval/runs/import",
                json={
                    "suite": "perception",
                    "label": f"veto-taboo-{tag}",
                    "external_run_id": f"veto-taboo-{tag}",
                    "dataset": {"name": ds_name, "version": "v1.0"},
                    "summary_metrics": {"taboo_violation_rate": 0.05},
                    "results": [{"case_code": "C1", "passed": False}],
                },
                headers=headers,
            )
            assert r2.status_code == 201
            id2 = r2.json()["data"]["run"]["id"]
            created_ids.append(id2)
            so2 = await c.post(
                f"/api/admin/eval/runs/{id2}/signoff",
                json={"decision": "approved"},
                headers=headers,
            )
            assert so2.status_code == 400
            assert so2.json()["error"]["code"] == "INVALID_STATE"

            # 3) status != done
            r3 = await c.post(
                "/api/admin/eval/runs/import",
                json={
                    "suite": "perception",
                    "label": f"veto-running-{tag}",
                    "external_run_id": f"veto-running-{tag}",
                    "dataset": {"name": ds_name, "version": "v1.0"},
                    "status": "running",
                    "summary_metrics": {"gate_passed": True},
                    "results": [],
                },
                headers=headers,
            )
            assert r3.status_code == 201
            id3 = r3.json()["data"]["run"]["id"]
            created_ids.append(id3)
            so3 = await c.post(
                f"/api/admin/eval/runs/{id3}/signoff",
                json={"decision": "approved"},
                headers=headers,
            )
            assert so3.status_code == 400
            assert so3.json()["error"]["code"] == "INVALID_STATE"
    finally:
        async with SessionLocal() as raw:
            if created_ids:
                await raw.execute(delete(EvalRun).where(EvalRun.id.in_(created_ids)))
            await raw.execute(delete(EvalDataset).where(EvalDataset.name == ds_name))
            await raw.commit()
        delete_users(owner.id)


@pytest.mark.asyncio
async def test_p0_2_data_hub_normalizes_user_edits_and_list_diffs() -> None:
    user = create_user("edits")
    today = local_today()
    try:
        async with scoped_session(user.id) as s:
            s.add(
                ExtractionLog(
                    user_id=user.id,
                    model_name="deepseek-flash",
                    prompt_version="v2",
                    confidence_avg=0.88,
                    latency_ms=420,
                    user_action="edit",
                    user_edits={
                        "counts": {"confirmed": 3, "edit": 2, "rejected": 1, "revoke": 1},
                        "category_diffs": [
                            {"from": "mood", "to": "situation"},
                            {"from": "mood", "to": "situation"},
                        ],
                        "layer_diffs": [{"from": "behavior", "to": "attitude"}],
                    },
                )
            )
            await s.commit()

        await data_hub.rollup_daily_telemetry(today)
        async with scoped_session(user.id) as s:
            row = (
                await s.execute(
                    select(TelemetryDailyRollup).where(
                        TelemetryDailyRollup.rollup_date == today,
                        TelemetryDailyRollup.channel == "extract",
                    )
                )
            ).scalar_one()
        assert row.accepted_count == 3
        assert row.edited_count == 2
        assert row.rejected_count == 1
        assert row.revoked_count == 1
        assert row.extra_metrics["category_diffs"] == {"mood -> situation": 2}
        assert row.extra_metrics["layer_diffs"] == {"behavior -> attitude": 1}

        # 确认 support_access 也返回归一化后的 4 个计数
        owner = create_user("editsown", role="owner")
        try:
            diag = await support_access.inspect_user_readonly(
                actor_id=owner.id, target_user_id=user.id, reason="verify-counts"
            )
            counts = diag["extraction_logs"][0]["user_edits_counts"]
            assert counts == {"accepted": 3, "edited": 2, "rejected": 1, "revoked": 1}
        finally:
            delete_users(owner.id)
    finally:
        delete_users(user.id)


def test_p0_3_http_import_payload_matches_eval_run_import_schema() -> None:
    cfg = ConfigSnapshot(
        suite="sensing",
        prompt_version="v1",
        embedding_mode="keyword",
        rerank_enabled=False,
        persona_tags_enabled=False,
        policy_version="v2",
        llm_model="deepseek-flash",
        k=1,
        with_judge=False,
        live_llm=False,
        git_commit="abc1234",
    )
    report = EvalRunReport(
        suite="sensing",
        label="sensing-v2",
        dataset_name="sensing-golden",
        dataset_version="v1.0",
        config=cfg,
        status="done",
        gate_passed=True,
        summary_metrics={"pass_at_1": 1.0, "gate_passed": True},
        case_results=[
            CaseResult(
                case_code="CE-01",
                title="硬静默",
                tags=["r1"],
                pass_at_k=1.0,
                pass_pow_k=1.0,
                passed=True,
                trials=[
                    TrialResult(
                        case_code="CE-01",
                        trial_index=1,
                        passed=True,
                        code_scores={"rule": 1.0},
                        latency_ms=12,
                    )
                ],
            )
        ],
        started_at="2026-12-24T00:00:00+00:00",
        finished_at="2026-12-24T00:00:01+00:00",
    )
    flat = build_http_import_payload(report)
    parsed = EvalRunImportIn.model_validate(flat)
    assert parsed.suite == "recommend"
    assert parsed.external_run_id == report.run_key
    assert parsed.label == "sensing-v2"
    assert len(parsed.results) == 1
    assert parsed.results[0]["case_code"] == "CE-01"
    assert parsed.results[0]["trial_index"] == 1


def test_p1_1_redactor_id_card_x_and_numeric_wechat() -> None:
    sample = "身份证 11010119900101123X 和 11010119900101123x，微信号：1234567890"
    res = redactor.redact_text(sample)
    assert "11010119900101123X" not in res.text
    assert "11010119900101123x" not in res.text
    assert "1234567890" not in res.text
    assert res.text.count("[ID_NUM]") == 2
    assert "[WECHAT]" in res.text


@pytest.mark.asyncio
async def test_p1_2_support_access_audits_denied_and_redacts_errors() -> None:
    owner = create_user("saown", role="owner")
    member = create_user("samem")
    orig_consent = settings.support_require_user_consent
    try:
        async with scoped_session(member.id) as s:
            s.add(
                AgentRun(
                    user_id=member.id,
                    run_id=f"run-{uuid.uuid4().hex[:8]}",
                    channel="native",
                    user_text="测试提问",
                    status="failed",
                    error="上游失败：客户手机 13812345678 身份证 11010119900101123X",
                )
            )
            s.add(
                RawInput(
                    user_id=member.id,
                    kind="text",
                    status="failed",
                    error_msg="解析异常：微信: 987654321 报错",
                )
            )
            await s.commit()

        # ① 允许模式：返回错误字段必脱敏
        settings.support_require_user_consent = False
        diag = await support_access.inspect_user_readonly(
            actor_id=owner.id, target_user_id=member.id, reason="check-redaction"
        )
        assert "13812345678" not in (diag["agent_runs"][0]["error"] or "")
        assert "11010119900101123X" not in (diag["agent_runs"][0]["error"] or "")
        assert "987654321" not in (diag["raw_inputs"][0]["error_msg"] or "")

        # ② 强制授权模式且无授权：抛出 403 同时仍强写审计日志
        settings.support_require_user_consent = True
        with pytest.raises(AppError):
            await support_access.inspect_user_readonly(
                actor_id=owner.id, target_user_id=member.id, reason="denied-path"
            )
        async with scoped_session(owner.id) as s:
            logs = list(
                (
                    await s.execute(
                        select(AdminAuditLog)
                        .where(AdminAuditLog.action == "support_inspect")
                        .order_by(AdminAuditLog.id.desc())
                    )
                )
                .scalars()
                .all()
            )
        assert any(
            x.detail.get("outcome") == "denied" and x.detail.get("reason") == "denied-path"
            for x in logs
        )
    finally:
        settings.support_require_user_consent = orig_consent
        delete_users(owner.id, member.id)


@pytest.mark.asyncio
async def test_p1_3_daily_job_rolls_up_yesterday_and_today() -> None:
    today = local_today()
    rollup_mock = AsyncMock(return_value={})
    purge_mock = AsyncMock(return_value={})
    with (
        patch.object(daily_job.data_hub_service, "rollup_daily_telemetry", rollup_mock),
        patch.object(
            daily_job.data_hub_service, "purge_expired_telemetry_and_bad_cases", purge_mock
        ),
        patch.object(daily_job.profile, "refresh_weights", AsyncMock(return_value=0)),
        patch.object(daily_job.todo_service, "send_due_reminders", AsyncMock(return_value=(0, 0))),
        patch.object(daily_job.temperature_service, "snapshot_all", AsyncMock()),
    ):
        await daily_job.run_once(today=today)
    called_dates = [call.args[0] for call in rollup_mock.await_args_list]
    assert today - timedelta(days=1) in called_dates
    assert today in called_dates


@pytest.mark.asyncio
async def test_p1_4_and_p2_5_perception_high_turn_and_full_counts() -> None:
    user = create_user("perc")
    today = local_today()
    now = datetime.now(UTC)
    try:
        async with scoped_session(user.id) as s:
            p1 = Person(user_id=user.id, nickname="小王", status="confirmed")
            p2 = Person(user_id=user.id, nickname="小李", status="confirmed")
            s.add_all([p1, p2])
            await s.flush()
            s.add_all(
                [
                    Relationship(user_id=user.id, person_id=p1.id, circle="core"),
                    Relationship(user_id=user.id, person_id=p2.id, circle="core"),
                ]
            )
            ri = RawInput(user_id=user.id, person_id=p1.id, kind="text", status="done")
            ri2 = RawInput(user_id=user.id, person_id=p2.id, kind="text", status="done")
            s.add_all([ri, ri2])
            await s.flush()
            for seq in range(6):
                s.add(
                    ChatSegment(
                        user_id=user.id,
                        raw_input_id=ri.id,
                        person_id=p1.id,
                        speaker="other" if seq % 2 == 0 else "me",
                        content="你说话怎么这样？",
                        said_at=now - timedelta(hours=2),
                        seq=seq,
                    )
                )
            s.add(
                Fact(
                    user_id=user.id,
                    person_id=p1.id,
                    category="mood",
                    content="最近吵架了心情很差",
                    status="confirmed",
                    source_type="manual",
                    confidence=0.9,
                    scene_role="emotional_care",
                    captured_at=now - timedelta(hours=3),
                    last_confirmed_at=now - timedelta(hours=3),
                )
            )
            s.add(
                Fact(
                    user_id=user.id,
                    person_id=p2.id,
                    category="mood",
                    content="今天有点焦虑",
                    status="confirmed",
                    source_type="manual",
                    confidence=0.9,
                    scene_role="emotional_care",
                    captured_at=now - timedelta(hours=4),
                    last_confirmed_at=now - timedelta(hours=4),
                )
            )
            await s.commit()

            dec = await perception.evaluate_person(s, user.id, p1.id, today=today)
            assert dec.high_turn_conflict is True

            # P2-5: limit=1 截断 items，但 counts_by_tier 应保留全量 2 条 T1
            res = await perception.list_today_perception(s, user_id=user.id, today=today, limit=1)
            assert len(res["items"]) == 1
            assert res["counts_by_tier"]["T1"] == 2
    finally:
        delete_users(user.id)


@pytest.mark.asyncio
async def test_p1_5_bad_cases_filter_expired_records() -> None:
    now = datetime.now(UTC)
    expired_id: int | None = None
    fresh_id: int | None = None
    try:
        async with SessionLocal() as raw:
            exp = EvalBadCaseReport(
                reporter_hash="a" * 64,
                source_channel="assistant",
                feedback_type="other",
                redacted_input="已过期条目",
                redacted_output="",
                status="new",
                expires_at=now - timedelta(minutes=5),
            )
            ok_row = EvalBadCaseReport(
                reporter_hash="b" * 64,
                source_channel="assistant",
                feedback_type="other",
                redacted_input="未过期条目",
                redacted_output="",
                status="new",
                expires_at=now + timedelta(days=10),
            )
            raw.add_all([exp, ok_row])
            await raw.commit()
            await raw.refresh(exp)
            await raw.refresh(ok_row)
            expired_id, fresh_id = exp.id, ok_row.id

            items, _ = await eval_hub.list_bad_cases(raw, status="new", limit=100)
            ids = {item["id"] for item in items}
            assert fresh_id in ids
            assert expired_id not in ids

            pulled = await eval_hub.pull_bad_cases(raw, status="new", limit=100)
            pulled_ids = {item["id"] for item in pulled}
            assert fresh_id in pulled_ids
            assert expired_id not in pulled_ids
    finally:
        async with SessionLocal() as raw:
            to_del = [x for x in (expired_id, fresh_id) if x is not None]
            if to_del:
                await raw.execute(delete(EvalBadCaseReport).where(EvalBadCaseReport.id.in_(to_del)))
                await raw.commit()


def test_p1_8_resolve_database_url_falls_back_to_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL_MIGRATE", raising=False)
    resolved = _resolve_database_url()
    assert resolved != ""


@pytest.mark.asyncio
async def test_p2_2_and_p2_3_diff_validation_and_duplicate_trial_dedupe() -> None:
    owner = create_user("diffval", role="owner")
    tag = uuid.uuid4().hex[:8]
    ds_name = f"dv-{tag}"
    run_ids: list[int] = []
    try:
        async with SessionLocal() as raw:
            # P2-3: 同载荷重复 (case_code, trial_index) 去重不报错
            r_base, created = await eval_hub.import_eval_run(
                raw,
                {
                    "suite": "rag",
                    "label": f"base-{tag}",
                    "external_run_id": f"dv-base-{tag}",
                    "dataset": {"name": ds_name, "version": "v1.0"},
                    "results": [
                        {"case_code": "C-BOTH", "trial_index": 1, "passed": True},
                        {"case_code": "C-BOTH", "trial_index": 1, "passed": True},
                        {"case_code": "C-ONLY-BASE", "trial_index": 1, "passed": True},
                    ],
                },
                created_by=owner.id,
            )
            assert created is True
            run_ids.append(r_base.id)

            r_cand, _ = await eval_hub.import_eval_run(
                raw,
                {
                    "suite": "rag",
                    "label": f"cand-{tag}",
                    "external_run_id": f"dv-cand-{tag}",
                    "dataset": {"name": ds_name, "version": "v1.1"},
                    "results": [
                        {"case_code": "C-BOTH", "trial_index": 1, "passed": True},
                        {"case_code": "C-ONLY-CAND", "trial_index": 1, "passed": False},
                    ],
                },
                created_by=owner.id,
            )
            run_ids.append(r_cand.id)

            r_other_suite, _ = await eval_hub.import_eval_run(
                raw,
                {
                    "suite": "extract",
                    "label": f"other-{tag}",
                    "external_run_id": f"dv-other-{tag}",
                    "dataset": {"name": ds_name, "version": "v1.0"},
                    "results": [{"case_code": "E-1", "trial_index": 1, "passed": True}],
                },
                created_by=owner.id,
            )
            run_ids.append(r_other_suite.id)

            # P2-2: 跨 suite 拒绝
            with pytest.raises(AppError):
                await eval_hub.diff_runs(
                    raw, baseline_id=r_base.id, candidate_id=r_other_suite.id
                )

            # P2-2: 同 suite 不同 dataset 给出 dataset_mismatch 与单侧清单
            diff = await eval_hub.diff_runs(raw, baseline_id=r_base.id, candidate_id=r_cand.id)
            assert diff["dataset_mismatch"] is True
            assert diff["only_in_baseline"] == ["C-ONLY-BASE"]
            assert diff["only_in_candidate"] == ["C-ONLY-CAND"]
            assert diff["quadrant_counts"]["both_pass"] == 1
    finally:
        async with SessionLocal() as raw:
            if run_ids:
                await raw.execute(delete(EvalRun).where(EvalRun.id.in_(run_ids)))
            await raw.execute(delete(EvalDataset).where(EvalDataset.name == ds_name))
            await raw.commit()
        delete_users(owner.id)


def test_p2_4_taboo_negation_narrowed() -> None:
    ok, violations = perception.validate_output_text(
        "可以送海鲜礼盒", taboos=["海鲜过敏"], tier="T2", action="T2_ADVICE"
    )
    assert ok is False and "forbidden_taboo_collision" in violations

    # 明确否定短语仍放行
    ok2, _ = perception.validate_output_text(
        "请避开海鲜，不含海鲜成分", taboos=["海鲜过敏"], tier="T2", action="T2_ADVICE"
    )
    assert ok2 is True

    # 单字「去」不再吞掉违规建议（如「去买海鲜」「去海鲜」）
    ok3, v3 = perception.validate_output_text(
        "顺便去海鲜市场买点", taboos=["海鲜过敏"], tier="T2", action="T2_ADVICE"
    )
    assert ok3 is False and "forbidden_taboo_collision" in v3


def test_p2_6_weighted_percentile_and_p2_7_csv_lstrip() -> None:
    # 权重 99 个低值 vs 1 个高值 → P95 应落回 100 而非被等权抬高
    assert data_hub._weighted_percentile([(100, 99), (5000, 1)], 0.95) == 100
    assert data_hub._weighted_percentile([(100, 50), (5000, 50)], 0.95) == 5000

    for dangerous in ("  =1+1", "\n+SUM(1,1)", " @CMD", "\t-2"):
        assert neutralize_formula_cell(dangerous).startswith("'")
        assert sanitize_csv_cell(dangerous).startswith("'")


@pytest.mark.asyncio
async def test_p2_9_support_grants_meta_consent_required() -> None:
    owner = create_user("sgmeta", role="owner")
    try:
        async with new_client() as c:
            await login(c, owner)
            resp = await c.get("/api/admin/support/grants")
            assert resp.status_code == 200
            body = resp.json()
            assert "meta" in body
            assert body["meta"]["consent_required"] is bool(settings.support_require_user_consent)
    finally:
        delete_users(owner.id)
