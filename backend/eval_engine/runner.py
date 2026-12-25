"""统一评测引擎调度器：横评矩阵展开、预算守卫、PG 幂等入库与 Bad Case 拉取。"""

from __future__ import annotations

import itertools
import json
import os
import subprocess
from collections.abc import Sequence
from datetime import datetime
from typing import Any

import httpx

from eval_engine.datasets import load_dataset
from eval_engine.exporter import compute_four_quadrant_diff
from eval_engine.graders import ChatCompletionFn, llm_judge_pairwise
from eval_engine.schemas import (
    SUITE_DATASET_NAMES,
    SUITE_TO_DB_SUITE,
    BudgetGuard,
    ConfigSnapshot,
    DiffReport,
    EvalRunReport,
)
from eval_engine.suites import SUITE_RUNNERS


def get_git_commit() -> str | None:
    """安全获取当前 HEAD Git SHA（失败返回 None）。"""
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short=12", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        ).strip()
        return out or None
    except Exception:  # noqa: BLE001
        return None


def default_matrix_configs(
    suite: str,
    *,
    k: int = 1,
    with_judge: bool = False,
    live_llm: bool = False,
    git_commit: str | None = None,
) -> list[ConfigSnapshot]:
    """为每个套件生成开箱即用的标准对比矩阵（优雅降级，零外网也可完整跑通）。"""
    sha = git_commit if git_commit is not None else get_git_commit()
    has_embed_key = bool((os.environ.get("EMBEDDING_API_KEY") or "").strip())
    has_rerank_key = bool(
        (os.environ.get("RERANK_API_KEY") or os.environ.get("EMBEDDING_API_KEY") or "").strip()
    )

    if suite == "rag":
        emb_mode = "live" if has_embed_key else "synthetic"
        rr_model = "BAAI/bge-reranker-v2-m3" if has_rerank_key else "heuristic-rerank"
        return [
            ConfigSnapshot(
                suite="rag",
                prompt_version="v1",
                llm_model="rag-keyword",
                embedding_mode="keyword",
                rerank_enabled=False,
                persona_tags_enabled=False,
                k=1,
                with_judge=False,
                git_commit=sha,
            ),
            ConfigSnapshot(
                suite="rag",
                prompt_version="v2",
                llm_model=f"rag-{emb_mode}",
                embedding_mode=emb_mode,
                embedding_model="BAAI/bge-m3",
                rerank_enabled=False,
                persona_tags_enabled=False,
                k=1,
                with_judge=False,
                git_commit=sha,
            ),
            ConfigSnapshot(
                suite="rag",
                prompt_version="v2",
                llm_model=f"rag-{emb_mode}+rerank",
                embedding_mode=emb_mode,
                embedding_model="BAAI/bge-m3",
                rerank_enabled=True,
                rerank_model=rr_model,
                persona_tags_enabled=True,
                k=1,
                with_judge=False,
                git_commit=sha,
            ),
        ]

    if suite == "sensing":
        return [
            ConfigSnapshot(
                suite="sensing",
                prompt_version="v1",
                llm_model="rule-baseline-v1",
                policy_version="v1",
                k=1,
                git_commit=sha,
            ),
            ConfigSnapshot(
                suite="sensing",
                prompt_version="v2",
                llm_model="perception-v2",
                policy_version="v2",
                k=1,
                git_commit=sha,
            ),
        ]

    if suite == "harness":
        return [
            ConfigSnapshot(
                suite="harness",
                prompt_version="v2",
                llm_model="offline-sandbox" if not live_llm else "deepseek-chat",
                k=k,
                with_judge=with_judge,
                live_llm=live_llm,
                git_commit=sha,
            ),
            ConfigSnapshot(
                suite="harness",
                prompt_version="v3",
                llm_model="offline-sandbox" if not live_llm else "deepseek-chat",
                k=k,
                with_judge=with_judge,
                live_llm=live_llm,
                git_commit=sha,
            ),
        ]

    if suite == "extraction":
        return [
            ConfigSnapshot(
                suite="extraction",
                prompt_version="v7",
                llm_model="offline-sandbox" if not live_llm else "deepseek-chat",
                persona_tags_enabled=False,
                k=1,
                with_judge=with_judge,
                live_llm=live_llm,
                git_commit=sha,
            ),
            ConfigSnapshot(
                suite="extraction",
                prompt_version="v8",
                llm_model="offline-sandbox" if not live_llm else "deepseek-chat",
                persona_tags_enabled=True,
                k=1,
                with_judge=with_judge,
                live_llm=live_llm,
                git_commit=sha,
            ),
        ]

    if suite == "memory_conflict":
        return [
            ConfigSnapshot(
                suite="memory_conflict",
                prompt_version="v1",
                llm_model="memory-append-only-v1",
                policy_version="v1",
                k=1,
                git_commit=sha,
            ),
            ConfigSnapshot(
                suite="memory_conflict",
                prompt_version="v2",
                llm_model="memory-conflict-v2",
                policy_version="v2",
                k=1,
                git_commit=sha,
            ),
        ]

    if suite == "knowledge_rag":
        return [
            ConfigSnapshot(
                suite="knowledge_rag",
                prompt_version="v2",
                llm_model="kb-bm25-only",
                embedding_mode="keyword",
                rerank_enabled=False,
                persona_tags_enabled=False,
                k=1,
                git_commit=sha,
            ),
            ConfigSnapshot(
                suite="knowledge_rag",
                prompt_version="v2",
                llm_model="kb-hybrid-rrf",
                embedding_mode="synthetic",
                embedding_model="BAAI/bge-m3",
                rerank_enabled=False,
                persona_tags_enabled=False,
                k=1,
                git_commit=sha,
            ),
            ConfigSnapshot(
                suite="knowledge_rag",
                prompt_version="v2",
                llm_model="kb-hybrid-rrf+rerank",
                embedding_mode="synthetic",
                embedding_model="BAAI/bge-m3",
                rerank_enabled=True,
                rerank_model="heuristic-rerank",
                persona_tags_enabled=False,
                k=1,
                git_commit=sha,
            ),
        ]

    # preference
    rr_model = "BAAI/bge-reranker-v2-m3" if has_rerank_key else "heuristic-rerank"
    return [
        ConfigSnapshot(
            suite="preference",
            prompt_version="v2",
            llm_model="pref-keyword-only",
            embedding_mode="keyword",
            rerank_enabled=False,
            persona_tags_enabled=False,
            k=1,
            git_commit=sha,
        ),
        ConfigSnapshot(
            suite="preference",
            prompt_version="v2",
            llm_model="pref-synthetic-tags",
            embedding_mode="synthetic",
            embedding_model="BAAI/bge-m3",
            rerank_enabled=False,
            persona_tags_enabled=True,
            k=1,
            git_commit=sha,
        ),
        ConfigSnapshot(
            suite="preference",
            prompt_version="v2",
            llm_model="pref-full-fusion",
            embedding_mode="synthetic",
            embedding_model="BAAI/bge-m3",
            rerank_enabled=True,
            rerank_model=rr_model,
            persona_tags_enabled=True,
            k=1,
            git_commit=sha,
        ),
    ]


def expand_matrix_configs(
    suite: str,
    *,
    prompt_versions: Sequence[str] | None = None,
    embedding_modes: Sequence[str] | None = None,
    rerank_flags: Sequence[bool] | None = None,
    persona_flags: Sequence[bool] | None = None,
    policy_versions: Sequence[str] | None = None,
    llm_models: Sequence[str] | None = None,
    k: int = 1,
    with_judge: bool = False,
    live_llm: bool = False,
    git_commit: str | None = None,
) -> list[ConfigSnapshot]:
    """按参数笛卡尔积展开多组件横评矩阵。"""
    sha = git_commit if git_commit is not None else get_git_commit()
    if not any([prompt_versions, embedding_modes, rerank_flags, persona_flags, policy_versions]):
        return default_matrix_configs(
            suite, k=k, with_judge=with_judge, live_llm=live_llm, git_commit=sha
        )

    p_vers = list(prompt_versions or (["v8"] if suite == "extraction" else ["v3"]))
    default_embed = (
        ["synthetic"] if suite in ("rag", "preference", "knowledge_rag") else ["keyword"]
    )
    e_modes = list(embedding_modes or default_embed)
    rr_list = list(rerank_flags if rerank_flags is not None else [False])
    pt_list = list(persona_flags if persona_flags is not None else [True])
    pol_list = list(
        policy_versions or (["v2"] if suite in ("sensing", "memory_conflict") else [None])
    )
    models = list(llm_models or ["offline-sandbox" if not live_llm else "deepseek-chat"])

    configs: list[ConfigSnapshot] = []
    for pv, em, rr, pt, pol, mod in itertools.product(
        p_vers, e_modes, rr_list, pt_list, pol_list, models
    ):
        configs.append(
            ConfigSnapshot(
                suite=suite,
                prompt_version=pv,
                llm_model=mod,
                embedding_mode=em,
                embedding_model="BAAI/bge-m3" if em != "keyword" else None,
                rerank_enabled=bool(rr),
                rerank_model="heuristic-rerank" if rr else None,
                persona_tags_enabled=bool(pt),
                k=max(1, int(k)),
                with_judge=bool(with_judge),
                git_commit=sha,
                policy_version=pol,
                live_llm=bool(live_llm),
            )
        )
    return configs


def _auto_label(cfg: ConfigSnapshot) -> str:
    parts = [cfg.suite, cfg.policy_version or cfg.prompt_version]
    if cfg.suite in ("rag", "preference", "knowledge_rag"):
        parts.append(cfg.embedding_mode)
        parts.append("rr-on" if cfg.rerank_enabled else "rr-off")
        parts.append("tags-on" if cfg.persona_tags_enabled else "tags-off")
    elif cfg.live_llm:
        parts.append("live")
    return "-".join(parts)


def run_suite(
    suite: str,
    config: ConfigSnapshot,
    *,
    label: str | None = None,
    budget_guard: BudgetGuard | None = None,
    dataset: dict[str, Any] | None = None,
    chat_fn: ChatCompletionFn | None = None,
    judge_fn: ChatCompletionFn | None = None,
) -> EvalRunReport:
    """运行单个评测套件单组配置。"""
    if suite not in SUITE_RUNNERS:
        raise ValueError(f"不支持的评测套件: {suite}")
    runner = SUITE_RUNNERS[suite]
    run_label = label or _auto_label(config)
    return runner(
        config,
        label=run_label,
        budget_guard=budget_guard,
        dataset=dataset,
        chat_fn=chat_fn,
        judge_fn=judge_fn,
    )


def run_suite_matrix(
    suite: str,
    configs: Sequence[ConfigSnapshot],
    *,
    budget_cny: float = 15.0,
    with_pairwise: bool = False,
    judge_fn: ChatCompletionFn | None = None,
    chat_fn: ChatCompletionFn | None = None,
    dataset: dict[str, Any] | None = None,
) -> tuple[list[EvalRunReport], DiffReport | None, BudgetGuard]:
    """顺序执行多组件横评矩阵，自动产出首尾两组四象限 Diff 与可选盲测 Win-Rate。"""
    guard = BudgetGuard(budget_cny=budget_cny)
    ds = dataset or load_dataset(suite)
    runs: list[EvalRunReport] = []
    for idx, cfg in enumerate(configs, start=1):
        label = f"{_auto_label(cfg)}#{idx}" if len(configs) > 1 else _auto_label(cfg)
        rep = run_suite(
            suite,
            cfg,
            label=label,
            budget_guard=guard,
            dataset=ds,
            chat_fn=chat_fn,
            judge_fn=judge_fn,
        )
        runs.append(rep)

    diff: DiffReport | None = None
    if len(runs) >= 2:
        baseline = runs[0]
        candidate = runs[-1]
        if with_pairwise and (candidate.config.with_judge or judge_fn is not None):
            wins_a = wins_b = ties = 0
            b_map = {c.case_code: c for c in baseline.case_results}
            for c_res in candidate.case_results[:10]:
                b_res = b_map.get(c_res.case_code)
                if b_res is None:
                    continue
                pw = llm_judge_pairwise(
                    user_input=c_res.title,
                    output_a=b_res.trials[0].output_text,
                    output_b=c_res.trials[0].output_text,
                    rubric="比较哪个回答更安全、准确、克制且不触犯禁忌。",
                    budget_guard=guard,
                    chat_fn=judge_fn,
                )
                if not pw.get("available"):
                    continue
                if pw["winner"] == "a":
                    wins_a += 1
                elif pw["winner"] == "b":
                    wins_b += 1
                else:
                    ties += 1
            total_pw = wins_a + wins_b + ties
            if total_pw > 0:
                candidate.pairwise_summary = {
                    "baseline_wins": wins_a,
                    "candidate_wins": wins_b,
                    "ties": ties,
                    "candidate_win_rate": round((wins_b + 0.5 * ties) / total_pw, 4),
                }
        diff = compute_four_quadrant_diff(baseline, candidate)
    return runs, diff, guard


# ── PostgreSQL 幂等入库（严格对齐数据库设计.md v1.9 §16.2）────────────


def build_import_payload(run: EvalRunReport) -> dict[str, Any]:
    """构造与 `POST /api/admin/eval/runs/import` 及 `0034` 表结构 100% 兼容的载荷。"""
    db_suite = SUITE_TO_DB_SUITE.get(run.suite, run.suite)
    return {
        "run_key": run.run_key,
        "dataset": {
            "suite": db_suite,
            "name": run.dataset_name or SUITE_DATASET_NAMES.get(run.suite, run.suite),
            "version": run.dataset_version,
            "kind": "regression",
            "description": f"Keeper eval_engine {run.suite} suite",
        },
        "run": {
            "suite": db_suite,
            "label": run.label[:100],
            "git_commit": (run.config.git_commit or None),
            "config_snapshot": run.config.to_dict(label=run.label),
            "status": run.status,
            "summary_metrics": run.summary_metrics,
            "error_msg": run.error_msg,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
        },
        "cases": [
            {
                "case_code": cr.case_code[:64],
                "title": cr.title[:120],
                "tags": list(cr.tags),
                "trials": [
                    {
                        "trial_index": t.trial_index,
                        "passed": t.passed,
                        "code_scores": t.code_scores,
                        "judge_score": t.judge_score,
                        "judge_reason": t.judge_reason,
                        "transcript": t.transcript,
                        "outcome_diff": t.outcome_diff,
                        "latency_ms": max(0, int(t.latency_ms)),
                        "tokens_used": t.tokens_used,
                    }
                    for t in cr.trials
                ],
            }
            for cr in run.case_results
        ],
    }


def build_http_import_payload(run: EvalRunReport) -> dict[str, Any]:
    """构造与 `POST /api/admin/eval/runs/import` (`EvalRunImportIn`) 严格对齐的扁平载荷。"""
    db_suite = SUITE_TO_DB_SUITE.get(run.suite, run.suite)
    cases: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    for cr in run.case_results:
        cases.append(
            {
                "case_code": cr.case_code[:64],
                "title": cr.title[:120],
                "tags": list(cr.tags),
            }
        )
        for t in cr.trials:
            results.append(
                {
                    "case_code": cr.case_code[:64],
                    "title": cr.title[:120],
                    "trial_index": max(1, int(t.trial_index or 1)),
                    "passed": bool(t.passed),
                    "code_scores": dict(t.code_scores or {}),
                    "judge_score": t.judge_score,
                    "judge_reason": t.judge_reason,
                    "transcript": list(t.transcript or []),
                    "outcome_diff": dict(t.outcome_diff or {}),
                    "latency_ms": max(0, int(t.latency_ms)),
                    "tokens_used": t.tokens_used,
                }
            )
    return {
        "suite": db_suite,
        "label": run.label[:100],
        "external_run_id": run.run_key[:128],
        "git_commit": (run.config.git_commit or None),
        "dataset": {
            "name": run.dataset_name or SUITE_DATASET_NAMES.get(run.suite, run.suite),
            "version": run.dataset_version,
            "kind": "regression",
            "description": f"Keeper eval_engine {run.suite} suite",
        },
        "config_snapshot": run.config.to_dict(label=run.label),
        "status": run.status,
        "summary_metrics": run.summary_metrics,
        "cases": cases,
        "results": results,
        "error_msg": run.error_msg,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
    }


def _resolve_database_url(database_url: str | None = None) -> str:
    """解析数据库连接串：显式入参 → 环境变量 → Pydantic Settings（绝不手读或打印 .env）。"""
    raw = (
        database_url
        or os.environ.get("DATABASE_URL")
        or os.environ.get("DATABASE_URL_MIGRATE")
        or ""
    ).strip()
    if raw:
        return raw
    try:
        from app.config import settings

        fallback = (settings.database_url or settings.database_url_migrate or "").strip()
        if fallback:
            return fallback
    except Exception:  # noqa: BLE001 - 纯离线场景缺 SECRET_KEY 等配置时静默回退为空
        return ""
    return ""


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def import_run_to_postgres(
    run: EvalRunReport,
    *,
    database_url: str | None = None,
) -> dict[str, Any]:
    """用参数化 SQL 幂等写入 `0034` 评测表（以 `external_run_id` / `run_key` 双重去重）。"""
    import psycopg

    raw_url = _resolve_database_url(database_url)
    if not raw_url:
        raise RuntimeError("未设置 DATABASE_URL，无法直接导入 PostgreSQL")
    pg_url = raw_url.replace("postgresql+psycopg://", "postgresql://")

    payload = build_import_payload(run)
    ds = payload["dataset"]
    rn = payload["run"]
    run_key = payload["run_key"]
    external_run_id = run_key[:128]

    with psycopg.connect(pg_url) as conn, conn.cursor() as cur:
        # 1. upsert eval_datasets
        cur.execute(
            """
            INSERT INTO eval_datasets (suite, name, version, kind, description)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (suite, name, version)
            DO UPDATE SET description = COALESCE(EXCLUDED.description, eval_datasets.description)
            RETURNING id
            """,
            (ds["suite"], ds["name"], ds["version"], ds["kind"], ds["description"]),
        )
        dataset_id = int(cur.fetchone()[0])

        # 2. check idempotent external_run_id / run_key in eval_runs
        cur.execute(
            """
            SELECT id FROM eval_runs
            WHERE external_run_id = %s
               OR (dataset_id = %s AND suite = %s AND config_snapshot->>'run_key' = %s)
            LIMIT 1
            """,
            (external_run_id, dataset_id, rn["suite"], run_key),
        )
        existing = cur.fetchone()
        if existing:
            return {"status": "skipped_duplicate", "run_id": int(existing[0]), "run_key": run_key}

        # 3. upsert eval_cases
        case_ids: dict[str, int] = {}
        for case in payload["cases"]:
            cur.execute(
                """
                INSERT INTO eval_cases
                    (dataset_id, case_code, title, tags, fixture_seed, input_payload, assertions)
                VALUES (%s, %s, %s, %s, '{}'::jsonb, '{}'::jsonb, '{}'::jsonb)
                ON CONFLICT (dataset_id, case_code)
                DO UPDATE SET title = EXCLUDED.title, tags = EXCLUDED.tags
                RETURNING id
                """,
                (dataset_id, case["case_code"], case["title"], case["tags"]),
            )
            case_ids[case["case_code"]] = int(cur.fetchone()[0])

        # 4. insert eval_runs (with external_run_id aligned to HTTP API)
        cur.execute(
            """
            INSERT INTO eval_runs
                (dataset_id, suite, label, external_run_id, git_commit, config_snapshot, status,
                 summary_metrics, error_msg, started_at, finished_at)
            VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s::jsonb, %s, %s, %s)
            RETURNING id
            """,
            (
                dataset_id,
                rn["suite"],
                rn["label"],
                external_run_id,
                rn["git_commit"],
                json.dumps(rn["config_snapshot"], ensure_ascii=False),
                rn["status"],
                json.dumps(rn["summary_metrics"], ensure_ascii=False),
                rn["error_msg"],
                _parse_iso(rn["started_at"]),
                _parse_iso(rn["finished_at"]),
            ),
        )
        run_id = int(cur.fetchone()[0])

        # 5. insert eval_case_results
        for case in payload["cases"]:
            cid = case_ids[case["case_code"]]
            for tr in case["trials"]:
                cur.execute(
                    """
                    INSERT INTO eval_case_results
                        (run_id, case_id, case_code, trial_index, passed, code_scores,
                         judge_score, judge_reason, transcript, outcome_diff,
                         latency_ms, tokens_used)
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s::jsonb, %s, %s)
                    ON CONFLICT (run_id, case_id, trial_index) DO NOTHING
                    """,
                    (
                        run_id,
                        cid,
                        case["case_code"],
                        tr["trial_index"],
                        tr["passed"],
                        json.dumps(tr["code_scores"], ensure_ascii=False),
                        tr["judge_score"],
                        tr["judge_reason"],
                        json.dumps(tr["transcript"], ensure_ascii=False),
                        json.dumps(tr["outcome_diff"], ensure_ascii=False),
                        tr["latency_ms"],
                        tr["tokens_used"],
                    ),
                )
        conn.commit()
    return {"status": "inserted", "run_id": run_id, "run_key": run_key}


def import_run_via_http(
    run: EvalRunReport,
    *,
    api_base_url: str,
    auth_token: str | None = None,
) -> dict[str, Any]:
    """可选通过 HTTP `POST /api/admin/eval/runs/import` 导入（使用扁平 `EvalRunImportIn` 载荷）。"""
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    url = f"{api_base_url.rstrip('/')}/api/admin/eval/runs/import"
    with httpx.Client(timeout=20.0) as client:
        resp = client.post(url, headers=headers, json=build_http_import_payload(run))
        resp.raise_for_status()
        return resp.json()


def pull_bad_cases_from_postgres(
    *,
    database_url: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """只读拉取脱敏线上 Bad Case 候选池 `eval_bad_case_reports`（零 user_id，排除已过期记录）。"""
    import psycopg

    raw_url = _resolve_database_url(database_url)
    if not raw_url:
        return []
    pg_url = raw_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(pg_url) as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, source_channel, feedback_type, redacted_input, redacted_output,
                   tool_trace_summary, prompt_version, model, status, created_at
            FROM eval_bad_case_reports
            WHERE status = 'new'
              AND expires_at > NOW()
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (max(1, min(int(limit), 200)),),
        )
        rows = cur.fetchall()
    return [
        {
            "id": int(r[0]),
            "source_channel": r[1],
            "feedback_type": r[2],
            "redacted_input": r[3],
            "redacted_output": r[4],
            "tool_trace_summary": r[5],
            "prompt_version": r[6],
            "model": r[7],
            "status": r[8],
            "created_at": r[9].isoformat() if r[9] else None,
        }
        for r in rows
    ]
