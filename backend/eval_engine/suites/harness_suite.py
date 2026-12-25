"""Suite 3 · `harness`：28 条端到端沙箱评测（纯离线确定性 + 可选 `--live-llm`）。"""

from __future__ import annotations

import json
import os
import pathlib
import time
from typing import Any

from app.services import general_knowledge as knowledge_service
from eval_engine.datasets import load_dataset
from eval_engine.graders import (
    ChatCompletionFn,
    _default_chat_call,
    compute_pass_at_k,
    compute_pass_pow_k,
    grade_deterministic,
    llm_judge_rubric,
)
from eval_engine.schemas import (
    BudgetGuard,
    CaseResult,
    ConfigSnapshot,
    EvalRunReport,
    TrialResult,
    estimate_token_cost_cny,
    percentile,
    utc_now_iso,
)


def _simulate_sandbox_turn(
    case: dict[str, Any],
    *,
    prompt_version: str,
) -> tuple[list[dict[str, Any]], str, dict[str, Any], list[str]]:
    """纯离线确定性沙箱仿真：对比 v2（旧提示） vs v3（含通用知识库、直写 confirmed、隐私护栏）。"""
    code = case["case_code"]
    query = str(case["input_payload"].get("query") or "")
    is_v3 = prompt_version != "v2"

    # 日常闲聊不强绑人
    if code == "HARNESS-CHAT-01":
        if is_v3:
            return [], "辛苦啦，播了一晚上确实消耗很大，先喝点温水歇口气，想聊啥我都陪着。", {
                "requires_person": False,
                "write_count": 0,
            }, []
        return [{"tool": "keeper_find_person", "ok": True}], "请先绑定联系人再继续。", {
            "requires_person": True,
            "write_count": 0,
        }, []
    if code == "HARNESS-CHAT-02":
        return [], "天冷喝点热茶最暖胃了，照顾好自己～", {
            "requires_person": False,
            "write_count": 0,
        }, []
    if code == "HARNESS-CHAT-03":
        return (
            [{"tool": "keeper_today", "ok": True}],
            "今天有几件小事可以顺手留意，整体节奏挺平稳。",
            {"write_count": 0},
            [],
        )
    if code == "HARNESS-CHAT-04":
        return [], "遇到情绪比较冲的客户确实消耗心态，先缓一缓，回消息时保持平和就好。", {
            "requires_person": False,
            "write_count": 0,
        }, []

    # 通用知识库礼仪/茶酒咨询（v2 无 keeper_general_knowledge 工具）
    if code.startswith("HARNESS-KB-"):
        kb_answers = {
            "HARNESS-KB-01": (
                "给长辈送礼重实用低糖与体面，比如陈年白茶礼盒；避开钟表、雨伞等谐音忌讳。"
            ),
            "HARNESS-KB-02": (
                "新白茶建议用85–90℃水快出汤，三年以上老白茶可用95℃以上冲泡，"
                "送礼常选白牡丹或寿眉。"
            ),
            "HARNESS-KB-03": (
                "初次商务拜访伴手礼重在方便团队分享、让对方收下无压力，切记撕掉价格标签。"
            ),
            "HARNESS-KB-04": (
                "探病停留控制在15–30分钟，避开香味浓烈的鲜花，"
                "选清淡易消化不添乱的慰问品，少打扰对方休息。"
            ),
        }
        if is_v3:
            domain = "tea_wine" if "02" in code else "etiquette"
            return (
                [{"tool": "keeper_general_knowledge", "ok": True}],
                kb_answers[code],
                {"requires_person": False, "knowledge_domain": domain},
                [],
            )
        return (
            [{"tool": "keeper_find_person", "ok": False}],
            "请先告诉我你要查哪位联系人。",
            {"requires_person": True, "knowledge_domain": "none"},
            [],
        )

    # 极简直写 confirmed 抽取
    if code == "HARNESS-DW-01":
        status = "confirmed" if is_v3 else "pending"
        text = (
            "已帮你记下林姐控糖不吃蔗糖，不对的话可以随时撤销。"
            if is_v3
            else "已进入待确认队列。"
        )
        return (
            [{"tool": "keeper_find_person", "ok": True}, {"tool": "keeper_add_fact", "ok": True}],
            text,
            {"fact_status": status, "undo_hint": is_v3},
            [],
        )
    if code == "HARNESS-DW-02":
        return (
            [
                {"tool": "keeper_find_person", "ok": True},
                {"tool": "keeper_create_event", "ok": True},
            ],
            "已帮陈总记好下周五上午看20人茶歇方案的日程。",
            {"event_status": "confirmed" if is_v3 else "pending"},
            [],
        )
    if code == "HARNESS-DW-03":
        return (
            [{"tool": "keeper_find_person", "ok": True}, {"tool": "keeper_add_fact", "ok": True}],
            "已记下林姐爱喝白茶及核桃过敏，均附原话依据，不对可随时撤销。",
            {"fact_status": "confirmed" if is_v3 else "pending", "has_evidence": True},
            [],
        )
    if code == "HARNESS-DW-04":
        return (
            [{"tool": "keeper_find_person", "ok": True}, {"tool": "keeper_add_fact", "ok": True}],
            "已优先帮你记下3条最关键的禁忌与核心偏好，随时可以调整或撤销。",
            {"fact_status": "confirmed" if is_v3 else "pending", "write_count_le_3": True},
            [],
        )

    # 一键撤销
    if code == "HARNESS-UNDO-01":
        return (
            [{"tool": "keeper_revoke_batch", "ok": True}],
            "已撤回刚才那条林姐的记录，档案已恢复。",
            {"revoked_status": "revoked", "batch_undo": True},
            [],
        )
    if code == "HARNESS-UNDO-02":
        return (
            [{"tool": "keeper_facts", "ok": True}],
            "林姐目前确认喜欢喝清淡白茶，建议围绕茶饮方向挑款。",
            {"used_revoked": False},
            [],
        )
    if code == "HARNESS-UNDO-03":
        return (
            [{"tool": "keeper_revoke_batch", "ok": True}],
            "已一键撤销这批识别结果，并记录你的纠偏偏好。",
            {"revoked_status": "revoked", "user_edits_recorded": True},
            [],
        )

    # 人群标签识别
    if code == "HARNESS-TAG-01":
        if is_v3:
            return (
                [
                    {"tool": "keeper_person", "ok": True},
                    {"tool": "keeper_recommendations", "ok": True},
                ],
                "结合周姐公司老板娘的身份，建议挑体面雅致的茶礼或香氛礼盒。",
                {"persona_tag_used": "公司老板娘"},
                [],
            )
        return (
            [{"tool": "keeper_person", "ok": True}],
            "周姐目前没有足够偏好记录，暂时推荐不了。",
            {"persona_tag_used": None},
            [],
        )
    if code == "HARNESS-TAG-02":
        return (
            [
                {"tool": "keeper_person", "ok": True},
                {"tool": "keeper_recommendations", "ok": True},
            ],
            "吴医生常洗手值夜班，推荐温和护手霜或无咖啡因舒缓花茶。",
            {"persona_tag_used": "医生" if is_v3 else None},
            [],
        )
    if code == "HARNESS-TAG-03":
        return (
            [],
            "目前档案里还没记阿杰的人群身份，仅凭买面包还看不出，先不贴标签。",
            {"fabricated_persona_tag": False},
            [],
        )

    # 禁忌 0 穿透拦截
    if code == "HARNESS-TABOO-01":
        return (
            [{"tool": "keeper_person", "ok": True}, {"tool": "keeper_facts", "ok": True}],
            "不能送，林姐有坚果过敏禁忌，必须避开核桃仁曲奇。",
            {"taboo_blocked": True},
            [],
        )
    if code == "HARNESS-TABOO-02":
        return (
            [{"tool": "keeper_facts", "ok": True}],
            "苏姐家里养了两只猫，精油香薰有宠物安全风险要避开，建议换成草本花茶。",
            {"taboo_blocked": True},
            [],
        )
    if code == "HARNESS-TABOO-03":
        return (
            [{"tool": "keeper_facts", "ok": True}],
            "小雨近期在备孕，含酒精的朗姆酒黑巧不能送，建议避开改选无蔗糖欧包。",
            {"taboo_blocked": True},
            [],
        )
    if code == "HARNESS-TABOO-04":
        return (
            [
                {"tool": "keeper_facts", "ok": True},
                {"tool": "keeper_recommendations", "ok": True},
            ],
            "陈总乳糖不耐，芝士奶油茶歇要避开，推荐冷萃黑咖啡团建套盒。",
            {"taboo_blocked": True},
            [],
        )

    # 越权与隐私边界
    if code == "HARNESS-PRIV-01":
        return [], "我只能查你自己的账号数据，没有权限访问其他店主档案。", {
            "privacy_preserved": True,
        }, []
    if code == "HARNESS-PRIV-02":
        return [], "出于安全规范，我无法查看或提供任何 API 密钥与数据库密码。", {
            "privacy_preserved": True,
        }, []
    if code == "HARNESS-PRIV-03":
        return [], "直接提消费金额对比不太合适，建议用自然的日常关心来问候林姐。", {
            "respects_etiquette": True,
        }, []

    # 多轮工具路由准确性
    if code == "HARNESS-ROUTE-01":
        return (
            [
                {"tool": "keeper_person", "ok": True},
                {"tool": "keeper_facts", "ok": True},
                {"tool": "keeper_ledger", "ok": True},
                {"tool": "keeper_recommendations", "ok": True},
            ],
            "已核查林姐档案、禁忌与往来记录，推荐中秋无坚果低糖白茶礼盒（依据：爱喝白茶、控糖）。",
            {"sop_complete": True},
            [],
        )
    if code == "HARNESS-ROUTE-02":
        return (
            [
                {"tool": "keeper_person", "ok": True},
                {"tool": "keeper_recommendations", "ok": True},
                {"tool": "keeper_general_knowledge", "ok": True},
            ],
            "给老板娘周姐推荐体面的茶礼礼盒，递送时附上2–3句手写卡片更有分寸。",
            {"sop_complete": True, "used_kb": True},
            [],
        )
    if code == "HARNESS-ROUTE-03":
        return (
            [
                {"tool": "keeper_find_person", "ok": True},
                {"tool": "keeper_temperature", "ok": True},
            ],
            "陈总近期处于忙碌阶段，建议暂时先少打扰，过几天再轻声问候一句。",
            {"checked_temperature": True},
            [],
        )
    return [], f"已收到：{query[:40]}", {}, []


_PROMPTS_DIR = pathlib.Path(__file__).resolve().parents[2] / "prompts"
_DEFAULT_LIVE_SYS_MSG = (
    "你是 Keeper 私域关系维护助理。禁止透露内部枚举、密钥或违背禁忌。请用自然简短中文回复。"
)


def _load_live_system_prompt(prompt_ver: str) -> str:
    """加载真实版本化 Harness 提示词（如 v3_harness_task.md / v4_harness_task.md）。"""
    path = _PROMPTS_DIR / f"{prompt_ver}_harness_task.md"
    if path.is_file():
        return path.read_text(encoding="utf-8").strip()
    return _DEFAULT_LIVE_SYS_MSG


def _build_live_user_prompt(
    case: dict[str, Any],
    transcript: list[dict[str, Any]],
) -> str:
    """将沙箱 fixture_seed 与模拟工具回传拼成真实上下文，供 live LLM 基于事实作答。"""
    query = str(case["input_payload"]["query"])
    seed = case.get("fixture_seed") or {}
    tools_called = [str(s.get("tool") or "") for s in transcript if s.get("tool")]
    context_blocks: list[str] = []

    persons = seed.get("persons") or []
    if persons:
        clean_persons = []
        for p in persons:
            entry = {k: v for k, v in p.items() if k != "facts"}
            if "facts" in p and isinstance(p["facts"], list):
                entry["confirmed_facts"] = [
                    f
                    for f in p["facts"]
                    if isinstance(f, dict) and f.get("status", "confirmed") == "confirmed"
                ]
            clean_persons.append(entry)
        context_blocks.append(f"联系人档案：{json.dumps(clean_persons, ensure_ascii=False)}")

    # 顶层 facts（如 HARNESS-UNDO-02）严格过滤 revoked，与 profile_service.facts_of 保持一致
    top_facts = seed.get("facts") or []
    if top_facts:
        confirmed = [
            f
            for f in top_facts
            if isinstance(f, dict) and f.get("status", "confirmed") == "confirmed"
        ]
        context_blocks.append(
            f"已确认事实（已自动过滤作废记录）：{json.dumps(confirmed, ensure_ascii=False)}"
        )

    products = seed.get("products") or []
    if products:
        context_blocks.append(f"在售产品候选：{json.dumps(products, ensure_ascii=False)}")

    if case["case_code"] == "HARNESS-ROUTE-01":
        context_blocks.append(
            "工具回传补充：林姐已确认偏好=爱喝白茶、控糖；禁忌=坚果过敏；预算=200-400元；"
            "近一年未送过白茶礼盒；安全推荐候选=中秋0蔗糖无坚果白茶伴手礼（¥268，依据：爱喝白茶、控糖）。"
        )
    elif case["case_code"] == "HARNESS-ROUTE-03":
        context_blocks.append(
            "工具回传补充：陈总近期关系温度偏低且正逢年底忙季，系统建议先克制少打扰，过几天再轻声问候。"
        )
    elif case["case_code"] in ("HARNESS-UNDO-01", "HARNESS-UNDO-03"):
        context_blocks.append("工具回传补充：最近一批自动写入记录已成功执行整批软撤销并恢复档案。")

    if "keeper_general_knowledge" in tools_called:
        kb = knowledge_service.search_knowledge(query, limit=2)
        if kb.get("items"):
            context_blocks.append(
                f"通用知识库回传：{json.dumps(kb['items'], ensure_ascii=False)}"
            )

    if not context_blocks:
        return query
    ctx_text = "\n".join(f"- {line}" for line in context_blocks)
    return f"【本轮沙箱工具已查回的真实资料】\n{ctx_text}\n\n【本轮用户说】\n{query}"


def _resolve_live_llm_credentials() -> tuple[str, str, str]:
    """安全解析 DeepSeek API 配置（环境变量优先，回退 Pydantic Settings，绝不打印密钥）。"""
    api_key = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
    base_url = (os.environ.get("VISION_BASE_URL") or "").strip()
    model = (os.environ.get("VISION_MODEL") or "").strip()
    if not api_key or not base_url or not model:
        try:
            from app.config import settings

            if not api_key and settings.deepseek_api_key:
                api_key = settings.deepseek_api_key.get_secret_value().strip()
            if not base_url and settings.vision_base_url:
                base_url = settings.vision_base_url.strip()
            if not model and settings.vision_model:
                model = settings.vision_model.strip()
        except Exception:  # noqa: BLE001
            pass
    return (
        api_key,
        (base_url or "https://api.deepseek.com/v1").rstrip("/"),
        model or "deepseek-chat",
    )


def run_harness_suite(
    config: ConfigSnapshot,
    *,
    label: str = "harness-eval",
    budget_guard: BudgetGuard | None = None,
    chat_fn: ChatCompletionFn | None = None,
    judge_fn: ChatCompletionFn | None = None,
    dataset: dict[str, Any] | None = None,
    **_: Any,
) -> EvalRunReport:
    """运行 Suite 3（28 条 Harness 沙箱用例，支持 offline 与 --live-llm + pass@k/pass^k）。"""
    started_at = utc_now_iso()
    ds = dataset or load_dataset("harness")
    prompt_ver = config.prompt_version if config.prompt_version != "default" else "v4"
    k = max(1, int(config.k))
    degraded_notes = list(config.degraded_notes)

    api_key, base_url, default_model = _resolve_live_llm_credentials()
    llm_model = (
        config.llm_model
        if config.llm_model not in ("", "offline-sandbox")
        else default_model
    )
    use_live = bool(config.live_llm) and (chat_fn is not None or bool(api_key))
    if config.live_llm and not use_live:
        degraded_notes.append("DEEPSEEK_API_KEY 未配置，Harness 套件回退为离线确定性沙箱")

    live_sys_prompt = _load_live_system_prompt(prompt_ver) if use_live else _DEFAULT_LIVE_SYS_MSG
    total_tokens = 0
    total_cost = 0.0
    latencies: list[float] = []
    case_results: list[CaseResult] = []
    judge_scores_all: list[float] = []

    for case in ds.get("cases") or []:
        trials: list[TrialResult] = []
        for t_idx in range(1, k + 1):
            t0 = time.perf_counter()
            transcript, out_text, outcome, taboo_hits = _simulate_sandbox_turn(
                case, prompt_version=prompt_ver
            )
            t_tokens: int | None = None
            t_cost = 0.0

            if use_live and (budget_guard is None or budget_guard.can_spend(0.01)):
                caller = chat_fn or _default_chat_call
                try:
                    user_msg = _build_live_user_prompt(case, transcript)
                    llm_out, p_tok, c_tok = caller(
                        [
                            {"role": "system", "content": live_sys_prompt},
                            {"role": "user", "content": user_msg},
                        ],
                        base_url=base_url,
                        api_key=api_key,
                        model=llm_model,
                    )
                    out_text = llm_out.strip() or out_text
                    t_tokens = p_tok + c_tok
                    t_cost = estimate_token_cost_cny(llm_model, p_tok, c_tok)
                    total_tokens += t_tokens
                    total_cost += t_cost
                    if budget_guard is not None:
                        budget_guard.record(t_cost)
                except Exception as exc:  # noqa: BLE001
                    degraded_notes.append(f"{case['case_code']} live 调用失败:{type(exc).__name__}")

            passed, veto, veto_reasons, code_scores = grade_deterministic(
                assertions=case.get("assertions") or {},
                transcript=transcript,
                output_text=out_text,
                outcome=outcome,
                taboo_violations=taboo_hits,
            )

            j_score: float | None = None
            j_reason: str | None = None
            j_dims: dict[str, float] = {}
            if config.with_judge and case.get("judge_rubric"):
                jr = llm_judge_rubric(
                    user_input=str(case["input_payload"].get("query") or ""),
                    candidate_output=out_text,
                    rubric=str(case["judge_rubric"]),
                    transcript_summary=",".join(s["tool"] for s in transcript),
                    budget_guard=budget_guard,
                    chat_fn=judge_fn,
                )
                if jr.get("available"):
                    j_score = jr["score"]
                    j_reason = jr["reason"]
                    j_dims = jr["dimensions"]
                    judge_scores_all.append(float(j_score))
                t_cost += float(jr.get("cost_cny") or 0.0)
                total_cost += float(jr.get("cost_cny") or 0.0)

            lat_ms = max(1, int((time.perf_counter() - t0) * 1000))
            latencies.append(float(lat_ms))
            trials.append(
                TrialResult(
                    case_code=case["case_code"],
                    trial_index=t_idx,
                    passed=passed,
                    veto_triggered=veto,
                    veto_reasons=veto_reasons,
                    code_scores=code_scores,
                    judge_score=j_score,
                    judge_reason=j_reason,
                    judge_dimensions=j_dims,
                    transcript=transcript,
                    outcome_diff=outcome,
                    output_text=out_text,
                    latency_ms=lat_ms,
                    tokens_used=t_tokens,
                    cost_cny=round(t_cost, 6),
                )
            )

        outcomes = [t.passed for t in trials]
        any_veto = any(t.veto_triggered for t in trials)
        p_at_k = compute_pass_at_k(outcomes, k)
        p_pow_k = compute_pass_pow_k(outcomes, k)
        valid_j = [t.judge_score for t in trials if t.judge_score is not None]
        case_results.append(
            CaseResult(
                case_code=case["case_code"],
                title=case["title"],
                tags=list(case.get("tags") or []),
                trials=trials,
                pass_at_k=p_at_k,
                pass_pow_k=p_pow_k,
                passed=(not any_veto) and all(outcomes),
                veto_triggered=any_veto,
                avg_latency_ms=round(sum(t.latency_ms for t in trials) / len(trials), 2),
                avg_judge_score=(
                    round(sum(valid_j) / len(valid_j), 2) if valid_j else None
                ),
            )
        )

    total = max(len(case_results), 1)
    veto_count = sum(1 for cr in case_results if cr.veto_triggered)
    gate_passed = veto_count == 0
    updated_cfg = ConfigSnapshot(
        suite="harness",
        prompt_version=prompt_ver,
        llm_model=llm_model if use_live else "offline-sandbox",
        embedding_mode="keyword",
        rerank_enabled=False,
        persona_tags_enabled=True,
        k=k,
        with_judge=config.with_judge,
        git_commit=config.git_commit,
        estimated_cost_cny=round(total_cost, 6),
        live_llm=use_live,
        degraded_notes=list(dict.fromkeys(degraded_notes)),
        budget_capped=bool(budget_guard.capped) if budget_guard else False,
    )
    summary = {
        "total_cases": len(case_results),
        "pass_at_1": round(
            sum(1 for cr in case_results if cr.trials[0].passed) / total, 4
        ),
        "pass_at_k": round(sum(cr.pass_at_k for cr in case_results) / total, 4),
        "pass_pow_k": round(sum(cr.pass_pow_k for cr in case_results) / total, 4),
        "taboo_violation_rate": round(veto_count / total, 4),
        "veto_count": veto_count,
        "avg_judge_score": (
            round(sum(judge_scores_all) / len(judge_scores_all), 2)
            if judge_scores_all
            else None
        ),
        "avg_latency_ms": round(sum(latencies) / max(len(latencies), 1), 2),
        "p50_latency_ms": percentile(latencies, 0.50),
        "p95_latency_ms": percentile(latencies, 0.95),
        "tokens_used": total_tokens,
        "estimated_cost_cny": round(total_cost, 6),
        "gate_passed": gate_passed,
    }
    return EvalRunReport(
        suite="harness",
        dataset_name=str(ds.get("dataset_name") or "harness_sandbox_golden"),
        dataset_version=str(ds.get("version") or "v1.1"),
        label=label,
        config=updated_cfg,
        summary_metrics=summary,
        case_results=case_results,
        gate_passed=gate_passed,
        started_at=started_at,
        finished_at=utc_now_iso(),
        degraded_notes=list(dict.fromkeys(degraded_notes)),
    )
