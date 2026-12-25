"""Keeper v1.1.0 统一评测 CLI（5 大套件 + 横评矩阵 + 双层 Grader + PG 幂等入库 + 导出）。

严禁读取 `.env` 原文或打印任何密钥；仅输出关键环境变量的「已填 / 未填」状态。

示例：
  cd backend && uv run python scripts/run_eval.py --suite all --export-dir /tmp/eval_out
  cd backend && uv run python scripts/run_eval.py --suite rag --embedding-modes keyword,synthetic
  cd backend && uv run python scripts/run_eval.py --suite harness --k 3 --with-judge --budget-cny 5
  cd backend && uv run python scripts/run_eval.py --suite sensing --import-db
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

# 允许直接 `uv run python scripts/run_eval.py`
_BACKEND_DIR = pathlib.Path(__file__).resolve().parents[1]
_REPO_ROOT = _BACKEND_DIR.parent
DEFAULT_LEDGER_PATH = _REPO_ROOT / "docs" / "评测记录" / "AI引擎迭代实验台账.md"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

# 纯离线套件复用 app.services 纯函数时，若进程未设 SECRET_KEY 则注入无害占位符（绝不读 .env）
if not os.environ.get("SECRET_KEY"):
    os.environ["SECRET_KEY"] = "eval-cli-offline-placeholder"

from eval_engine.exporter import export_chart_json, export_csv, export_markdown  # noqa: E402
from eval_engine.graders import judge_config_status  # noqa: E402
from eval_engine.runner import (  # noqa: E402
    expand_matrix_configs,
    import_run_to_postgres,
    import_run_via_http,
    pull_bad_cases_from_postgres,
    run_suite_matrix,
)
from eval_engine.schemas import SUPPORTED_SUITES, EvalRunReport  # noqa: E402

_LEDGER_HEADER = (
    "# Keeper AI 引擎迭代实验台账\n\n"
    "> 本台账由 `backend/scripts/run_eval.py --append-ledger` 自动追加，"
    "记录离线/在线评测实验配置、核心指标与红线门禁结果。\n\n"
    "| 日期 (UTC) | Commit | 套件 | 实验标签 | 配置摘要 | pass@1 | pass^k "
    "| 禁忌违规率 | 关键专项指标 | 费用 (CNY) | 门禁 | 备注 |\n"
    "|---|---|---|---|---|---:|---:|---:|---|---:|:---:|---|\n"
)

_KEY_SUITE_METRICS: tuple[str, ...] = (
    "mrr",
    "recall_at_3",
    "v8_schema_accuracy",
    "f1",
    "utility",
    "dual_evidence_rate",
    "hard_silence_pass_rate",
)


def _md_cell(value: Any) -> str:
    txt = (
        str(value if value is not None else "-")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("`", "")
        .replace("|", "\\|")
        .strip()
    )
    return txt or "-"


def _fmt_ratio(val: Any) -> str:
    if isinstance(val, int | float) and not isinstance(val, bool):
        return f"{float(val) * 100:.1f}%"
    return "-"


def format_ledger_row(
    run: EvalRunReport,
    *,
    note: str = "",
    timestamp: str | None = None,
) -> str:
    """将单次 `EvalRunReport` 格式化为标准化 Markdown 实验台账行。"""
    ts = timestamp or datetime.now(UTC).strftime("%Y-%m-%d %H:%M")
    cfg = run.config
    metrics = run.summary_metrics or {}
    commit = cfg.git_commit or "-"

    cfg_parts = [
        f"prompt={cfg.prompt_version}",
        f"model={cfg.llm_model}",
        f"emb={cfg.embedding_mode}",
        f"rerank={'on(' + (cfg.rerank_model or 'default') + ')' if cfg.rerank_enabled else 'off'}",
        f"tags={'on' if cfg.persona_tags_enabled else 'off'}",
    ]
    if cfg.policy_version:
        cfg_parts.append(f"policy={cfg.policy_version}")
    if cfg.k > 1:
        cfg_parts.append(f"k={cfg.k}")
    cfg_summary = ", ".join(cfg_parts)

    specials: list[str] = []
    for k in _KEY_SUITE_METRICS:
        v = metrics.get(k)
        if isinstance(v, int | float) and not isinstance(v, bool):
            specials.append(f"{k}={float(v):.3f}")
        if len(specials) >= 2:
            break
    special_txt = "; ".join(specials) if specials else "-"

    cost_val = metrics.get("estimated_cost_cny")
    if cost_val is None:
        cost_val = cfg.estimated_cost_cny
    cost_txt = (
        f"¥{float(cost_val):.4f}"
        if isinstance(cost_val, int | float) and not isinstance(cost_val, bool)
        else "¥0.0000"
    )
    gate_txt = "PASS" if run.gate_passed else "VETO/FAIL"
    remark = note.strip() or ("; ".join(run.degraded_notes[:2]) if run.degraded_notes else "-")

    cells = [
        _md_cell(ts),
        f"`{_md_cell(commit)}`",
        f"`{_md_cell(run.suite)}`",
        _md_cell(run.label),
        _md_cell(cfg_summary),
        _fmt_ratio(metrics.get("pass_at_1")),
        _fmt_ratio(metrics.get("pass_pow_k")),
        _fmt_ratio(metrics.get("taboo_violation_rate")),
        _md_cell(special_txt),
        cost_txt,
        gate_txt,
        _md_cell(remark),
    ]
    return "| " + " | ".join(cells) + " |"


def append_runs_to_ledger(
    runs: Sequence[EvalRunReport],
    ledger_path: pathlib.Path = DEFAULT_LEDGER_PATH,
    *,
    note: str = "",
    timestamp: str | None = None,
) -> int:
    """将评测实验行追加到 `docs/评测记录/AI引擎迭代实验台账.md`（不存在时自动初始化表头）。"""
    if not runs:
        return 0
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    rows = [format_ledger_row(r, note=note, timestamp=timestamp) for r in runs]
    needs_header = (not ledger_path.exists()) or (ledger_path.stat().st_size == 0)
    if needs_header:
        ledger_path.write_text(_LEDGER_HEADER + "\n".join(rows) + "\n", encoding="utf-8")
    else:
        with ledger_path.open("rb") as rf:
            rf.seek(-1, 2)
            ends_with_nl = rf.read(1) == b"\n"
        prefix = "" if ends_with_nl else "\n"
        with ledger_path.open("a", encoding="utf-8") as fh:
            fh.write(prefix + "\n".join(rows) + "\n")
    return len(rows)


def _parse_csv(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    items = [item.strip() for item in raw.split(",") if item.strip()]
    return items or None


def _parse_bool_list(raw: str | None) -> list[bool] | None:
    items = _parse_csv(raw)
    if not items:
        return None
    out: list[bool] = []
    for tok in items:
        low = tok.lower()
        if low in ("1", "true", "on", "yes"):
            out.append(True)
        elif low in ("0", "false", "off", "no"):
            out.append(False)
    return out or None


def _env_status_summary() -> dict[str, str]:
    """安全探测关键配置是否已填（复用 Pydantic Settings 回退，绝不打印任何密钥值）。"""
    ds_key = bool(os.environ.get("DEEPSEEK_API_KEY"))
    emb_key = bool(os.environ.get("EMBEDDING_API_KEY"))
    rr_key = bool(os.environ.get("RERANK_API_KEY"))
    db_url = bool(os.environ.get("DATABASE_URL") or os.environ.get("DATABASE_URL_MIGRATE"))
    judge_key = judge_config_status()["api_key"]
    try:
        from app.config import settings

        ds_key = ds_key or bool(
            settings.deepseek_api_key and settings.deepseek_api_key.get_secret_value()
        )
        emb_key = emb_key or bool(
            settings.embedding_api_key and settings.embedding_api_key.get_secret_value()
        )
        rr_key = rr_key or bool(
            settings.rerank_api_key and settings.rerank_api_key.get_secret_value()
        )
        db_url = db_url or bool(settings.database_url or settings.database_url_migrate)
        if judge_key == "未填":
            has_judge = bool(
                settings.eval_judge_api_key and settings.eval_judge_api_key.get_secret_value()
            )
            if has_judge or ds_key:
                judge_key = "已填"
    except Exception:  # noqa: BLE001 - 离线缺必填配置时保持进程环境探测结果
        pass
    return {
        "DEEPSEEK_API_KEY": "已填" if ds_key else "未填",
        "EMBEDDING_API_KEY": "已填" if emb_key else "未填",
        "RERANK_API_KEY": "已填" if rr_key else "未填",
        "EVAL_JUDGE_API_KEY": judge_key,
        "DATABASE_URL": "已填" if db_url else "未填",
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Keeper v1.1.0 统一评测引擎 CLI")
    parser.add_argument(
        "--suite",
        choices=(*SUPPORTED_SUITES, "all"),
        default="all",
        help="要运行的评测套件（默认 all 跑全部 5 套件）",
    )
    parser.add_argument("--prompt-versions", default=None, help="逗号分隔，如 v7,v8 或 v2,v3")
    parser.add_argument(
        "--embedding-modes", default=None, help="逗号分隔：keyword,synthetic,live"
    )
    parser.add_argument("--rerank", default=None, help="逗号分隔：off,on")
    parser.add_argument("--persona-tags", default=None, help="逗号分隔：off,on")
    parser.add_argument("--policy-versions", default=None, help="sensing 策略版本：v1,v2")
    parser.add_argument("--llm-models", default=None, help="模型列表，如 deepseek-chat")
    parser.add_argument("--k", type=int, choices=(1, 3), default=1, help="pass@k / pass^k 试验次数")
    parser.add_argument("--with-judge", action="store_true", help="启用 Layer 2 LLM-as-a-Judge")
    parser.add_argument(
        "--with-pairwise", action="store_true", help="启用位置交换盲测 Pairwise Win-Rate"
    )
    parser.add_argument("--live-llm", action="store_true", help="对 harness/extraction 实调 LLM")
    parser.add_argument(
        "--budget-cny", type=float, default=15.0, help="单次命令费用软上限（默认 15.0 元）"
    )
    parser.add_argument("--import-db", action="store_true", help="幂等写入 PostgreSQL 0034 评测表")
    parser.add_argument("--import-http", default=None, help="可选通过 HTTP API 导入 Base URL")
    parser.add_argument(
        "--pull-bad-cases",
        action="store_true",
        help="拉取 eval_bad_case_reports 脱敏候选池摘要",
    )
    parser.add_argument(
        "--export-dir", type=pathlib.Path, default=None, help="导出 MD / CSV / Chart JSON 目录"
    )
    parser.add_argument(
        "--append-ledger",
        action="store_true",
        help="将本次评测结果追加写入 docs/评测记录/AI引擎迭代实验台账.md",
    )
    parser.add_argument(
        "--ledger-path",
        type=pathlib.Path,
        default=DEFAULT_LEDGER_PATH,
        help="实验台账 Markdown 文件路径（默认 docs/评测记录/AI引擎迭代实验台账.md）",
    )
    parser.add_argument(
        "--ledger-note",
        default="",
        help="可选：写入实验台账备注列的简短说明",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    status = _env_status_summary()
    print("环境状态（仅脱敏状态）:", json.dumps(status, ensure_ascii=False))

    if args.pull_bad_cases:
        cases = pull_bad_cases_from_postgres()
        print(f"已拉取脱敏 Bad Case 候选：{len(cases)} 条")
        if args.export_dir is not None:
            args.export_dir.mkdir(parents=True, exist_ok=True)
            out_file = args.export_dir / "bad_cases_pulled.json"
            out_file.write_text(json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"已导出 Bad Case 候选：{out_file}")

    suites = list(SUPPORTED_SUITES) if args.suite == "all" else [args.suite]
    any_gate_failed = False

    if args.export_dir is not None:
        args.export_dir.mkdir(parents=True, exist_ok=True)

    for suite in suites:
        configs = expand_matrix_configs(
            suite,
            prompt_versions=_parse_csv(args.prompt_versions),
            embedding_modes=_parse_csv(args.embedding_modes),
            rerank_flags=_parse_bool_list(args.rerank),
            persona_flags=_parse_bool_list(args.persona_tags),
            policy_versions=_parse_csv(args.policy_versions),
            llm_models=_parse_csv(args.llm_models),
            k=args.k,
            with_judge=args.with_judge,
            live_llm=args.live_llm,
        )
        runs, diff, guard = run_suite_matrix(
            suite,
            configs,
            budget_cny=args.budget_cny,
            with_pairwise=args.with_pairwise,
        )
        print(f"\n=== 套件: {suite} | 实验组数: {len(runs)} | 预算使用: {guard.to_dict()} ===")
        for r in runs:
            gate = "PASS" if r.gate_passed else "VETO/FAIL"
            print(
                f"  [{gate}] {r.label} | "
                f"pass@1={r.summary_metrics.get('pass_at_1')} | "
                f"pass^{r.config.k}={r.summary_metrics.get('pass_pow_k')} | "
                f"taboo_rate={r.summary_metrics.get('taboo_violation_rate')}"
            )
            if not r.gate_passed:
                any_gate_failed = True
            for note in r.degraded_notes:
                print(f"    ↳ 降级说明: {note}")

        if diff is not None:
            print(
                f"  四象限 Diff ({diff.baseline_label} → {diff.candidate_label}): "
                f"{diff.counts}"
            )

        if args.export_dir is not None:
            md_path = args.export_dir / f"{suite}_report.md"
            csv_path = args.export_dir / f"{suite}_report.csv"
            json_path = args.export_dir / f"{suite}_chart.json"
            md_path.write_text(export_markdown(runs, diff=diff), encoding="utf-8")
            csv_path.write_text(export_csv(runs, diff=diff), encoding="utf-8")
            json_path.write_text(export_chart_json(runs, diff=diff), encoding="utf-8")
            print(f"  导出完成: {md_path.name}, {csv_path.name}, {json_path.name}")

        if args.import_db:
            for r in runs:
                res: dict[str, Any] = import_run_to_postgres(r)
                print(f"  DB 导入 [{r.label}]: {res}")
        elif args.import_http:
            token = os.environ.get("EVAL_API_TOKEN")
            for r in runs:
                res = import_run_via_http(r, api_base_url=args.import_http, auth_token=token)
                print(f"  HTTP 导入 [{r.label}]: {res.get('data', res)}")

        if args.append_ledger:
            appended = append_runs_to_ledger(
                runs,
                ledger_path=args.ledger_path,
                note=args.ledger_note,
            )
            print(f"  台账已追加 {appended} 行 → {args.ledger_path}")

    return 1 if any_gate_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
