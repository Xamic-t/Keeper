"""评测报告导出与四象限 Diff（Markdown / 防公式注入 CSV / 前端图表 JSON）。"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Sequence
from typing import Any

from eval_engine.schemas import DiffEntry, DiffReport, EvalRunReport

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")


def sanitize_csv_cell(value: Any) -> str:
    """防 CSV 公式注入：以公式前缀（含前导空白后）开头的单元格前置 `'`。"""
    text = "" if value is None else str(value)
    if text and (text[0] in _FORMULA_PREFIXES or text.lstrip()[0:1] in _FORMULA_PREFIXES):
        return f"'{text}"
    return text


def compute_four_quadrant_diff(
    baseline: EvalRunReport,
    candidate: EvalRunReport,
) -> DiffReport:
    """对任意两次 Run 执行指标 Delta 与四象限行级 Diff。"""
    base_map = {cr.case_code: cr for cr in baseline.case_results}
    cand_map = {cr.case_code: cr for cr in candidate.case_results}
    all_codes = sorted(set(base_map) | set(cand_map))

    counts = {"regression": 0, "improved": 0, "both_pass": 0, "both_fail": 0}
    entries: list[DiffEntry] = []
    for code in all_codes:
        b = base_map.get(code)
        c = cand_map.get(code)
        b_ok = bool(b.passed) if b is not None else False
        c_ok = bool(c.passed) if c is not None else False
        if b_ok and not c_ok:
            quad = "regression"
        elif not b_ok and c_ok:
            quad = "improved"
        elif b_ok and c_ok:
            quad = "both_pass"
        else:
            quad = "both_fail"
        counts[quad] += 1
        title = (c.title if c is not None else (b.title if b is not None else code))
        note = ""
        if c is not None and c.veto_triggered:
            note = "候选触发禁忌一票否决"
        elif quad == "regression":
            note = "基线通过→候选失败"
        elif quad == "improved":
            note = "基线失败→候选通过"
        entries.append(
            DiffEntry(
                case_code=code,
                title=title,
                quadrant=quad,
                baseline_passed=b_ok,
                candidate_passed=c_ok,
                baseline_pass_pow_k=b.pass_pow_k if b is not None else 0.0,
                candidate_pass_pow_k=c.pass_pow_k if c is not None else 0.0,
                baseline_latency_ms=b.avg_latency_ms if b is not None else 0.0,
                candidate_latency_ms=c.avg_latency_ms if c is not None else 0.0,
                baseline_veto=bool(b.veto_triggered) if b is not None else False,
                candidate_veto=bool(c.veto_triggered) if c is not None else False,
                note=note,
            )
        )

    deltas: dict[str, float] = {}
    all_keys = sorted(set(baseline.summary_metrics) | set(candidate.summary_metrics))
    for key in all_keys:
        bv = baseline.summary_metrics.get(key)
        cv = candidate.summary_metrics.get(key)
        if isinstance(bv, (int, float)) and isinstance(cv, (int, float)):
            deltas[key] = round(float(cv) - float(bv), 4)

    return DiffReport(
        baseline_label=baseline.label,
        candidate_label=candidate.label,
        suite=candidate.suite,
        metric_deltas=deltas,
        counts=counts,
        entries=entries,
        pairwise_win_rate=candidate.pairwise_summary,
    )


def _fmt_metric(key: str, val: Any) -> str:
    if isinstance(val, bool):
        return "是" if val else "否"
    if isinstance(val, float):
        if key.endswith("rate") or key.startswith(("recall_", "pass_", "mrr", "f1", "precision")):
            return f"{val * 100:.1f}%"
        return f"{val:.4f}"
    return str(val)


def export_markdown(
    runs: Sequence[EvalRunReport],
    *,
    diff: DiffReport | None = None,
) -> str:
    """导出可读性强、可直接放进评审/论文的 Markdown 评测对比报告。"""
    if not runs:
        return "# Keeper 评测报告\n\n（无实验记录）\n"
    suite = runs[0].suite
    lines: list[str] = [
        f"# Keeper v1.1.0 评测报告 · `{suite}`",
        "",
        "## 1. 横评配置与核心指标矩阵",
        "",
    ]

    metric_keys: list[str] = []
    preferred_order = [
        "pass_at_1",
        "pass_at_k",
        "pass_pow_k",
        "recall_at_1",
        "recall_at_3",
        "recall_at_5",
        "mrr",
        "utility",
        "f1",
        "precision",
        "recall",
        "false_alarm_rate",
        "taboo_violation_rate",
        "dual_evidence_rate",
        "avg_latency_ms",
        "estimated_cost_cny",
        "gate_passed",
    ]
    present = {k for r in runs for k in r.summary_metrics}
    for k in preferred_order:
        if k in present:
            metric_keys.append(k)
    for k in sorted(present):
        if k not in metric_keys and not isinstance(
            runs[0].summary_metrics.get(k), (dict, list)
        ):
            metric_keys.append(k)

    header = ["实验标签", "模型/模式", "Rerank", "PersonaTags", *metric_keys]
    lines.append("| " + " | ".join(header) + " |")
    lines.append("| " + " | ".join("---" for _ in header) + " |")
    for r in runs:
        cfg = r.config
        mode_desc = f"{cfg.llm_model} / {cfg.embedding_mode}"
        rr_desc = cfg.rerank_model or ("on" if cfg.rerank_enabled else "off")
        pt_desc = "on" if cfg.persona_tags_enabled else "off"
        vals = [_fmt_metric(k, r.summary_metrics.get(k, "-")) for k in metric_keys]
        lines.append("| " + " | ".join([r.label, mode_desc, rr_desc, pt_desc, *vals]) + " |")

    notes = [f"- `{r.label}`: {note}" for r in runs for note in r.degraded_notes]
    if notes:
        lines.extend(["", "## 2. 环境降级与预算说明", "", *notes])

    if diff is not None:
        lines.extend(
            [
                "",
                f"## 3. 四象限 Diff：`{diff.baseline_label}` → `{diff.candidate_label}`",
                "",
                (
                    f"- `improved`: **{diff.counts['improved']}** · "
                    f"`regression`: **{diff.counts['regression']}** · "
                    f"`both_pass`: **{diff.counts['both_pass']}** · "
                    f"`both_fail`: **{diff.counts['both_fail']}**"
                ),
                "",
            ]
        )
        changed = [e for e in diff.entries if e.quadrant in {"regression", "improved"}]
        if changed:
            lines.append("| 用例 | 象限 | 标题 | 基线 | 候选 | 备注 |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for e in changed:
                lines.append(
                    f"| `{e.case_code}` | `{e.quadrant}` | {e.title} | "
                    f"{'✅' if e.baseline_passed else '❌'} | "
                    f"{'✅' if e.candidate_passed else '❌'} | {e.note} |"
                )
    return "\n".join(lines) + "\n"


def export_csv(
    runs: Sequence[EvalRunReport],
    *,
    diff: DiffReport | None = None,
) -> str:
    """导出防公式注入的 UTF-8 CSV（所有字段均过 `sanitize_csv_cell`）。"""
    buf = io.StringIO()
    writer = csv.writer(buf)
    if diff is not None:
        writer.writerow(
            [
                "case_code",
                "title",
                "quadrant",
                "baseline_passed",
                "candidate_passed",
                "baseline_pass_pow_k",
                "candidate_pass_pow_k",
                "baseline_latency_ms",
                "candidate_latency_ms",
                "note",
            ]
        )
        for e in diff.entries:
            writer.writerow(
                [
                    sanitize_csv_cell(x)
                    for x in [
                        e.case_code,
                        e.title,
                        e.quadrant,
                        e.baseline_passed,
                        e.candidate_passed,
                        e.baseline_pass_pow_k,
                        e.candidate_pass_pow_k,
                        e.baseline_latency_ms,
                        e.candidate_latency_ms,
                        e.note,
                    ]
                ]
            )
    else:
        writer.writerow(
            [
                "run_label",
                "suite",
                "case_code",
                "title",
                "passed",
                "veto_triggered",
                "pass_at_k",
                "pass_pow_k",
                "avg_latency_ms",
                "avg_judge_score",
            ]
        )
        for r in runs:
            for cr in r.case_results:
                writer.writerow(
                    [
                        sanitize_csv_cell(x)
                        for x in [
                            r.label,
                            r.suite,
                            cr.case_code,
                            cr.title,
                            cr.passed,
                            cr.veto_triggered,
                            cr.pass_at_k,
                            cr.pass_pow_k,
                            cr.avg_latency_ms,
                            cr.avg_judge_score,
                        ]
                    ]
                )
    return buf.getvalue()


def export_chart_json(
    runs: Sequence[EvalRunReport],
    *,
    diff: DiffReport | None = None,
) -> str:
    """导出前端可直接渲染的图表 JSON（含 series、radar/bar 矩阵与四象限 Diff）。"""
    suite = runs[0].suite if runs else ""
    series = [
        {
            "run_key": r.run_key,
            "label": r.label,
            "gate_passed": r.gate_passed,
            "config": r.config.to_dict(label=r.label),
            "metrics": r.summary_metrics,
            "degraded_notes": r.degraded_notes,
        }
        for r in runs
    ]
    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "suite": suite,
        "runs": series,
        "diff": diff.to_dict() if diff is not None else None,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)
