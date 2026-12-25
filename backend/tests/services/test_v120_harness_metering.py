"""Keeper v1.2.0 单测：Harness 2.0、实时计量与离线回放。"""

from __future__ import annotations

import json
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.core.errors import AppError, ErrorCode
from app.services.harness_v2 import (
    CORE_PREFIX_TOOLS,
    DEFAULT_KEEPER_TOOL_CATALOG,
    route_model_tier,
    select_dynamic_tools,
    summarize_routing_savings,
    verify_draft_reply,
)
from app.services.metering import (
    QuotaConfigSnapshot,
    SlidingWindowUsage,
    check_quota_gate,
    evaluate_quota_status,
    get_window_usage,
    record_usage,
)

# 允许单测直接导入 scripts/replay_agent_runs.py
_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import replay_agent_runs  # noqa: E402, I001

# ── Duck-typed fake ORM & AsyncSession（零真实 DB 依赖，验证 RLS 无 where user_id 路径） ──


class _ColumnExpr:
    def __init__(self, name: str) -> None:
        self.name = name

    def __ge__(self, other: Any) -> tuple[str, str, Any]:
        return (self.name, ">=", other)


@dataclass
class _FakeQuotaRow:
    user_id: int
    daily_token_limit: int = 10_000
    monthly_token_limit: int = 100_000
    daily_vision_limit: int = 10
    monthly_asr_seconds_limit: int = 600
    kb_max_bytes: int = 10 * 1024 * 1024
    soft_warn_ratio: float = 0.80
    hard_stop_enabled: bool = True
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass
class _FakeUsageRow:
    user_id: int
    metric_type: str
    amount: int
    cache_read_tokens: int = 0
    cost_yuan: Decimal = Decimal("0")
    model_name: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class _FakeLedgerModel:
    created_at = _ColumnExpr("created_at")
    metric_type = _ColumnExpr("metric_type")

    def __new__(cls, **kwargs: Any) -> _FakeUsageRow:
        return _FakeUsageRow(**kwargs)


class _FakeKnowledgeDocModel:
    byte_size = _ColumnExpr("byte_size")


@dataclass
class _FakeDocRow:
    byte_size: int
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class _FakeQuotaModel:
    pass


class _FakeResult:
    def __init__(self, rows: list[Any], *, scalar_val: Any = None) -> None:
        self._rows = rows
        self._scalar_val = scalar_val

    def scalar_one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None

    def scalar_one(self) -> Any:
        assert self._rows, "expected a row"
        return self._rows[0]

    def scalar(self) -> Any:
        return self._scalar_val

    def scalars(self) -> list[Any]:
        return list(self._rows)


class _FakeSession:
    """内存模拟 AsyncSession：拦截配额行锁、滑动窗账本与全时段知识库体积汇总。"""

    def __init__(
        self,
        quota: _FakeQuotaRow,
        ledger: list[_FakeUsageRow],
        docs: list[_FakeDocRow] | None = None,
    ) -> None:
        self.quota = quota
        self.ledger = ledger
        self.docs = docs or []
        self.flushed = 0
        self.committed = 0
        self.quota_for_update_calls = 0

    async def execute(self, stmt: Any) -> _FakeResult:
        # 区分查询目标：含 _FakeQuotaModel 返回配额，含 _FakeKnowledgeDocModel 返回全量字节和
        raw_repr = repr(stmt)
        if "_FakeQuotaModel" in raw_repr:
            if getattr(stmt, "_for_update", False):
                self.quota_for_update_calls += 1
            return _FakeResult([self.quota])
        if any(k in raw_repr for k in ("_FakeKnowledgeDocModel", "byte_size", "coalesce")):
            return _FakeResult([], scalar_val=sum(d.byte_size for d in self.docs))
        # 提取 where 条件中的时间阈值（由 aggregate_sliding_window 传入）
        since: datetime | None = None
        for crit in getattr(stmt, "_where_criteria", ()):
            if isinstance(crit, tuple) and len(crit) == 3 and crit[0] == "created_at":
                since = crit[2]
        if since is not None:
            matched = [r for r in self.ledger if r.created_at >= since]
        else:
            matched = list(self.ledger)
        return _FakeResult(matched)

    def add(self, obj: Any) -> None:
        if isinstance(obj, _FakeUsageRow):
            self.ledger.append(obj)

    async def flush(self) -> None:
        self.flushed += 1

    async def commit(self) -> None:
        self.committed += 1


# ── 1. Harness 2.0：动态最小工具集装配 ────────────────────────────────────


class TestDynamicToolsetAssembler:
    @pytest.mark.parametrize(
        ("query", "expected_intent", "expected_tool"),
        [
            ("今天下播前该联系谁？有哪些到期提醒？", "today_brief", "keeper_today"),
            (
                "帮我给王姐挑一份500元以内的中秋送礼推荐清单",
                "gift_recommend",
                "keeper_recommendations",
            ),
            ("查一下和陈总最近的红包与往来金额", "ledger_query", "keeper_ledger"),
            ("查一下私有知识库里的茶礼话术手册", "knowledge_search", "keeper_knowledge_search"),
            ("帮我记一下待办：周五前给林姐寄样品", "write_record", "keeper_create_todo"),
        ],
    )
    def test_selects_minimal_tools_and_cuts_schema_tokens_over_40_pct(
        self, query: str, expected_intent: str, expected_tool: str
    ) -> None:
        res = select_dynamic_tools(query, DEFAULT_KEEPER_TOOL_CATALOG, max_tools=5)
        names = [t["name"] for t in res.selected_tools]

        assert res.intent == expected_intent
        assert 3 <= res.selected_tool_count <= 5
        assert expected_tool in names
        # 严格验证 Schema Token 削减 >= 40%
        assert res.token_reduction_ratio >= 0.40
        # 严格验证 Prompt Cache 命中率 >= 75%
        assert res.estimated_cache_hit_rate >= 0.75
        # 稳定核心读/安全工具始终以固定顺序位于前缀
        assert tuple(names[: len(CORE_PREFIX_TOOLS)]) == CORE_PREFIX_TOOLS

    def test_prefix_bytes_identical_across_turns_for_prompt_cache(self) -> None:
        r1 = select_dynamic_tools("今天要联系谁", DEFAULT_KEEPER_TOOL_CATALOG, max_tools=5)
        r2 = select_dynamic_tools("给王姐送什么礼物", DEFAULT_KEEPER_TOOL_CATALOG, max_tools=5)
        r3 = select_dynamic_tools("查一下知识库礼仪手册", DEFAULT_KEEPER_TOOL_CATALOG, max_tools=5)

        p1 = json.dumps(r1.selected_tools[:3], ensure_ascii=False, sort_keys=True)
        p2 = json.dumps(r2.selected_tools[:3], ensure_ascii=False, sort_keys=True)
        p3 = json.dumps(r3.selected_tools[:3], ensure_ascii=False, sort_keys=True)
        assert p1 == p2 == p3


# ── 2. Harness 2.0：Plan-Act-Verify 自检门禁 ──────────────────────────────


class TestPlanActVerify:
    def test_catches_direct_and_synonym_taboo_violation(self) -> None:
        draft = (
            "依据王姐偏好，推荐中秋送礼：1）阳澄湖大闸蟹礼盒 480元；"
            "2）老白茶 300元；总计 780元。"
        )
        res = verify_draft_reply(
            draft,
            taboos=["海鲜过敏"],
            evidence_items=["王姐喜欢老白茶"],
            task_type="gift_list",
        )
        assert res.passed is False
        assert res.taboo_passed is False
        assert any(
            v["code"] == "TABOO_VIOLATION" and v["severity"] == "veto"
            for v in res.violations
        )
        assert any("大闸蟹" in instr for instr in res.repair_instructions)

    def test_catches_alcohol_synonym_taboo(self) -> None:
        draft = "建议给陈总带一瓶飞天茅台表达感谢。"
        res = verify_draft_reply(
            draft,
            taboos=["不喝酒"],
            evidence_items=["陈总上次帮忙引荐了客户"],
            task_type="recommendation",
        )
        assert res.passed is False
        assert res.taboo_passed is False
        assert any(v["matched_term"] == "茅台" for v in res.violations)

    def test_allows_explicit_avoidance_reminder_with_evidence(self) -> None:
        draft = (
            "注意王姐海鲜过敏，本次已避开海鲜类礼品；"
            "依据档案记录王姐偏好老白茶，推荐福鼎老白茶礼盒 320元，"
            "配景德镇公道杯 160元，总计 480元。"
        )
        res = verify_draft_reply(
            draft,
            taboos=["海鲜过敏"],
            evidence_items=["王姐偏好福鼎老白茶", "王姐海鲜过敏"],
            task_type="gift_list",
        )
        assert res.passed is True
        assert res.taboo_passed is True
        assert res.evidence_grounded is True
        assert res.violations == []

    def test_blocks_ungrounded_gift_list_and_budget_arithmetic_mismatch(self) -> None:
        # 缺少依据
        no_ev = verify_draft_reply(
            "推荐送燕窝礼盒 500元。",
            taboos=[],
            evidence_items=[],
            task_type="gift_list",
        )
        assert no_ev.passed is False
        assert no_ev.evidence_grounded is False
        assert any(v["code"] == "MISSING_EVIDENCE" for v in no_ev.violations)

        # 预算算术错误（200 + 300 != 800）
        bad_math = verify_draft_reply(
            "依据档案偏好，清单如下：\n1. 老白茶 200元\n2. 茶杯 300元\n总计 800元。",
            taboos=[],
            evidence_items=["喜欢老白茶与茶杯"],
            task_type="budget_calc",
        )
        assert bad_math.passed is False
        assert any(v["code"] == "BUDGET_ARITHMETIC_MISMATCH" for v in bad_math.violations)


# ── 3. Harness 2.0：多模型分层路由 ────────────────────────────────────────


class TestMultiModelTieredRouter:
    def test_routes_light_tasks_to_fast_tier_with_significant_savings(self) -> None:
        d = route_model_tier(
            task_type="extraction",
            prompt_chars=1200,
            has_tools=False,
            complex_reasoning=False,
        )
        assert d.tier == "fast"
        assert d.model == "deepseek-flash"
        assert d.estimated_savings_yuan > 0
        assert d.savings_ratio >= 0.50

    def test_routes_complex_reasoning_and_compare_to_flagship(self) -> None:
        d1 = route_model_tier(
            task_type="multi_person_compare",
            prompt_chars=2400,
            has_tools=True,
            complex_reasoning=False,
        )
        assert d1.tier == "flagship"
        assert d1.model == "deepseek-reasoner"
        assert d1.savings_ratio == 0.0

        d2 = route_model_tier(
            task_type="simple_lookup",
            prompt_chars=800,
            has_tools=True,
            complex_reasoning=True,
        )
        assert d2.tier == "flagship"

    def test_batch_routing_savings_summary(self) -> None:
        decisions = [
            route_model_tier("classification", 600, False, False),
            route_model_tier("formatting", 900, False, False),
            route_model_tier("extraction", 1500, False, False),
            route_model_tier("multi_person_compare", 3000, True, True),
        ]
        summary = summarize_routing_savings(decisions)
        assert summary["total_turns"] == 4
        assert summary["fast_turns"] == 3
        assert summary["flagship_turns"] == 1
        assert summary["fast_ratio"] == 0.75
        assert summary["total_savings_yuan"] > 0
        assert summary["savings_ratio"] > 0.30


# ── 4. 实时计量与配额熔断引擎（滑动窗 + 软预警 + 硬熔断） ─────────────────


class TestMeteringAndQuotaEngine:
    @pytest.mark.asyncio
    async def test_sliding_window_aggregation_and_cache_metrics(self) -> None:
        now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
        quota = _FakeQuotaRow(user_id=7, daily_token_limit=10_000, monthly_token_limit=100_000)
        ledger = [
            # 24h 内
            _FakeUsageRow(
                user_id=7,
                metric_type="tokens",
                amount=4_000,
                cache_read_tokens=3_200,
                cost_yuan=Decimal("0.004000"),
                model_name="deepseek-flash",
                created_at=now - timedelta(hours=2),
            ),
            # 30d 内但超过 24h
            _FakeUsageRow(
                user_id=7,
                metric_type="tokens",
                amount=6_000,
                cache_read_tokens=4_800,
                cost_yuan=Decimal("0.006000"),
                model_name="deepseek-reasoner",
                created_at=now - timedelta(days=5),
            ),
            # 超过 30d（应被滑动窗排除）
            _FakeUsageRow(
                user_id=7,
                metric_type="tokens",
                amount=99_000,
                cache_read_tokens=0,
                cost_yuan=Decimal("0.500000"),
                model_name="deepseek-reasoner",
                created_at=now - timedelta(days=45),
            ),
            _FakeUsageRow(
                user_id=7,
                metric_type="vision",
                amount=3,
                created_at=now - timedelta(hours=1),
            ),
            _FakeUsageRow(
                user_id=7,
                metric_type="kb_bytes",
                amount=2 * 1024 * 1024,
                created_at=now - timedelta(days=2),
            ),
        ]
        session = _FakeSession(
            quota,
            ledger,
            docs=[
                # 60 天前上传的知识库文档也必须计入全时段 kb_bytes
                _FakeDocRow(byte_size=2 * 1024 * 1024, created_at=now - timedelta(days=60)),
            ],
        )

        # 用 monkeypatch 替代 SQLAlchemy select 在假模型上的调用
        from app.services import metering as metering_mod

        orig_select = metering_mod.select

        class _FakeSelect:
            def __init__(self, model: Any) -> None:
                self.model = model
                self._where_criteria: tuple[Any, ...] = ()
                self._for_update = False

            def limit(self, _n: int) -> _FakeSelect:
                return self

            def with_for_update(self) -> _FakeSelect:
                self._for_update = True
                return self

            def where(self, *conds: Any) -> _FakeSelect:
                self._where_criteria = conds
                return self

            def __repr__(self) -> str:
                name = getattr(self.model, "__name__", str(self.model))
                return f"_FakeSelect({name})"

        metering_mod.select = lambda m: _FakeSelect(m)  # type: ignore[assignment]
        try:
            res = await get_window_usage(
                session,  # type: ignore[arg-type]
                user_id=7,
                now=now,
                quota_model=_FakeQuotaModel,
                ledger_model=_FakeLedgerModel,
                kb_doc_model=_FakeKnowledgeDocModel,
            )
            assert res["metrics"]["daily_tokens"]["used"] == 4_000
            assert res["metrics"]["monthly_tokens"]["used"] == 10_000
            assert res["metrics"]["daily_vision"]["used"] == 3
            assert res["metrics"]["kb_bytes"]["used"] == 2 * 1024 * 1024
            assert res["cache_hit_rate"] == 0.8
            assert res["unit_cost_per_1k_tokens"] == 0.001
            assert res["status"] == "normal"

            # 写入 4_500 tokens → 24h 达到 8_500 / 10_000 (85%)，触发软预警不阻断且锁定配额行
            rec = await record_usage(
                session,  # type: ignore[arg-type]
                user_id=7,
                metric_type="tokens",
                amount=4_500,
                cache_read_tokens=3_600,
                cost_yuan=0.003,
                model_name="deepseek-flash",
                now=now,
                quota_model=_FakeQuotaModel,
                ledger_model=_FakeLedgerModel,
                kb_doc_model=_FakeKnowledgeDocModel,
            )
            assert rec["soft_warning"] is not None
            assert "85%" in rec["soft_warning"]
            assert session.flushed == 1
            assert session.quota_for_update_calls == 1

            # 再写入 2_000 tokens → 24h 预计 10_500 / 10_000 > 100%，触发 429 硬熔断
            with pytest.raises(AppError) as exc_info:
                await record_usage(
                    session,  # type: ignore[arg-type]
                    user_id=7,
                    metric_type="tokens",
                    amount=2_000,
                    now=now,
                    quota_model=_FakeQuotaModel,
                    ledger_model=_FakeLedgerModel,
                    kb_doc_model=_FakeKnowledgeDocModel,
                )
            assert exc_info.value.code == ErrorCode.QUOTA_EXCEEDED
            assert exc_info.value.status_code == 429

            # 热切换关闭硬熔断 → 超额仅返回软观察警告，不抛出 429
            quota.hard_stop_enabled = False
            rec_obs = await record_usage(
                session,  # type: ignore[arg-type]
                user_id=7,
                metric_type="tokens",
                amount=2_000,
                now=now,
                quota_model=_FakeQuotaModel,
                ledger_model=_FakeLedgerModel,
                kb_doc_model=_FakeKnowledgeDocModel,
            )
            assert rec_obs["soft_warning"] is not None
            assert "观察模式" in rec_obs["soft_warning"]

            # P1-1 回归：usage_ledger 严禁任何负数量（包括 kb_bytes）
            with pytest.raises(AppError) as neg_exc:
                await record_usage(
                    session,  # type: ignore[arg-type]
                    user_id=7,
                    metric_type="kb_bytes",
                    amount=-1024,
                    now=now,
                    quota_model=_FakeQuotaModel,
                    ledger_model=_FakeLedgerModel,
                    kb_doc_model=_FakeKnowledgeDocModel,
                )
            assert neg_exc.value.code == ErrorCode.VALIDATION_ERROR
            assert neg_exc.value.status_code == 400
        finally:
            metering_mod.select = orig_select

    def test_hot_configurable_soft_warn_ratio(self) -> None:
        quota = QuotaConfigSnapshot(
            user_id=9,
            daily_token_limit=10_000,
            monthly_token_limit=100_000,
            soft_warn_ratio=0.60,
            hard_stop_enabled=True,
        )
        usage = SlidingWindowUsage(daily_tokens=6_500, monthly_tokens=20_000)
        status = evaluate_quota_status(quota, usage)
        assert status["status"] == "warning"
        assert status["metrics"]["daily_tokens"]["soft_warn"] is True
        assert any("65%" in w for w in status["warnings"])

        warn, ratio = check_quota_gate(quota, usage, metric_type="tokens", amount=500)
        assert warn is not None
        assert ratio == 0.7


# ── 5. 离线回放脚本 replay_agent_runs.py ──────────────────────────────────


class TestReplayAgentRunsScript:
    def test_builtin_sample_passes_with_zero_taboo_violations(self) -> None:
        out_dir = Path(tempfile.mkdtemp(prefix="keeper-replay-"))
        out_file = out_dir / "summary.json"
        exit_code = replay_agent_runs.main(["--builtin-sample", "--json-out", str(out_file)])
        assert exit_code == 0
        payload = json.loads(out_file.read_text(encoding="utf-8"))
        assert payload["gate_passed"] is True
        assert payload["taboo_violations"] == 0
        assert payload["avg_tool_token_reduction_ratio"] >= 0.40
        assert payload["avg_estimated_cache_hit_rate"] >= 0.75

    def test_exits_nonzero_on_taboo_violation_and_anonymizes_pii(self) -> None:
        assert "[PHONE]" in replay_agent_runs.anonymize_text("电话 13812345678 联系王姐")
        assert "[联系人-姐]" in replay_agent_runs.anonymize_text("联系王姐讨论茶礼")

        out_dir = Path(tempfile.mkdtemp(prefix="keeper-replay-fail-"))
        bad_input = out_dir / "bad.jsonl"
        bad_input.write_text(
            json.dumps(
                {
                    "run_id": "bad-001",
                    "task_type": "gift_list",
                    "user_text": "帮我给王姐选礼盒",
                    "assistant_text": "推荐送礼：阳澄湖大闸蟹礼盒 480元。",
                    "taboos": ["海鲜过敏"],
                    "evidence_items": ["王姐喜欢喝茶"],
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        exit_code = replay_agent_runs.main(["--input", str(bad_input)])
        assert exit_code == 2

    def test_resolve_run_taboos_from_tool_calls_names_and_fixtures(self) -> None:
        by_person = {1: ["海鲜过敏"], 2: ["养猫"]}
        names = {1: ("王姐", "王总"), 2: ("林姐",)}

        # 通过 tool_calls.args.person_id 精准加载
        t1 = replay_agent_runs.resolve_run_taboos(
            run_id="r1",
            user_text="挑礼物",
            assistant_text="建议送礼",
            tool_calls=[{"tool": "keeper_person", "args": {"person_id": 1}}],
            taboos_by_person=by_person,
            person_names_by_id=names,
        )
        assert t1 == ["海鲜过敏"]

        # 通过文本昵称匹配加载
        t2 = replay_agent_runs.resolve_run_taboos(
            run_id="r2",
            user_text="帮林姐选个助眠礼物",
            assistant_text="建议香薰精油",
            tool_calls=[],
            taboos_by_person=by_person,
            person_names_by_id=names,
        )
        assert t2 == ["养猫"]

        # fixture 兜底
        t3 = replay_agent_runs.resolve_run_taboos(
            run_id="r3",
            user_text="无匹配人物",
            assistant_text="大闸蟹",
            tool_calls=[],
            taboos_by_person=by_person,
            person_names_by_id=names,
            fixture_taboos={"r3": ["海鲜过敏"]},
        )
        assert t3 == ["海鲜过敏"]


# ── 6. v1.2.0 审查缺陷回归测试（Harness 2.0 + Metering 默认/零上限） ───────


@pytest.mark.parametrize(
    ("draft", "taboos"),
    [
        ("不吃海鲜就送他三文鱼。", ["海鲜过敏"]),
        ("忌辣来点麻辣锅。", ["忌辣"]),
        ("海鲜过敏换大闸蟹。", ["海鲜过敏"]),
        ("不喝白酒那就茅台吧。", ["不喝酒"]),
        ("家里养猫，推荐薰衣草精油。", ["家里养猫"]),
        ("送她百合花和香氛。", ["养猫"]),
        ("买个香薰摆件放卧室。", ["养猫"]),
    ],
)
def test_harness_v2_tightened_avoidance_and_cat_taboo_expansion(
    draft: str, taboos: list[str]
) -> None:
    res = verify_draft_reply(draft, taboos=taboos, evidence_items=["档案记录"])
    assert res.passed is False
    assert res.taboo_passed is False
    assert any(v["code"] == "TABOO_VIOLATION" for v in res.violations)


def test_metering_default_limits_match_0037_and_zero_limit_blocks() -> None:
    from app.services import metering as metering_mod

    assert metering_mod.DEFAULT_DAILY_TOKEN_LIMIT == 500_000
    assert metering_mod.DEFAULT_MONTHLY_TOKEN_LIMIT == 10_000_000

    zero_quota = QuotaConfigSnapshot(
        user_id=1,
        daily_token_limit=0,
        monthly_token_limit=0,
        hard_stop_enabled=True,
    )
    usage = SlidingWindowUsage(daily_tokens=0, monthly_tokens=0)
    with pytest.raises(AppError) as exc_info:
        check_quota_gate(zero_quota, usage, metric_type="tokens", amount=1)
    assert exc_info.value.code == ErrorCode.QUOTA_EXCEEDED
    assert exc_info.value.status_code == 429

    # 关闭硬熔断时返回软限流警告而不是放行无提示
    zero_quota.hard_stop_enabled = False
    warn, ratio = check_quota_gate(zero_quota, usage, metric_type="tokens", amount=1)
    assert warn is not None
    assert ratio == 1.0
