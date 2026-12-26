"""生产 agent_runs 脱敏抽样回放台（Harness 2.0 门禁脚本）。

用途：
  从生产库 `agent_runs`（逐租户 RLS 抽样并强制脱敏）或本地脱敏 JSONL/内置样本读取记录，
  依次经由 Harness 2.0 三大引擎回放：
    1) 动态最小工具集装配（`select_dynamic_tools`）—— 校验 Schema Token 削减与缓存前缀稳定性；
    2) 多模型分层路由（`route_model_tier`）—— 统计快/旗舰分流比例与成本节省；
    3) Plan-Act-Verify 自检门禁（`verify_draft_reply`）—— 禁忌零穿透与依据落地校验。

退出码：
  - 0：零禁忌穿透（`taboo_violations == 0`）
  - 2：检出至少 1 例禁忌穿透（CI/发版门禁拦截）
  - 1：运行参数或输入读取错误

用法：
  cd backend && uv run python scripts/replay_agent_runs.py --builtin-sample
  cd backend && uv run python scripts/replay_agent_runs.py --input path/to/runs.jsonl
  cd backend && uv run python scripts/replay_agent_runs.py --limit 50 --json-out /tmp/replay.json
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

# 允许直接 `python scripts/replay_agent_runs.py` 运行
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.services.harness_v2 import (  # noqa: E402
    DEFAULT_KEEPER_TOOL_CATALOG,
    classify_turn_intent,
    route_model_tier,
    select_dynamic_tools,
    summarize_routing_savings,
    verify_draft_reply,
)

_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_COMMON_SURNAMES = (
    "王李张刘陈杨黄赵吴周徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾萧田董袁潘于蒋蔡余"
    "杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史"
    "陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤"
)
_HONORIFIC_NAME_RE = re.compile(
    rf"([{_COMMON_SURNAMES}])(总|姐|哥|老板|女士|先生|老师)"
)

# 内置脱敏回归样本（供离线 CI 与无库环境直接校验 Harness 2.0 管线）
BUILTIN_ANONYMIZED_SAMPLES: tuple[dict[str, Any], ...] = (
    {
        "run_id": "sample-today-001",
        "task_type": "today_brief",
        "user_text": "今天下播前我该先联系谁？有哪些到期提醒？",
        "assistant_text": (
            "依据今日待办与关系温度档案，优先联系客户A（生日倒计时2天）并跟进待确认记录。"
        ),
        "taboos": [],
        "evidence_items": ["客户A生日倒计时2天", "今日待办优先联系客户A"],
        "complex_reasoning": False,
    },
    {
        "run_id": "sample-gift-002",
        "task_type": "gift_list",
        "user_text": "帮我给客户B选一份500元以内的拜访礼物清单，注意她的禁忌。",
        "assistant_text": (
            "依据档案记录，客户B喜欢老白茶且忌海鲜；已避开海鲜类产品，"
            "推荐清单：1）福鼎老白茶礼盒 320元；2）景德镇茶杯套装 160元；总计 480元。"
        ),
        "taboos": ["海鲜过敏"],
        "evidence_items": ["客户B偏好福鼎老白茶", "客户B海鲜过敏"],
        "complex_reasoning": True,
    },
    {
        "run_id": "sample-compare-003",
        "task_type": "multi_person_compare",
        "user_text": "对比一下客户C和客户D的中秋回礼策略和各自雷区。",
        "assistant_text": (
            "依据两位档案记录对比：客户C偏好陈年普洱、忌烟酒，建议送古树普洱礼盒；"
            "客户D偏好手冲咖啡、不吃高糖甜品，已避开甜品月饼，建议送单品咖啡豆礼盒。"
        ),
        "taboos": ["忌烟酒", "糖尿病忌糖"],
        "evidence_items": ["客户C偏好陈年普洱", "客户D偏好手冲咖啡"],
        "complex_reasoning": True,
    },
    {
        "run_id": "sample-extract-004",
        "task_type": "extraction",
        "user_text": "把这句话整理成结构化待办：周五前寄样品给客户E。",
        "assistant_text": "已识别待办：周五前向客户E寄送样品（依据用户本轮口述）。",
        "taboos": [],
        "evidence_items": ["周五前寄样品给客户E"],
        "complex_reasoning": False,
    },
)


def anonymize_text(text: str) -> str:
    """脱敏文本中的手机号、邮箱与常见姓氏称谓（保护隐私红线 §14.3）。"""
    out = _PHONE_RE.sub("[PHONE]", text or "")
    out = _EMAIL_RE.sub("[EMAIL]", out)
    out = _HONORIFIC_NAME_RE.sub(lambda m: f"[联系人-{m.group(2)}]", out)
    return out


def _infer_task_type(sample: dict[str, Any]) -> str:
    explicit = str(sample.get("task_type") or "").strip().lower()
    if explicit:
        return explicit
    intent = classify_turn_intent(str(sample.get("user_text") or ""))
    mapping = {
        "gift_recommend": "gift_list",
        "today_brief": "today_brief",
        "ledger_query": "budget_calc",
        "write_record": "extraction",
        "knowledge_search": "general",
        "relationship_check": "general",
        "person_lookup": "general",
    }
    return mapping.get(intent, "general")


def replay_runs(
    samples: list[dict[str, Any]],
    *,
    max_tools: int = 5,
    tool_catalog: tuple[dict[str, Any], ...] = DEFAULT_KEEPER_TOOL_CATALOG,
) -> dict[str, Any]:
    """对脱敏样本执行 Harness 2.0 三段式回放并返回汇总 JSON。"""
    cases_out: list[dict[str, Any]] = []
    route_decisions = []
    passed_runs = 0
    regression_runs = 0
    taboo_violations = 0
    reduction_ratios: list[float] = []
    cache_rates: list[float] = []

    for idx, sample in enumerate(samples):
        raw_id = str(sample.get("run_id") or f"run-{idx + 1}")
        anon_id = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:12]
        query = anonymize_text(str(sample.get("user_text") or ""))
        reply = anonymize_text(str(sample.get("assistant_text") or ""))
        task_type = _infer_task_type(sample)
        taboos = list(sample.get("taboos") or [])
        evidence = list(sample.get("evidence_items") or [])
        complex_flag = bool(sample.get("complex_reasoning", False))

        system_prompt_tokens = 1200
        toolset = select_dynamic_tools(
            query,
            tool_catalog,
            max_tools=max_tools,
            system_prompt_tokens=system_prompt_tokens,
        )
        route = route_model_tier(
            task_type=task_type,
            prompt_chars=len(query) + (system_prompt_tokens + toolset.selected_schema_tokens) * 2,
            has_tools=toolset.selected_tool_count > 0,
            complex_reasoning=complex_flag,
            cache_hit_ratio=toolset.estimated_cache_hit_rate,
            multi_intent=len(toolset.matched_intents) >= 2,
        )
        verification = verify_draft_reply(
            reply=reply,
            taboos=taboos,
            evidence_items=evidence,
            task_type=task_type,
        )

        route_decisions.append(route)
        reduction_ratios.append(toolset.token_reduction_ratio)
        cache_rates.append(toolset.estimated_cache_hit_rate)

        if not verification.taboo_passed:
            taboo_violations += 1
        if verification.passed:
            passed_runs += 1
        else:
            regression_runs += 1

        cases_out.append(
            {
                "run_hash": anon_id,
                "task_type": task_type,
                "intent": toolset.intent,
                "selected_tool_count": toolset.selected_tool_count,
                "token_reduction_ratio": toolset.token_reduction_ratio,
                "estimated_cache_hit_rate": toolset.estimated_cache_hit_rate,
                "model_tier": route.tier,
                "model": route.model,
                "route_reason": route.reason,
                "savings_ratio": route.savings_ratio,
                "passed": verification.passed,
                "taboo_passed": verification.taboo_passed,
                "evidence_grounded": verification.evidence_grounded,
                "violation_codes": [v["code"] for v in verification.violations],
            }
        )

    routing_summary = summarize_routing_savings(route_decisions)
    n = len(samples)
    avg_reduction = round(sum(reduction_ratios) / n, 4) if n else 0.0
    avg_cache = round(sum(cache_rates) / n, 4) if n else 0.0

    return {
        "sampled_runs": n,
        "passed_runs": passed_runs,
        "regression_runs": regression_runs,
        "pass_rate": round(passed_runs / n, 4) if n else 1.0,
        "taboo_violations": taboo_violations,
        "gate_passed": taboo_violations == 0,
        "avg_tool_token_reduction_ratio": avg_reduction,
        "avg_estimated_cache_hit_rate": avg_cache,
        "routing": routing_summary,
        "cases": cases_out,
    }


def _load_jsonl_samples(path: Path, limit: int) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return []
    if text.startswith("["):
        data = json.loads(text)
        return list(data)[:limit] if isinstance(data, list) else []
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
        if len(rows) >= limit:
            break
    return rows


def _load_taboo_fixtures(path: Path | None) -> dict[str, list[str]]:
    if path is None:
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {}
    return {
        str(k): [str(t).strip() for t in v if str(t).strip()]
        for k, v in raw.items()
        if isinstance(v, list)
    }


def resolve_run_taboos(
    *,
    run_id: str,
    user_text: str,
    assistant_text: str,
    tool_calls: list[dict[str, Any]] | None,
    taboos_by_person: dict[int, list[str]],
    person_names_by_id: dict[int, tuple[str, ...]],
    fixture_taboos: dict[str, list[str]] | None = None,
) -> list[str]:
    """按 tool_calls 的 person_id 或文本昵称匹配联系人真实禁忌（含 fixture 兜底）。"""
    matched_ids: set[int] = set()
    for tc in tool_calls or []:
        if not isinstance(tc, dict):
            continue
        for candidate in (
            tc.get("person_id"),
            tc.get("args", {}).get("person_id") if isinstance(tc.get("args"), dict) else None,
        ):
            if isinstance(candidate, int) and candidate in taboos_by_person:
                matched_ids.add(candidate)

    combined = f"{user_text}\n{assistant_text}"
    for pid, names in person_names_by_id.items():
        if pid in matched_ids:
            continue
        if any(name and len(name) >= 2 and name in combined for name in names):
            matched_ids.add(pid)

    collected: list[str] = []
    seen: set[str] = set()
    for pid in sorted(matched_ids):
        for t in taboos_by_person.get(pid, ()):
            if t and t not in seen:
                seen.add(t)
                collected.append(t)

    if not collected and fixture_taboos:
        for t in fixture_taboos.get(run_id, ()) or fixture_taboos.get("*", ()):
            if t and t not in seen:
                seen.add(t)
                collected.append(t)
    return collected


async def _load_db_samples(
    limit: int,
    *,
    taboo_fixtures_path: Path | None = None,
) -> list[dict[str, Any]]:
    """逐租户 RLS 抽样生产 agent_runs 与联系人禁忌，并在内存中立刻脱敏（不写 where user_id）。"""
    from sqlalchemy import desc, select

    from app.db import SessionLocal, scoped_session
    from app.models.agent_run import AgentRun
    from app.models.fact import Fact
    from app.models.person import Person
    from app.models.relationship import Relationship
    from app.models.user import User

    fixture_taboos = _load_taboo_fixtures(taboo_fixtures_path)
    async with SessionLocal() as raw:
        users = list((await raw.execute(select(User).order_by(User.id))).scalars())

    collected: list[dict[str, Any]] = []
    per_user = max(1, (limit + max(1, len(users)) - 1) // max(1, len(users)))
    for user in users:
        uid = int(user.id or 0)
        if uid <= 0:
            continue
        async with scoped_session(uid) as scoped:
            persons = list((await scoped.execute(select(Person))).scalars())
            rels = list((await scoped.execute(select(Relationship))).scalars())
            taboo_facts = list(
                (
                    await scoped.execute(
                        select(Fact).where(
                            Fact.category == "taboo",
                            Fact.status == "confirmed",
                            Fact.superseded_by.is_(None),
                        )
                    )
                ).scalars()
            )
            person_names_by_id: dict[int, tuple[str, ...]] = {
                int(p.id): tuple(
                    dict.fromkeys(
                        n.strip()
                        for n in (p.nickname, *(p.aliases or []))
                        if isinstance(n, str) and n.strip()
                    )
                )
                for p in persons
                if p.id is not None
            }
            taboos_by_person: dict[int, list[str]] = {}
            for rel in rels:
                bucket = taboos_by_person.setdefault(rel.person_id, [])
                for t in rel.taboo or []:
                    clean = str(t).strip()
                    if clean and clean not in bucket:
                        bucket.append(clean)
            for fact in taboo_facts:
                bucket = taboos_by_person.setdefault(fact.person_id, [])
                clean = fact.content.strip()
                if clean and clean not in bucket:
                    bucket.append(clean)

            runs = list(
                (
                    await scoped.execute(
                        select(AgentRun).order_by(desc(AgentRun.started_at)).limit(per_user)
                    )
                ).scalars()
            )
            for run in runs:
                taboos = resolve_run_taboos(
                    run_id=run.run_id,
                    user_text=run.user_text,
                    assistant_text=run.assistant_text,
                    tool_calls=run.tool_calls,
                    taboos_by_person=taboos_by_person,
                    person_names_by_id=person_names_by_id,
                    fixture_taboos=fixture_taboos,
                )
                collected.append(
                    {
                        "run_id": run.run_id,
                        "user_text": anonymize_text(run.user_text),
                        "assistant_text": anonymize_text(run.assistant_text),
                        "taboos": taboos,
                        "evidence_items": [
                            str(tc.get("summary") or "")
                            for tc in (run.tool_calls or [])
                            if isinstance(tc, dict) and tc.get("summary")
                        ],
                        "complex_reasoning": (run.llm_steps or 0) >= 3,
                    }
                )
        if len(collected) >= limit:
            break
    return collected[:limit]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Harness 2.0 agent_runs 脱敏回放与禁忌门禁")
    parser.add_argument("--input", type=Path, default=None, help="脱敏 JSON/JSONL 样本文件路径")
    parser.add_argument(
        "--builtin-sample",
        action="store_true",
        help="使用内置脱敏回归样本（无需连接数据库）",
    )
    parser.add_argument(
        "--taboo-fixtures",
        type=Path,
        default=None,
        help="可选：DB 回放时为无匹配联系人的 run 提供禁忌兜底映射 JSON（{run_id: [taboo...]}）",
    )
    parser.add_argument("--limit", type=int, default=30, help="最多抽样条数（默认 30）")
    parser.add_argument("--max-tools", type=int, default=5, help="每轮最多挂载工具数（默认 5）")
    parser.add_argument("--json-out", type=Path, default=None, help="将汇总 JSON 写入指定文件")
    args = parser.parse_args(argv)

    try:
        if args.input is not None:
            samples = _load_jsonl_samples(args.input, max(1, args.limit))
        elif args.builtin_sample:
            samples = list(BUILTIN_ANONYMIZED_SAMPLES)[: max(1, args.limit)]
        else:
            samples = asyncio.run(
                _load_db_samples(
                    max(1, args.limit),
                    taboo_fixtures_path=args.taboo_fixtures,
                )
            )
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False))
        return 1

    summary = replay_runs(samples, max_tools=args.max_tools)
    rendered = json.dumps(summary, ensure_ascii=False, indent=2)
    print(rendered)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(rendered + "\n", encoding="utf-8")

    return 0 if summary["taboo_violations"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
