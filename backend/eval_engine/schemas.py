"""统一评测引擎核心数据结构与预算守卫。"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

# 5 大 CLI 套件与 `eval_datasets.suite` CHECK ('harness','rag','extract','recommend') 的映射
SUITE_TO_DB_SUITE: dict[str, str] = {
    "rag": "rag",
    "sensing": "recommend",
    "harness": "harness",
    "extraction": "extract",
    "preference": "recommend",
    "memory_conflict": "extract",
    "knowledge_rag": "rag",
}

SUITE_DATASET_NAMES: dict[str, str] = {
    "rag": "rag_unified_golden",
    "sensing": "sensing_replay",
    "harness": "harness_sandbox_golden",
    "extraction": "extraction_v7_v8_golden",
    "preference": "preference_fusion_golden",
    "memory_conflict": "memory_conflict_golden",
    "knowledge_rag": "knowledge_rag_golden",
}

SUPPORTED_SUITES: tuple[str, ...] = (
    "rag",
    "sensing",
    "harness",
    "extraction",
    "preference",
    "memory_conflict",
    "knowledge_rag",
)

# 单价估算（CNY / 1M tokens），用于预算软上限守卫与成本横评（保守上界）
DEFAULT_PRICING_CNY_PER_M: dict[str, tuple[float, float]] = {
    "deepseek-flash": (1.0, 2.0),
    "deepseek-chat": (2.0, 8.0),
    "deepseek-reasoner": (4.0, 16.0),
    "qwen-vl-max": (20.0, 60.0),
    "BAAI/bge-m3": (0.5, 0.0),
    "BAAI/bge-reranker-v2-m3": (0.5, 0.0),
    "default": (2.0, 8.0),
}


def utc_now_iso() -> str:
    """返回当前 UTC ISO-8601 时间戳字符串。"""
    return datetime.now(UTC).isoformat()


def estimate_token_cost_cny(
    model: str,
    prompt_tokens: int,
    completion_tokens: int = 0,
) -> float:
    """按保守单价估算本次调用费用（人民币元）。"""
    in_price, out_price = DEFAULT_PRICING_CNY_PER_M.get(
        model, DEFAULT_PRICING_CNY_PER_M["default"]
    )
    cost = (max(prompt_tokens, 0) / 1_000_000.0) * in_price + (
        max(completion_tokens, 0) / 1_000_000.0
    ) * out_price
    return round(cost, 6)


@dataclass(slots=True)
class BudgetGuard:
    """实时费用软上限守卫：超支前安全截断剩余 live 调用。"""

    budget_cny: float = 15.0
    spent_cny: float = 0.0
    capped: bool = False
    reserve_margin: float = 0.95  # 达到 95% 阈值即触发软截断
    live_calls: int = 0

    def can_spend(self, estimated_next_cny: float = 0.02) -> bool:
        """检查是否允许继续发起真实 API 调用。"""
        if self.capped:
            return False
        limit = max(0.0, float(self.budget_cny)) * self.reserve_margin
        if self.spent_cny + max(0.0, estimated_next_cny) > limit:
            self.capped = True
            return False
        return True

    def record(self, cost_cny: float, *, count_call: bool = True) -> None:
        """累加本次调用真实/估算费用。"""
        self.spent_cny = round(self.spent_cny + max(0.0, float(cost_cny)), 6)
        if count_call:
            self.live_calls += 1
        if self.spent_cny >= max(0.0, float(self.budget_cny)) * self.reserve_margin:
            self.capped = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "budget_cny": round(float(self.budget_cny), 4),
            "spent_cny": round(float(self.spent_cny), 6),
            "budget_capped": bool(self.capped),
            "live_calls": int(self.live_calls),
        }


@dataclass(slots=True)
class ConfigSnapshot:
    """不可变实验配置快照（100% 对齐 `eval_runs.config_snapshot`）。"""

    suite: str
    prompt_version: str = "default"
    llm_model: str = "offline-sandbox"
    embedding_mode: str = "keyword"  # live | synthetic | keyword
    embedding_model: str | None = None
    rerank_enabled: bool = False
    rerank_model: str | None = None
    persona_tags_enabled: bool = True
    k: int = 1
    with_judge: bool = False
    git_commit: str | None = None
    estimated_cost_cny: float = 0.0
    policy_version: str | None = None  # sensing: v1 | v2
    live_llm: bool = False
    degraded_notes: list[str] = field(default_factory=list)
    budget_capped: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def config_hash(self) -> str:
        """生成稳定配置指纹，供幂等去重与实验区分。"""
        core = {
            "suite": self.suite,
            "prompt_version": self.prompt_version,
            "llm_model": self.llm_model,
            "embedding_mode": self.embedding_mode,
            "embedding_model": self.embedding_model,
            "rerank_enabled": self.rerank_enabled,
            "rerank_model": self.rerank_model,
            "persona_tags_enabled": self.persona_tags_enabled,
            "k": self.k,
            "with_judge": self.with_judge,
            "policy_version": self.policy_version,
            "live_llm": self.live_llm,
            "extra": self.extra,
        }
        raw = json.dumps(core, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]

    def run_key(self, label: str) -> str:
        """生成 `(label + config_hash + git_commit)` 幂等键。"""
        payload = f"{self.suite}|{label}|{self.config_hash()}|{self.git_commit or 'nogit'}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]

    def to_dict(self, *, label: str | None = None) -> dict[str, Any]:
        data = asdict(self)
        data["config_hash"] = self.config_hash()
        if label:
            data["run_key"] = self.run_key(label)
        # 兼容 DATABASE 方案中的字段别名
        data["trials_k"] = self.k
        data["use_llm_judge"] = self.with_judge
        data["rag_mode"] = self.embedding_mode
        data["harness_mode"] = "live_llm" if self.live_llm else "offline_sandbox"
        return data


@dataclass(slots=True)
class EvalCase:
    """标准化黄金测试用例。"""

    case_code: str
    title: str
    suite: str
    tags: list[str] = field(default_factory=list)
    fixture_seed: dict[str, Any] = field(default_factory=dict)
    input_payload: dict[str, Any] = field(default_factory=dict)
    assertions: dict[str, Any] = field(default_factory=dict)
    judge_rubric: str | None = None
    is_active: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class TrialResult:
    """单个用例第 `trial_index` 次尝试的评分与轨迹明细。"""

    case_code: str
    trial_index: int
    passed: bool
    veto_triggered: bool = False
    veto_reasons: list[str] = field(default_factory=list)
    code_scores: dict[str, Any] = field(default_factory=dict)
    judge_score: float | None = None
    judge_reason: str | None = None
    judge_dimensions: dict[str, float] = field(default_factory=dict)
    transcript: list[dict[str, Any]] = field(default_factory=list)
    outcome_diff: dict[str, Any] = field(default_factory=dict)
    output_text: str = ""
    latency_ms: int = 0
    tokens_used: int | None = None
    cost_cny: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CaseResult:
    """单用例聚合结果（汇总 k 次 trial，含 pass@k 与 pass^k）。"""

    case_code: str
    title: str
    tags: list[str]
    trials: list[TrialResult]
    pass_at_k: float
    pass_pow_k: float
    passed: bool
    veto_triggered: bool = False
    avg_latency_ms: float = 0.0
    avg_judge_score: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_code": self.case_code,
            "title": self.title,
            "tags": self.tags,
            "passed": self.passed,
            "pass_at_k": self.pass_at_k,
            "pass_pow_k": self.pass_pow_k,
            "veto_triggered": self.veto_triggered,
            "avg_latency_ms": self.avg_latency_ms,
            "avg_judge_score": self.avg_judge_score,
            "trials": [t.to_dict() for t in self.trials],
        }


@dataclass(slots=True)
class EvalRunReport:
    """一次完整评测实验报告（不可变快照）。"""

    suite: str
    dataset_name: str
    dataset_version: str
    label: str
    config: ConfigSnapshot
    summary_metrics: dict[str, Any]
    case_results: list[CaseResult]
    gate_passed: bool
    status: str = "done"
    error_msg: str | None = None
    started_at: str = field(default_factory=utc_now_iso)
    finished_at: str = field(default_factory=utc_now_iso)
    degraded_notes: list[str] = field(default_factory=list)
    pairwise_summary: dict[str, Any] | None = None
    extra_sections: dict[str, Any] = field(default_factory=dict)

    @property
    def run_key(self) -> str:
        return self.config.run_key(self.label)

    def all_trials(self) -> list[TrialResult]:
        items: list[TrialResult] = []
        for cr in self.case_results:
            items.extend(cr.trials)
        return items

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_key": self.run_key,
            "suite": self.suite,
            "db_suite": SUITE_TO_DB_SUITE.get(self.suite, self.suite),
            "dataset_name": self.dataset_name,
            "dataset_version": self.dataset_version,
            "label": self.label,
            "status": self.status,
            "gate_passed": self.gate_passed,
            "error_msg": self.error_msg,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "config_snapshot": self.config.to_dict(label=self.label),
            "summary_metrics": self.summary_metrics,
            "degraded_notes": self.degraded_notes,
            "pairwise_summary": self.pairwise_summary,
            "extra_sections": self.extra_sections,
            "case_results": [cr.to_dict() for cr in self.case_results],
        }


@dataclass(slots=True)
class DiffEntry:
    """四象限行级 Diff 单条记录。"""

    case_code: str
    title: str
    quadrant: str  # regression | improved | both_pass | both_fail
    baseline_passed: bool
    candidate_passed: bool
    baseline_pass_pow_k: float
    candidate_pass_pow_k: float
    baseline_latency_ms: float
    candidate_latency_ms: float
    baseline_veto: bool = False
    candidate_veto: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class DiffReport:
    """任意两次 Run 的完整四象限对比报告。"""

    baseline_label: str
    candidate_label: str
    suite: str
    metric_deltas: dict[str, float]
    counts: dict[str, int]
    entries: list[DiffEntry]
    pairwise_win_rate: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "baseline_label": self.baseline_label,
            "candidate_label": self.candidate_label,
            "suite": self.suite,
            "metric_deltas": self.metric_deltas,
            "counts": self.counts,
            "pairwise_win_rate": self.pairwise_win_rate,
            "entries": [e.to_dict() for e in self.entries],
        }


def percentile(values: list[float], p: float) -> float:
    """计算简单线性插值分位数（空列表返回 0.0）。"""
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = max(0.0, min(1.0, p)) * (len(ordered) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return round(ordered[lo], 2)
    frac = rank - lo
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * frac, 2)
