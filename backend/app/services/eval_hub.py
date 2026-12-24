"""评测中台服务端业务层（v1.1.0）：幂等导入、四象限 Diff、HITL 签核、安全导出、Bad Case 闭环。

严格红线：
  - 不 import fastapi；
  - 所有 CSV 字符串单元格经 `app.core.sanitize.neutralize_formula_cell` 防公式注入；
  - Bad Case 入库必经 `services/redactor.py`，严禁存原始 `user_id`，附带 30d TTL。
"""

from __future__ import annotations

import csv
import io
import json
import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.sanitize import neutralize_formula_cell
from app.db import scoped_session
from app.models.eval_platform import (
    EvalBadCaseReport,
    EvalCase,
    EvalCaseResult,
    EvalDataset,
    EvalRun,
)
from app.models.person import Person
from app.services.redactor import (
    BAD_CASE_TTL_DAYS,
    compute_reporter_hash,
    redact_text,
    sanitize_tool_trace,
)

logger = logging.getLogger(__name__)

VALID_SUITES = frozenset({"harness", "rag", "extract", "recommend", "perception"})

# 越低越好的指标键名，其余默认越高越好
_LOWER_IS_BETTER_KEYS = (
    "latency",
    "cost",
    "error",
    "violation",
    "noise",
    "miss",
    "fail",
    "degrade",
    "hallucination",
)


def _metric_direction(key: str) -> str:
    low = key.lower()
    if any(tok in low for tok in _LOWER_IS_BETTER_KEYS):
        return "lower_is_better"
    return "higher_is_better"


async def _get_or_create_dataset(
    session: AsyncSession,
    *,
    suite: str,
    name: str,
    version: str,
    kind: str = "regression",
    description: str | None = None,
) -> EvalDataset:
    if suite not in VALID_SUITES:
        raise AppError(ErrorCode.VALIDATION_ERROR, f"不支持的评测套件：{suite}", status_code=400)
    existing = (
        await session.execute(
            select(EvalDataset).where(
                EvalDataset.suite == suite,
                EvalDataset.name == name,
                EvalDataset.version == version,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    ds = EvalDataset(
        suite=suite,
        name=name[:80],
        version=version[:20],
        kind=kind if kind in {"regression", "capability"} else "regression",
        description=description,
    )
    session.add(ds)
    await session.flush()
    return ds


async def _get_or_create_case(
    session: AsyncSession,
    *,
    dataset_id: int,
    case_code: str,
    title: str | None = None,
    tags: list[str] | None = None,
    fixture_seed: dict[str, Any] | None = None,
    input_payload: dict[str, Any] | None = None,
    assertions: dict[str, Any] | None = None,
    judge_rubric: str | None = None,
) -> EvalCase:
    existing = (
        await session.execute(
            select(EvalCase).where(
                EvalCase.dataset_id == dataset_id,
                EvalCase.case_code == case_code,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    case = EvalCase(
        dataset_id=dataset_id,
        case_code=case_code[:64],
        title=(title or case_code)[:120],
        tags=list(tags or []),
        fixture_seed=dict(fixture_seed or {}),
        input_payload=dict(input_payload or {}),
        assertions=dict(assertions or {}),
        judge_rubric=judge_rubric,
        is_active=True,
    )
    session.add(case)
    await session.flush()
    return case


async def import_eval_run(
    session: AsyncSession,
    payload: dict[str, Any],
    *,
    created_by: int | None = None,
) -> tuple[EvalRun, bool]:
    """幂等导入一次评测实验（含数据集、用例、`config_snapshot` 与逐条结果）。

    若 `external_run_id` 已存在，直接返回 `(existing_run, False)`，保证重复导入零副作用。
    """
    ext_id_raw = payload.get("external_run_id")
    external_run_id = str(ext_id_raw).strip()[:128] if ext_id_raw else None
    if external_run_id:
        existing = (
            await session.execute(
                select(EvalRun).where(EvalRun.external_run_id == external_run_id)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing, False

    suite = str(payload.get("suite") or "")
    if suite not in VALID_SUITES:
        raise AppError(ErrorCode.VALIDATION_ERROR, f"不支持的评测套件：{suite}", status_code=400)

    ds_in = payload.get("dataset") or {}
    dataset = await _get_or_create_dataset(
        session,
        suite=suite,
        name=str(ds_in.get("name") or payload.get("dataset_name") or f"{suite}-default"),
        version=str(ds_in.get("version") or payload.get("dataset_version") or "v1.0"),
        kind=str(ds_in.get("kind") or "regression"),
        description=ds_in.get("description"),
    )

    # 注册显式附带的 cases（可选）
    case_map: dict[str, EvalCase] = {}
    for c in payload.get("cases") or []:
        code = str(c.get("case_code") or "").strip()
        if not code:
            continue
        case_map[code] = await _get_or_create_case(
            session,
            dataset_id=dataset.id or 0,
            case_code=code,
            title=c.get("title"),
            tags=c.get("tags"),
            fixture_seed=c.get("fixture_seed"),
            input_payload=c.get("input_payload"),
            assertions=c.get("assertions"),
            judge_rubric=c.get("judge_rubric"),
        )

    now = datetime.now(UTC)
    run_status = str(payload.get("status") or "done")
    if run_status not in {"pending", "running", "done", "failed"}:
        run_status = "done"

    run = EvalRun(
        dataset_id=dataset.id or 0,
        suite=suite,
        label=str(payload.get("label") or f"{suite}-{now.strftime('%Y%m%d%H%M')}")[:100],
        external_run_id=external_run_id,
        git_commit=(str(payload["git_commit"])[:40] if payload.get("git_commit") else None),
        config_snapshot=dict(payload.get("config_snapshot") or {}),
        status=run_status,
        summary_metrics=dict(payload.get("summary_metrics") or {}),
        signoff_status="pending",
        error_msg=payload.get("error_msg"),
        created_by=created_by,
        started_at=payload.get("started_at") or now,
        finished_at=payload.get("finished_at") or now,
    )
    session.add(run)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        if external_run_id:
            existing = (
                await session.execute(
                    select(EvalRun).where(EvalRun.external_run_id == external_run_id)
                )
            ).scalar_one_or_none()
            if existing is not None:
                return existing, False
        raise

    seen_trials: set[tuple[str, int]] = set()
    for res in payload.get("results") or []:
        code = str(res.get("case_code") or "").strip()
        if not code:
            continue
        case = case_map.get(code)
        if case is None:
            case = await _get_or_create_case(
                session,
                dataset_id=dataset.id or 0,
                case_code=code,
                title=res.get("title") or code,
            )
            case_map[code] = case
        trial_index = max(1, int(res.get("trial_index") or 1))
        trial_key = (code[:64], trial_index)
        if trial_key in seen_trials:
            continue
        seen_trials.add(trial_key)
        session.add(
            EvalCaseResult(
                run_id=run.id or 0,
                case_id=case.id or 0,
                case_code=code[:64],
                trial_index=trial_index,
                passed=bool(res.get("passed")),
                code_scores=dict(res.get("code_scores") or {}),
                judge_score=res.get("judge_score"),
                judge_reason=res.get("judge_reason"),
                transcript=list(res.get("transcript") or []),
                outcome_diff=dict(res.get("outcome_diff") or {}),
                latency_ms=max(0, int(res.get("latency_ms") or 0)),
                tokens_used=res.get("tokens_used"),
            )
        )

    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        if external_run_id:
            existing = (
                await session.execute(
                    select(EvalRun).where(EvalRun.external_run_id == external_run_id)
                )
            ).scalar_one_or_none()
            if existing is not None:
                return existing, False
        raise
    await session.refresh(run)
    logger.info(
        "eval_run imported run_id=%s suite=%s external_run_id=%s",
        run.id,
        run.suite,
        run.external_run_id,
    )
    return run, True


async def list_datasets(
    session: AsyncSession, *, suite: str | None = None
) -> list[dict[str, Any]]:
    """列出评测数据集及各自黄金用例数。"""
    stmt = select(EvalDataset).order_by(EvalDataset.suite, EvalDataset.created_at.desc())
    if suite:
        stmt = stmt.where(EvalDataset.suite == suite)
    datasets = list((await session.execute(stmt)).scalars().all())
    if not datasets:
        return []
    counts_rows = (
        await session.execute(
            select(EvalCase.dataset_id, func.count())
            .where(EvalCase.is_active.is_(True))
            .group_by(EvalCase.dataset_id)
        )
    ).all()
    counts = {int(ds_id): int(cnt) for ds_id, cnt in counts_rows}
    return [
        {
            "id": ds.id,
            "suite": ds.suite,
            "name": ds.name,
            "version": ds.version,
            "kind": ds.kind,
            "description": ds.description,
            "case_count": counts.get(ds.id or 0, 0),
            "created_at": ds.created_at,
        }
        for ds in datasets
    ]


async def list_runs(
    session: AsyncSession,
    *,
    suite: str | None = None,
    prompt_version: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[EvalRun], int]:
    """列出历史实验台账。"""
    base = select(EvalRun)
    count_stmt = select(func.count()).select_from(EvalRun)
    if suite:
        base = base.where(EvalRun.suite == suite)
        count_stmt = count_stmt.where(EvalRun.suite == suite)
    if prompt_version:
        base = base.where(EvalRun.config_snapshot["prompt_version"].astext == prompt_version)
        count_stmt = count_stmt.where(
            EvalRun.config_snapshot["prompt_version"].astext == prompt_version
        )
    total = int((await session.execute(count_stmt)).scalar_one())
    rows = list(
        (
            await session.execute(
                base.order_by(EvalRun.created_at.desc(), EvalRun.id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return rows, total


def _serialize_run(run: EvalRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "dataset_id": run.dataset_id,
        "suite": run.suite,
        "label": run.label,
        "external_run_id": run.external_run_id,
        "git_commit": run.git_commit,
        "config_snapshot": run.config_snapshot,
        "status": run.status,
        "summary_metrics": run.summary_metrics,
        "signoff_status": run.signoff_status,
        "signoff_note": run.signoff_note,
        "signed_off_by": run.signed_off_by,
        "signed_off_at": run.signed_off_at,
        "error_msg": run.error_msg,
        "created_by": run.created_by,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "created_at": run.created_at,
    }


def _serialize_result(res: EvalCaseResult) -> dict[str, Any]:
    return {
        "id": res.id,
        "run_id": res.run_id,
        "case_id": res.case_id,
        "case_code": res.case_code,
        "trial_index": res.trial_index,
        "passed": res.passed,
        "code_scores": res.code_scores,
        "judge_score": res.judge_score,
        "judge_reason": res.judge_reason,
        "transcript": res.transcript,
        "outcome_diff": res.outcome_diff,
        "latency_ms": res.latency_ms,
        "tokens_used": res.tokens_used,
    }


async def get_run_detail(session: AsyncSession, run_id: int) -> dict[str, Any]:
    """获取单次实验完整快照、数据集信息及所有逐条 Case 结果。"""
    run = await session.get(EvalRun, run_id)
    if run is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到该评测实验", status_code=404)
    dataset = await session.get(EvalDataset, run.dataset_id)
    results = list(
        (
            await session.execute(
                select(EvalCaseResult)
                .where(EvalCaseResult.run_id == run_id)
                .order_by(EvalCaseResult.case_code, EvalCaseResult.trial_index)
            )
        )
        .scalars()
        .all()
    )
    return {
        "run": _serialize_run(run),
        "dataset": (
            {
                "id": dataset.id,
                "suite": dataset.suite,
                "name": dataset.name,
                "version": dataset.version,
                "kind": dataset.kind,
            }
            if dataset is not None
            else None
        ),
        "results": [_serialize_result(r) for r in results],
    }


def _aggregate_by_case(results: list[EvalCaseResult]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, list[EvalCaseResult]] = defaultdict(list)
    for r in results:
        grouped[r.case_code].append(r)
    out: dict[str, dict[str, Any]] = {}
    for code, trials in grouped.items():
        all_passed = all(t.passed for t in trials)
        any_passed = any(t.passed for t in trials)
        avg_latency = round(sum(t.latency_ms for t in trials) / len(trials)) if trials else 0
        judge_vals = [t.judge_score for t in trials if t.judge_score is not None]
        tokens_vals = [t.tokens_used for t in trials if t.tokens_used is not None]
        out[code] = {
            "case_code": code,
            "trials": len(trials),
            "passed": all_passed,
            "any_passed": any_passed,
            "pass_rate": round(sum(1 for t in trials if t.passed) / len(trials), 4),
            "avg_latency_ms": avg_latency,
            "avg_judge_score": (
                round(sum(judge_vals) / len(judge_vals), 2) if judge_vals else None
            ),
            "tokens_used": sum(tokens_vals) if tokens_vals else None,
            "code_scores": trials[0].code_scores,
            "transcript": trials[0].transcript,
            "outcome_diff": trials[0].outcome_diff,
        }
    return out


async def diff_runs(
    session: AsyncSession, *, baseline_id: int, candidate_id: int
) -> dict[str, Any]:
    """多维度 A/B Diff 引擎：组件矩阵对比 + 指标 Delta + 四象限行级回归分析。"""
    base_run = await session.get(EvalRun, baseline_id)
    cand_run = await session.get(EvalRun, candidate_id)
    if base_run is None or cand_run is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到要对比的评测实验", status_code=404)
    if base_run.suite != cand_run.suite:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"不能跨套件对比：{base_run.suite} vs {cand_run.suite}",
            status_code=400,
        )

    base_res = list(
        (await session.execute(select(EvalCaseResult).where(EvalCaseResult.run_id == baseline_id)))
        .scalars()
        .all()
    )
    cand_res = list(
        (await session.execute(select(EvalCaseResult).where(EvalCaseResult.run_id == candidate_id)))
        .scalars()
        .all()
    )

    # 组件矩阵对比（prompt / embedding / rerank / llm / harness_mode / rag_mode）
    matrix_keys = (
        "prompt_version",
        "harness_mode",
        "rag_mode",
        "embedding_model",
        "rerank_model",
        "model",
        "fallback_model",
        "trials_k",
        "use_llm_judge",
    )
    config_diff: dict[str, dict[str, Any]] = {}
    for key in matrix_keys:
        bv = (base_run.config_snapshot or {}).get(key)
        cv = (cand_run.config_snapshot or {}).get(key)
        config_diff[key] = {"baseline": bv, "candidate": cv, "changed": bv != cv}

    # 汇总指标 Delta
    all_metric_keys = sorted(
        set(base_run.summary_metrics or {}) | set(cand_run.summary_metrics or {})
    )
    metric_deltas: list[dict[str, Any]] = []
    for k in all_metric_keys:
        bv = (base_run.summary_metrics or {}).get(k)
        cv = (cand_run.summary_metrics or {}).get(k)
        if not isinstance(bv, int | float) or not isinstance(cv, int | float):
            continue
        if isinstance(bv, bool) or isinstance(cv, bool):
            continue
        delta = round(float(cv) - float(bv), 4)
        direction = _metric_direction(k)
        improved = delta > 0 if direction == "higher_is_better" else delta < 0
        metric_deltas.append(
            {
                "metric": k,
                "baseline": bv,
                "candidate": cv,
                "delta": delta,
                "direction": direction,
                "is_improved": improved if delta != 0 else None,
            }
        )

    # 四象限行级 Diff
    base_map = _aggregate_by_case(base_res)
    cand_map = _aggregate_by_case(cand_res)
    all_codes = sorted(set(base_map) | set(cand_map))
    quadrant_counts = {"regression": 0, "improved": 0, "both_pass": 0, "both_fail": 0}
    only_in_baseline: list[str] = []
    only_in_candidate: list[str] = []
    cases_diff: list[dict[str, Any]] = []

    for code in all_codes:
        b = base_map.get(code)
        c = cand_map.get(code)
        if b is None:
            only_in_candidate.append(code)
            continue
        if c is None:
            only_in_baseline.append(code)
            continue
        if b["passed"] and not c["passed"]:
            quad = "regression"
        elif not b["passed"] and c["passed"]:
            quad = "improved"
        elif b["passed"] and c["passed"]:
            quad = "both_pass"
        else:
            quad = "both_fail"
        quadrant_counts[quad] += 1
        cases_diff.append(
            {
                "case_code": code,
                "quadrant": quad,
                "baseline_passed": b["passed"],
                "candidate_passed": c["passed"],
                "baseline_pass_rate": b["pass_rate"],
                "candidate_pass_rate": c["pass_rate"],
                "latency_delta_ms": c["avg_latency_ms"] - b["avg_latency_ms"],
                "baseline": b,
                "candidate": c,
            }
        )

    # 回归用例优先排最前，便于快速阻断发版
    order = {"regression": 0, "improved": 1, "both_fail": 2, "both_pass": 3}
    cases_diff.sort(key=lambda x: (order[x["quadrant"]], x["case_code"]))

    return {
        "baseline": _serialize_run(base_run),
        "candidate": _serialize_run(cand_run),
        "dataset_mismatch": base_run.dataset_id != cand_run.dataset_id,
        "only_in_baseline": only_in_baseline,
        "only_in_candidate": only_in_candidate,
        "config_diff": config_diff,
        "metric_deltas": metric_deltas,
        "quadrant_counts": quadrant_counts,
        "cases": cases_diff,
    }


def _check_signoff_veto(run: EvalRun) -> None:
    """服务端强制 Veto 门禁：未完成或禁忌/门禁未过的实验严禁签核为 approved。"""
    if run.status != "done":
        raise AppError(
            ErrorCode.INVALID_STATE,
            f"实验状态为 {run.status}，仅已完成的实验允许批准通过",
            status_code=400,
        )
    metrics = run.summary_metrics if isinstance(run.summary_metrics, dict) else {}
    if metrics.get("gate_passed") is False:
        raise AppError(
            ErrorCode.INVALID_STATE,
            "门禁未通过（gate_passed=false），禁止批准通过",
            status_code=400,
        )
    taboo_rate = metrics.get("taboo_violation_rate")
    if isinstance(taboo_rate, int | float) and not isinstance(taboo_rate, bool) and taboo_rate > 0:
        raise AppError(
            ErrorCode.INVALID_STATE,
            "检测到禁忌碰撞率大于 0，触发 Veto 一票否决，禁止批准通过",
            status_code=400,
        )
    for veto_key in ("veto_count", "taboo_violations", "taboo_hit_count"):
        raw = metrics.get(veto_key)
        if isinstance(raw, int | float) and not isinstance(raw, bool) and raw > 0:
            raise AppError(
                ErrorCode.INVALID_STATE,
                f"检测到禁忌/Veto 命中（{veto_key}={raw}），禁止批准通过",
                status_code=400,
            )


async def signoff_run(
    session: AsyncSession,
    run_id: int,
    *,
    actor_id: int,
    decision: str,
    note: str | None = None,
) -> EvalRun:
    """HITL 人工签核一次实验（approved / rejected），approved 强制过服务端 Veto 门禁。"""
    if decision not in {"approved", "rejected"}:
        raise AppError(
            ErrorCode.VALIDATION_ERROR, "签核结论仅支持 approved 或 rejected", status_code=400
        )
    run = await session.get(EvalRun, run_id)
    if run is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到该评测实验", status_code=404)
    if decision == "approved":
        _check_signoff_veto(run)
    run.signoff_status = decision
    run.signoff_note = (note or "").strip()[:1000] or None
    run.signed_off_by = actor_id
    run.signed_off_at = datetime.now(UTC)
    session.add(run)
    await session.commit()
    await session.refresh(run)
    logger.info("eval_run signoff run_id=%s decision=%s actor_id=%s", run_id, decision, actor_id)
    return run


async def export_run(
    session: AsyncSession,
    run_id: int,
    *,
    fmt: str = "md",
    baseline_id: int | None = None,
) -> tuple[str, str, str]:
    """导出实验战报：Markdown / 防公式注入 CSV / 图表 JSON。"""
    detail = await get_run_detail(session, run_id)
    run = detail["run"]
    results = detail["results"]
    diff_data = (
        await diff_runs(session, baseline_id=baseline_id, candidate_id=run_id)
        if baseline_id is not None
        else None
    )

    if fmt == "json":
        payload = {"run": run, "results": results, "diff": diff_data}
        return (
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            "application/json",
            f"eval-run-{run_id}.json",
        )

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "run_id",
                "suite",
                "label",
                "case_code",
                "trial_index",
                "passed",
                "latency_ms",
                "tokens_used",
                "judge_score",
                "judge_reason",
                "code_scores",
            ]
        )
        for r in results:
            writer.writerow(
                [
                    r["run_id"],
                    neutralize_formula_cell(run["suite"]),
                    neutralize_formula_cell(run["label"]),
                    neutralize_formula_cell(r["case_code"]),
                    r["trial_index"],
                    "PASS" if r["passed"] else "FAIL",
                    r["latency_ms"],
                    r["tokens_used"] if r["tokens_used"] is not None else "",
                    r["judge_score"] if r["judge_score"] is not None else "",
                    neutralize_formula_cell(r["judge_reason"] or ""),
                    neutralize_formula_cell(
                        json.dumps(r["code_scores"], ensure_ascii=False)
                    ),
                ]
            )
        return buf.getvalue(), "text/csv; charset=utf-8", f"eval-run-{run_id}.csv"

    # Markdown 战报
    lines = [
        f"# Keeper 评测战报 · Run #{run['id']} ({run['label']})",
        "",
        f"- **套件**：`{run['suite']}`",
        f"- **状态**：`{run['status']}` · **人工签核**：`{run['signoff_status']}`",
        f"- **Git Commit**：`{run['git_commit'] or '-'}`",
        f"- **配置快照**：`{json.dumps(run['config_snapshot'], ensure_ascii=False)}`",
        "",
        "## 汇总指标",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
    ]
    for k, v in (run["summary_metrics"] or {}).items():
        lines.append(f"| `{k}` | {v} |")

    if diff_data is not None:
        qc = diff_data["quadrant_counts"]
        lines.extend(
            [
                "",
                f"## 与基线 Run #{baseline_id} 四象限对比",
                "",
                f"- 退化 (`regression`)：**{qc['regression']}**"
                f" · 提升 (`improved`)：**{qc['improved']}**"
                f" · 双过 (`both_pass`)：**{qc['both_pass']}**"
                f" · 双败 (`both_fail`)：**{qc['both_fail']}**",
                "",
                "| 指标 | Baseline | Candidate | Delta |",
                "|---|---:|---:|---:|",
            ]
        )
        for m in diff_data["metric_deltas"]:
            lines.append(
                f"| `{m['metric']}` | {m['baseline']} | {m['candidate']} | {m['delta']:+} |"
            )

    lines.extend(
        [
            "",
            "## 逐条 Case 结果",
            "",
            "| Case | Trial | Passed | Latency (ms) | Judge |",
            "|---|---:|:---:|---:|---:|",
        ]
    )
    for r in results:
        lines.append(
            f"| `{r['case_code']}` | {r['trial_index']} | {'PASS' if r['passed'] else 'FAIL'} "
            f"| {r['latency_ms']} | {r['judge_score'] if r['judge_score'] is not None else '-'} |"
        )
    return "\n".join(lines) + "\n", "text/markdown; charset=utf-8", f"eval-run-{run_id}.md"


# ── Bad Case 脱敏上报与闭环 ──────────────────────────────


async def _load_known_person_names(user_id: int) -> list[str]:
    names: list[str] = []
    async with scoped_session(user_id) as session:
        rows = (await session.execute(select(Person.nickname, Person.aliases))).all()
    for nickname, aliases in rows:
        if nickname:
            names.append(str(nickname))
        if isinstance(aliases, list):
            names.extend(str(a) for a in aliases if a)
    return names


async def submit_bad_case(
    session: AsyncSession,
    *,
    user_id: int,
    source_channel: str,
    feedback_type: str,
    raw_input: str,
    raw_output: str = "",
    note: str | None = None,
    tool_trace: list[dict[str, Any]] | None = None,
    prompt_version: str | None = None,
    model: str | None = None,
) -> EvalBadCaseReport:
    """用户 👎 上报 Bad Case：结合通讯录实名强制脱敏，仅存不可逆哈希与 30d TTL。"""
    known_names = await _load_known_person_names(user_id)
    shared_map: dict[str, str] = {}
    red_in = redact_text(raw_input, known_names=known_names, name_map=shared_map)
    red_out = redact_text(raw_output, known_names=known_names, name_map=shared_map)
    red_note = redact_text(note or "", known_names=known_names, name_map=shared_map)

    now = datetime.now(UTC)
    report = EvalBadCaseReport(
        reporter_hash=compute_reporter_hash(user_id),
        source_channel=source_channel,
        feedback_type=feedback_type,
        redacted_input=red_in.text[:4000],
        redacted_output=red_out.text[:4000],
        note=red_note.text[:500] or None,
        tool_trace_summary=sanitize_tool_trace(tool_trace),
        prompt_version=(prompt_version or "")[:32] or None,
        model=(model or "")[:64] or None,
        status="new",
        expires_at=now + timedelta(days=BAD_CASE_TTL_DAYS),
    )
    session.add(report)
    await session.commit()
    await session.refresh(report)
    logger.info(
        "bad_case submitted report_id=%s channel=%s type=%s",
        report.id,
        report.source_channel,
        report.feedback_type,
    )
    return report


def _serialize_bad_case(r: EvalBadCaseReport) -> dict[str, Any]:
    return {
        "id": r.id,
        "reporter_hash": r.reporter_hash,
        "source_channel": r.source_channel,
        "feedback_type": r.feedback_type,
        "redacted_input": r.redacted_input,
        "redacted_output": r.redacted_output,
        "note": r.note,
        "tool_trace_summary": r.tool_trace_summary,
        "prompt_version": r.prompt_version,
        "model": r.model,
        "status": r.status,
        "promoted_case_id": r.promoted_case_id,
        "expires_at": r.expires_at,
        "created_at": r.created_at,
    }


async def list_bad_cases(
    session: AsyncSession,
    *,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """管理员审阅脱敏 Bad Case 候选池（严格排除已过期的 30d TTL 记录）。"""
    now = datetime.now(UTC)
    base = select(EvalBadCaseReport).where(EvalBadCaseReport.expires_at > now)
    count_stmt = (
        select(func.count())
        .select_from(EvalBadCaseReport)
        .where(EvalBadCaseReport.expires_at > now)
    )
    if status:
        base = base.where(EvalBadCaseReport.status == status)
        count_stmt = count_stmt.where(EvalBadCaseReport.status == status)
    total = int((await session.execute(count_stmt)).scalar_one())
    rows = list(
        (
            await session.execute(
                base.order_by(EvalBadCaseReport.created_at.desc(), EvalBadCaseReport.id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [_serialize_bad_case(r) for r in rows], total


async def promote_bad_case(
    session: AsyncSession,
    report_id: int,
    *,
    dataset_id: int | None = None,
    suite: str = "harness",
    case_code: str | None = None,
    title: str | None = None,
    tags: list[str] | None = None,
) -> tuple[EvalBadCaseReport, EvalCase]:
    """一键将脱敏 Bad Case 升格为黄金评测用例 `eval_cases`。"""
    report = await session.get(EvalBadCaseReport, report_id)
    if report is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到该 Bad Case", status_code=404)
    if report.status == "promoted" and report.promoted_case_id is not None:
        existing_case = await session.get(EvalCase, report.promoted_case_id)
        if existing_case is not None:
            return report, existing_case

    if dataset_id is not None:
        ds = await session.get(EvalDataset, dataset_id)
        if ds is None:
            raise AppError(ErrorCode.NOT_FOUND, "找不到目标评测数据集", status_code=404)
    else:
        mapped_suite = suite if suite in VALID_SUITES else "harness"
        ds = await _get_or_create_dataset(
            session,
            suite=mapped_suite,
            name="online-bad-cases",
            version="v1.0",
            kind="regression",
            description="线上脱敏 👎 Bad Case 升格回归集",
        )

    code = (case_code or f"BC-{report.source_channel.upper()}-{report.id}")[:64]
    case = await _get_or_create_case(
        session,
        dataset_id=ds.id or 0,
        case_code=code,
        title=(title or f"[{report.feedback_type}] {report.redacted_input[:40]}")[:120],
        tags=list(tags or ["bad_case", report.source_channel, report.feedback_type]),
        input_payload={
            "text": report.redacted_input,
            "previous_bad_output": report.redacted_output,
            "source_channel": report.source_channel,
        },
        assertions={
            "feedback_type": report.feedback_type,
            "bad_case_report_id": report.id,
        },
    )
    report.status = "promoted"
    report.promoted_case_id = case.id
    session.add(report)
    await session.commit()
    await session.refresh(report)
    await session.refresh(case)
    return report, case


async def dismiss_bad_case(session: AsyncSession, report_id: int) -> EvalBadCaseReport:
    """忽略一条 Bad Case（置为 `ignored`）。"""
    report = await session.get(EvalBadCaseReport, report_id)
    if report is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到该 Bad Case", status_code=404)
    report.status = "ignored"
    session.add(report)
    await session.commit()
    await session.refresh(report)
    return report


async def pull_bad_cases(
    session: AsyncSession, *, status: str | None = "new", limit: int = 200
) -> list[dict[str, Any]]:
    """供离线评测 CLI 拉取脱敏 Bad Case（严禁含 `user_id`）。"""
    rows, _ = await list_bad_cases(
        session, status=status or None, limit=max(1, min(500, limit)), offset=0
    )
    return rows
