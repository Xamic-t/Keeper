"""评测中台、Bad Case 闭环、数据中台与排障 API 端到端测试（v1.1.0）。

覆盖：
  - 普通 member 访问 /api/admin/* 一律 403
  - 幂等 import（相同 external_run_id 不重复建行）
  - 多维 Diff 四象限（regression / improved / both_pass / both_fail）
  - HITL 人工签核（approved / rejected）
  - CSV 公式注入防护（= / + / - / @ 开头前缀单引号）与 Markdown/JSON 导出
  - C 端 👎 脱敏上报（结合用户通讯录实名剥离、无 user_id 字段）+ promote / dismiss + pull-bad-cases
  - C 端 24h 只读授权开关与 Owner 审计查询
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete

from app.db import SessionLocal, scoped_session
from app.models.eval_platform import EvalBadCaseReport, EvalDataset, EvalRun
from app.models.person import Person
from tests.conftest import create_user, csrf_headers, delete_users, login, new_client


@pytest.mark.asyncio
async def test_member_blocked_from_admin_hub_endpoints() -> None:
    member = create_user("mblk")
    try:
        async with new_client() as c:
            await login(c, member)
            for path in (
                "/api/admin/data-hub/overview",
                "/api/admin/data-hub/prompts",
                "/api/admin/eval/datasets",
                "/api/admin/eval/runs",
                "/api/admin/eval/pull-bad-cases",
                "/api/admin/bad-cases",
                "/api/admin/support/grants",
                "/api/admin/support/audit-logs",
            ):
                resp = await c.get(path)
                assert resp.status_code == 403, f"{path} returned {resp.status_code}"
    finally:
        delete_users(member.id)


@pytest.mark.asyncio
async def test_eval_import_idempotent_diff_signoff_and_safe_export() -> None:
    owner = create_user("eown", role="owner")
    tag = uuid.uuid4().hex[:8]
    ds_name = f"test-suite-{tag}"
    created_run_ids: list[int] = []
    try:
        async with new_client() as c:
            csrf = await login(c, owner)
            headers = csrf_headers(csrf)

            base_payload = {
                "suite": "rag",
                "label": f"baseline-{tag}",
                "external_run_id": f"ext-base-{tag}",
                "dataset": {"name": ds_name, "version": "v1.0", "kind": "regression"},
                "config_snapshot": {
                    "prompt_version": "v7",
                    "embedding_model": "bge-m3",
                    "rerank_model": None,
                    "model": "deepseek-flash",
                    "trials_k": 1,
                },
                "summary_metrics": {"recall_at_1": 0.5, "avg_latency_ms": 200},
                "results": [
                    {"case_code": "C-REG", "passed": True, "latency_ms": 100},
                    {"case_code": "C-IMP", "passed": False, "latency_ms": 150},
                    {"case_code": "C-PASS", "passed": True, "latency_ms": 90},
                    {"case_code": "C-FAIL", "passed": False, "latency_ms": 120},
                ],
            }
            r1 = await c.post("/api/admin/eval/runs/import", json=base_payload, headers=headers)
            assert r1.status_code == 201, r1.text
            assert r1.json()["data"]["created"] is True
            base_id = r1.json()["data"]["run"]["id"]
            created_run_ids.append(base_id)

            # 相同 external_run_id 重导必须幂等返回 created=False
            r1_dup = await c.post("/api/admin/eval/runs/import", json=base_payload, headers=headers)
            assert r1_dup.status_code == 201
            assert r1_dup.json()["data"]["created"] is False
            assert r1_dup.json()["data"]["run"]["id"] == base_id

            # 导入候选实验（含恶意公式注入字符串）
            cand_payload = {
                "suite": "rag",
                "label": f"=CMD|'/C calc'!A0-{tag}",
                "external_run_id": f"ext-cand-{tag}",
                "dataset": {"name": ds_name, "version": "v1.0", "kind": "regression"},
                "config_snapshot": {
                    "prompt_version": "v8",
                    "embedding_model": "bge-m3",
                    "rerank_model": "bge-reranker-v2-m3",
                    "model": "deepseek-flash",
                    "trials_k": 1,
                },
                "summary_metrics": {"recall_at_1": 0.75, "avg_latency_ms": 140},
                "results": [
                    {
                        "case_code": "C-REG",
                        "passed": False,
                        "latency_ms": 110,
                        "judge_reason": "+SUM(1,1) 疑似回归",
                    },
                    {"case_code": "C-IMP", "passed": True, "latency_ms": 100},
                    {"case_code": "C-PASS", "passed": True, "latency_ms": 80},
                    {"case_code": "C-FAIL", "passed": False, "latency_ms": 130},
                ],
            }
            r2 = await c.post("/api/admin/eval/runs/import", json=cand_payload, headers=headers)
            assert r2.status_code == 201, r2.text
            cand_id = r2.json()["data"]["run"]["id"]
            created_run_ids.append(cand_id)

            # 四象限 Diff 校验
            diff_resp = await c.get(
                f"/api/admin/eval/diff?baseline_id={base_id}&candidate_id={cand_id}"
            )
            assert diff_resp.status_code == 200
            diff_data = diff_resp.json()["data"]
            assert diff_data["quadrant_counts"] == {
                "regression": 1,
                "improved": 1,
                "both_pass": 1,
                "both_fail": 1,
            }
            assert diff_data["config_diff"]["rerank_model"]["changed"] is True
            assert diff_data["config_diff"]["prompt_version"]["changed"] is True

            # HITL 人工签核
            so_resp = await c.post(
                f"/api/admin/eval/runs/{cand_id}/signoff",
                json={"decision": "approved", "note": "整体召回提升显著"},
                headers=headers,
            )
            assert so_resp.status_code == 200
            assert so_resp.json()["data"]["signoff_status"] == "approved"
            assert so_resp.json()["data"]["signed_off_by"] == owner.id

            # CSV 公式注入防护校验
            csv_resp = await c.get(
                f"/api/admin/eval/runs/{cand_id}/export?format=csv&baseline_id={base_id}"
            )
            assert csv_resp.status_code == 200
            csv_text = csv_resp.text
            assert "'=CMD" in csv_text
            assert "'+SUM(1,1)" in csv_text

            # Markdown & JSON 导出
            md_resp = await c.get(
                f"/api/admin/eval/runs/{cand_id}/export?format=md&baseline_id={base_id}"
            )
            assert md_resp.status_code == 200 and "四象限对比" in md_resp.text
            js_resp = await c.get(f"/api/admin/eval/runs/{cand_id}/export?format=json")
            assert js_resp.status_code == 200 and js_resp.json()["run"]["id"] == cand_id
    finally:
        async with SessionLocal() as raw:
            if created_run_ids:
                await raw.execute(delete(EvalRun).where(EvalRun.id.in_(created_run_ids)))
            await raw.execute(delete(EvalDataset).where(EvalDataset.name == ds_name))
            await raw.commit()
        delete_users(owner.id)


@pytest.mark.asyncio
async def test_bad_case_redacted_lifecycle_and_support_settings_api() -> None:
    owner = create_user("bcown", role="owner")
    member = create_user("bcmem")
    report_ids: list[int] = []
    try:
        # 给 member 建一个真实联系人，验证上报时能精准脱敏
        async with scoped_session(member.id) as sm:
            sm.add(Person(user_id=member.id, nickname="陈美玲", aliases=["陈姐"]))
            await sm.commit()

        async with new_client() as cm, new_client() as co:
            csrf_m = await login(cm, member)
            csrf_o = await login(co, owner)

            # C 端 👎 上报
            sub = await cm.post(
                "/api/feedback/bad-case",
                json={
                    "source_channel": "assistant",
                    "feedback_type": "taboo_hit",
                    "raw_input": "帮我给陈美玲推荐礼物，她微信 chen_ml123，手机 13911112222",
                    "raw_output": "建议送陈姐酒水礼盒",
                    "tool_trace": [
                        {
                            "tool": "keeper_recommendations",
                            "ok": True,
                            "args": {"q": "陈美玲"},
                        }
                    ],
                },
                headers=csrf_headers(csrf_m),
            )
            assert sub.status_code == 201, sub.text
            rid = sub.json()["data"]["id"]
            report_ids.append(rid)
            redacted = sub.json()["data"]["redacted_input"]
            assert "陈美玲" not in redacted
            assert "13911112222" not in redacted
            assert "chen_ml123" not in redacted

            # 拉取接口绝不含 user_id
            pulled = await co.get("/api/admin/eval/pull-bad-cases?status=new")
            assert pulled.status_code == 200
            matched = next(x for x in pulled.json()["data"] if x["id"] == rid)
            assert "user_id" not in matched
            assert "陈姐" not in matched["redacted_output"]

            # 升格为黄金用例
            prom = await co.post(
                f"/api/admin/bad-cases/{rid}/promote",
                json={"suite": "harness", "case_code": f"BC-TEST-{rid}"},
                headers=csrf_headers(csrf_o),
            )
            assert prom.status_code == 200, prom.text
            assert prom.json()["data"]["report"]["status"] == "promoted"

            # C 端再提交一条并 dismiss
            sub2 = await cm.post(
                "/api/feedback/bad-case",
                json={
                    "source_channel": "extract",
                    "feedback_type": "other",
                    "raw_input": "测试忽略条目",
                },
                headers=csrf_headers(csrf_m),
            )
            assert sub2.status_code == 201
            rid2 = sub2.json()["data"]["id"]
            report_ids.append(rid2)
            dis = await co.post(
                f"/api/admin/bad-cases/{rid2}/dismiss", headers=csrf_headers(csrf_o)
            )
            assert dis.status_code == 200
            assert dis.json()["data"]["status"] == "ignored"

            # C 端 24h 只读授权全周期
            en = await cm.post(
                "/api/settings/support-access",
                json={"hours": 24, "note": "帮我看看抽取报错"},
                headers=csrf_headers(csrf_m),
            )
            assert en.status_code == 201
            assert en.json()["data"]["active_grant"]["is_active"] is True

            grants = await co.get("/api/admin/support/grants")
            assert grants.status_code == 200
            assert any(g["user_id"] == member.id for g in grants.json()["data"])

            insp = await co.post(
                f"/api/admin/support/inspect/{member.id}",
                json={"reason": "排查抽取"},
                headers=csrf_headers(csrf_o),
            )
            assert insp.status_code == 200
            assert insp.json()["data"]["readonly_tx"] is True

            audit = await co.get("/api/admin/support/audit-logs")
            assert audit.status_code == 200
            assert audit.json()["data"][0]["action"] == "support_inspect"

            rev = await cm.delete("/api/settings/support-access", headers=csrf_headers(csrf_m))
            assert rev.status_code == 200
            assert rev.json()["data"]["active_grant"] is None
    finally:
        async with SessionLocal() as raw:
            if report_ids:
                await raw.execute(
                    delete(EvalBadCaseReport).where(EvalBadCaseReport.id.in_(report_ids))
                )
            await raw.execute(delete(EvalDataset).where(EvalDataset.name == "online-bad-cases"))
            await raw.commit()
        delete_users(owner.id, member.id)
