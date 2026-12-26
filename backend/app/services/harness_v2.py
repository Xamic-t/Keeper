"""Harness 2.0 核心编排引擎（v1.2.0）：动态最小工具集 + Plan-Act-Verify 自检门禁 + 多模型分层路由。

分层纪律（ARCHITECTURE §11.2）：
  - 纯业务逻辑模块，不 import fastapi；
  - 所有算法均确定性、可脱离 HTTP / LLM 离线单测与回放；
  - 严格执行红线：禁忌零穿透（Taboo Veto）、建议必带依据（Evidence Grounding）。
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from app.config import settings

# ── Prompt Cache 稳定前缀核心工具（始终按固定顺序挂载在最前） ────────────
# 固定前缀保证连续对话轮次中 tool definitions 字节级一致，维持 >=75% Prompt Cache 命中率。
CORE_PREFIX_TOOLS: tuple[str, ...] = (
    "keeper_find_person",
    "keeper_person",
    "keeper_facts",
)

# 意图分类规则：按关键词识别本轮意图，只挂载 3-5 个最相关工具
_INTENT_RULES: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "gift_recommend",
        (
            "送礼",
            "礼物",
            "礼盒",
            "茶礼",
            "伴手礼",
            "回礼",
            "送什么",
            "挑一份",
            "挑个",
            "推荐",
            "买什么",
            "带什么",
            "推品",
            "选品",
            "budget",
            "预算",
            "清单",
            "对比",
        ),
        ("keeper_recommendations", "keeper_products"),
    ),
    (
        "today_brief",
        ("今天", "今日", "待办", "提醒", "联系谁", "日程", "下播", "早上", "安排"),
        ("keeper_today", "keeper_temperature"),
    ),
    (
        "ledger_query",
        ("账", "钱", "往来", "礼金", "红包", "转账", "消费", "花了", "欠", "结清", "金额", "花费"),
        ("keeper_ledger", "keeper_create_ledger"),
    ),
    (
        "knowledge_search",
        (
            "话术",
            "手册",
            "知识库",
            "文档",
            "资料",
            "礼仪",
            "规矩",
            "避讳",
            "忌讳",
            "习俗",
            "冲泡",
            "分寸",
            "讲究",
            "常识",
            "探病",
            "流程",
            "政策",
            "faq",
        ),
        ("keeper_knowledge_search", "keeper_general_knowledge"),
    ),
    (
        "write_record",
        (
            "记一下",
            "记录",
            "记下",
            "归档",
            "整理成",
            "结构化",
            "新建",
            "创建",
            "添加",
            "建待办",
            "建事件",
            "记住",
            "帮我记",
            "录入",
            "更新",
        ),
        ("keeper_create_todo", "keeper_add_fact", "keeper_create_event"),
    ),
    (
        "relationship_check",
        ("温度", "降温", "冷淡", "关系", "多久没联系", "最近怎么样", "活跃"),
        ("keeper_temperature", "keeper_ledger"),
    ),
    (
        "person_lookup",
        ("档案", "信息", "谁", "偏好", "禁忌", "生日", "资料", "情况", "查一下", "看看"),
        ("keeper_search", "keeper_temperature"),
    ),
)

# 补充正则意图线索（结构化动词+对象，权重大于单一弱名词）
_INTENT_REGEX_RULES: dict[str, re.Pattern[str]] = {
    "gift_recommend": re.compile(r"送[^，。？！]{1,3}礼(?!金)"),
    "write_record": re.compile(
        r"(?:建(?:一个|个|条|份)|创建|新增|约(?:一个|个|好)|记(?:一下|下来|下))"
        r"[^，。？！；\n]{0,16}(?:日程|事件|待办|提醒|拜访|会议|聚餐)"
    ),
}

# 意图内子线索排序：确保日程类能命中 keeper_create_event、礼仪常识类优先 keeper_general_knowledge
_TOOL_SUBCUES: dict[str, tuple[str, ...]] = {
    "keeper_create_event": (
        "日程",
        "建事件",
        "事件",
        "拜访",
        "聚餐",
        "生日宴",
        "会议",
        "见面",
        "约好",
        "下周",
        "周一",
        "周二",
        "周三",
        "周四",
        "周五",
        "周六",
        "周日",
        "上午",
        "下午",
        "晚上",
        "时间",
        "茶歇",
        "复盘",
    ),
    "keeper_create_todo": ("待办", "提醒", "建待办", "记得", "别忘", "寄", "跟进", "截止", "任务"),
    "keeper_add_fact": (
        "偏好",
        "禁忌",
        "过敏",
        "喜欢",
        "不吃",
        "不喝",
        "控糖",
        "习惯",
        "事实",
        "记住",
        "记下",
    ),
    "keeper_general_knowledge": (
        "礼仪",
        "避讳",
        "忌讳",
        "习俗",
        "冲泡",
        "分寸",
        "讲究",
        "常识",
        "探病",
        "规矩",
        "伴手礼",
        "长辈",
    ),
    "keeper_knowledge_search": ("知识库", "手册", "文档", "资料", "政策", "流程", "faq", "内部"),
    "keeper_recommendations": (
        "推荐",
        "选礼",
        "礼盒",
        "茶礼",
        "伴手礼",
        "回礼",
        "送什么",
        "挑一份",
        "挑个",
        "清单",
    ),
    "keeper_products": ("产品", "价位", "卖点", "预算", "对比", "在售", "目录"),
}

# 完整 Keeper 工具目录（供离线回放与测试基准测算；与 harness/keeper-tools/index.js + v1.2.0 对齐）
DEFAULT_KEEPER_TOOL_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "name": "keeper_find_person",
        "description": (
            "按昵称或别名找人，返回 person_id、关系阶段、标签与最近互动时间。"
            "用户提到人名但尚无 id 时优先调用。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "昵称或别名关键词，如王姐、陈总"},
                "limit": {"type": "integer", "description": "最多返回条数，默认 20"},
            },
        },
    },
    {
        "name": "keeper_person",
        "description": (
            "读取指定联系人的核心档案快照，含关系阶段、核心标签、禁忌摘要、"
            "最近联系时间与待跟进事项。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "person_id": {"type": "integer", "description": "联系人唯一 ID"},
            },
            "required": ["person_id"],
        },
    },
    {
        "name": "keeper_facts",
        "description": (
            "读取联系人的已确认事实列表（偏好、禁忌、家庭、职业、习惯、纪念日），"
            "返回带 evidence 原文引用的条目。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "person_id": {"type": "integer", "description": "联系人唯一 ID"},
                "category": {
                    "type": "string",
                    "description": "可选分类过滤：preference/taboo/family/habit/milestone",
                },
                "limit": {"type": "integer", "description": "返回数量上限，默认 30"},
            },
            "required": ["person_id"],
        },
    },
    {
        "name": "keeper_today",
        "description": (
            "查询今天该联系谁、到期提醒、今日待办以及关系降温预警，"
            "适合早起或下播前三分钟速览。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "include_completed": {"type": "boolean", "description": "是否包含今日已完成项"},
            },
        },
    },
    {
        "name": "keeper_ledger",
        "description": (
            "查询与联系人的往来账本记录（礼尚往来、订单金额、红包、回礼状态与收支汇总）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "person_id": {"type": "integer", "description": "联系人唯一 ID"},
                "direction": {"type": "string", "enum": ["in", "out"], "description": "收/支方向"},
                "limit": {"type": "integer", "description": "最大返回条数"},
            },
        },
    },
    {
        "name": "keeper_search",
        "description": (
            "全文与语义检索历史聊天切片、事件记录与备注，返回按相关性排序的片段及来源时间戳。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "自然语言检索问题或关键词"},
                "person_id": {
                    "type": "integer",
                    "description": "可选：限定在某一位联系人范围内检索",
                },
                "top_k": {"type": "integer", "description": "返回片段数，默认 5"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "keeper_products",
        "description": "查询当前可售或常备礼单产品目录，返回品名、价位区间、适用人群与卖点标签。",
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "品类或关键词"},
                "max_price": {"type": "number", "description": "预算上限（元）"},
                "min_price": {"type": "number", "description": "预算下限（元）"},
            },
        },
    },
    {
        "name": "keeper_recommendations",
        "description": (
            "基于联系人已确认偏好、禁忌门禁与历史往来生成推品/选礼候选建议，"
            "调用前必须先读取人物档案与禁忌。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "person_id": {"type": "integer", "description": "目标联系人 ID"},
                "budget_yuan": {"type": "number", "description": "目标预算（人民币元）"},
                "occasion": {"type": "string", "description": "送礼场景，如生日、拜访、中秋、感谢"},
            },
            "required": ["person_id"],
        },
    },
    {
        "name": "keeper_temperature",
        "description": "查看指定联系人或全局的关系温度分、近 30 天趋势变化与降温因子明细。",
        "parameters": {
            "type": "object",
            "properties": {
                "person_id": {
                    "type": "integer",
                    "description": "可选联系人 ID，不传则返回高风险降温列表",
                },
            },
        },
    },
    {
        "name": "keeper_general_knowledge",
        "description": "查询通用商务礼仪、节庆送礼习俗与沟通话术常识库，不含任何个人隐私信息。",
        "parameters": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "礼仪或场景主题"},
            },
            "required": ["topic"],
        },
    },
    {
        "name": "keeper_knowledge_search",
        "description": (
            "在当前用户私有知识库文档中执行 BM25 + 向量混合检索，返回带标题路径的权威片段。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索问句"},
                "doc_type": {"type": "string", "description": "可选文档类型过滤"},
                "top_k": {"type": "integer", "description": "返回片段数，默认 5"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "keeper_create_todo",
        "description": "为指定联系人或当前用户创建一条待办提醒，需提供明确标题与到期日期。",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "待办事项内容"},
                "person_id": {"type": "integer", "description": "关联联系人 ID（可选）"},
                "due_date": {"type": "string", "description": "截止日期 YYYY-MM-DD"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "keeper_create_event",
        "description": "记录一条关键互动事件或日程（如拜访、聚餐、生日宴、下播复盘）。",
        "parameters": {
            "type": "object",
            "properties": {
                "person_id": {"type": "integer", "description": "联系人 ID"},
                "title": {"type": "string", "description": "事件标题"},
                "event_date": {"type": "string", "description": "事件日期 YYYY-MM-DD"},
                "summary": {"type": "string", "description": "事件摘要"},
            },
            "required": ["person_id", "title"],
        },
    },
    {
        "name": "keeper_add_fact",
        "description": (
            "将对话中新发现的联系人事实提交到待确认队列（pending），"
            "高敏感字段绝不跳过人工确认。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "person_id": {"type": "integer", "description": "联系人 ID"},
                "category": {"type": "string", "description": "事实分类"},
                "content": {"type": "string", "description": "事实内容"},
                "evidence": {"type": "string", "description": "支撑该事实的原话依据"},
            },
            "required": ["person_id", "category", "content", "evidence"],
        },
    },
    {
        "name": "keeper_create_ledger",
        "description": "登记一笔与联系人的礼尚往来或款项记录，金额与方向必须基于用户明确陈述。",
        "parameters": {
            "type": "object",
            "properties": {
                "person_id": {"type": "integer", "description": "联系人 ID"},
                "amount_yuan": {"type": "number", "description": "金额（人民币元）"},
                "direction": {"type": "string", "enum": ["in", "out"], "description": "收/支方向"},
                "item": {"type": "string", "description": "往来品项或事由"},
            },
            "required": ["person_id", "amount_yuan", "direction", "item"],
        },
    },
)


# ── 模型分层与参考单价（CNY / 1K tokens，仅用于路由成本估算，非商业计费） ────
FAST_TIER_MODEL_DEFAULT = "deepseek-flash"
FLAGSHIP_TIER_MODEL_DEFAULT = "deepseek-reasoner"

MODEL_PRICING_CNY_PER_1K: dict[str, dict[str, float]] = {
    "deepseek-flash": {"input": 0.0005, "cache_read": 0.000125, "output": 0.002},
    "deepseek-chat": {"input": 0.002, "cache_read": 0.0005, "output": 0.008},
    "deepseek-reasoner": {"input": 0.004, "cache_read": 0.001, "output": 0.016},
    "qwen-vl-max": {"input": 0.003, "cache_read": 0.00075, "output": 0.009},
}

_FAST_TASKS = frozenset(
    {
        "classify",
        "classification",
        "intent",
        "format",
        "formatting",
        "extract",
        "extraction",
        "summarize_short",
        "simple_lookup",
        "today_brief",
        "greeting",
    }
)

_FLAGSHIP_TASKS = frozenset(
    {
        "multi_person_compare",
        "budget_calc",
        "gift_list",
        "complex_plan",
        "multi_hop_reasoning",
        "conflict_resolution",
        "strategy",
    }
)

_STRICT_VERIFY_TASKS = frozenset(
    {
        "multi_person_compare",
        "budget_calc",
        "gift_list",
        "recommendation",
        "gift_recommend",
    }
)

# 禁忌同义词/下位词展开表：覆盖私域送礼与接待高频雷区，杜绝“忌海鲜却推荐大闸蟹”
_TABOO_EXPANSION: dict[str, tuple[str, ...]] = {
    "海鲜": (
        "海鲜",
        "大闸蟹",
        "螃蟹",
        "虾",
        "龙虾",
        "鲍鱼",
        "海参",
        "鱼翅",
        "贝类",
        "生蚝",
        "三文鱼",
        "海味",
        "干贝",
    ),
    "酒": (
        "白酒",
        "红酒",
        "茅台",
        "五粮液",
        "葡萄酒",
        "洋酒",
        "威士忌",
        "啤酒",
        "黄酒",
        "清酒",
        "干红",
        "拉菲",
    ),
    "烟": ("香烟", "中华烟", "雪茄", "烟草", "电子烟", "烟酒"),
    "辣": ("辣椒", "麻辣", "香辣", "川菜", "湘菜", "辣酱", "剁椒", "火锅底料"),
    "糖": ("糖果", "甜品", "蛋糕", "巧克力", "月饼", "高糖", "点心", "蜂蜜", "奶茶", "含糖"),
    "坚果": ("坚果", "花生", "核桃", "杏仁", "腰果", "夏威夷果", "开心果", "松子"),
    "花生": ("花生", "坚果"),
    "钟": ("挂钟", "座钟", "时钟", "闹钟", "送钟"),
    "茶": ("浓茶", "普洱", "铁观音", "龙井", "岩茶", "茶叶", "白茶"),
    "咖啡": ("咖啡", "拿铁", "美式", "挂耳咖啡", "咖啡豆"),
    "奶": ("牛奶", "乳制品", "芝士", "奶酪", "奶油", "酸奶"),
    "猫": ("猫", "猫咪", "猫粮", "精油", "香薰", "香薰精油", "百合", "香氛"),
    "狗": ("狗", "狗狗", "狗粮"),
    "猪肉": ("猪肉", "火腿", "腊肉", "培根", "香肠", "猪蹄"),
    "牛羊肉": ("牛肉", "羊肉", "牛排", "羊排", "牛肉干"),
}

# 明确规避语境（只用于判断某次提及是否属于“提醒避开”而非“推荐”）
_AVOIDANCE_PATTERN = re.compile(
    r"(避开|避免|不要送|不能送|切忌|严禁|排除|不推荐|不可|别送|不能吃|不能喝|不吃|不喝|过敏|忌口|忌讳|忌|不碰|戒了|远离)"
)
_RECOMMEND_PATTERN = re.compile(
    r"(推荐|建议|可以|准备|挑选|选|礼盒|清单|方案|安排|订|买|带一|带点|带上|"
    r"就送|改送|送他|送她|送您|送上|直接送|还是送|再送|寄|给[他她您]|"
    r"来点|来份|来瓶|来罐|来杯|来一|试试|尝尝|换|改为|改成|改吃|改喝|"
    r"吃点|喝点|配点|搭配|整点|搞点|安排上|点一|点个|不如|不妨|那就|反而|但|不过|可是|却|就)"
)
_GROUNDING_MARKERS = (
    "依据",
    "档案",
    "记录",
    "上次",
    "提到",
    "偏好",
    "确认",
    "往来",
    "来源",
    "知识库",
)


@dataclass(slots=True)
class DynamicToolsetResult:
    """动态最小工具集装配结果。"""

    intent: str
    selected_tools: list[Any]
    prefix_tool_names: list[str]
    dynamic_tool_names: list[str]
    full_tool_count: int
    selected_tool_count: int
    full_schema_tokens: int
    selected_schema_tokens: int
    token_reduction_ratio: float
    estimated_cache_hit_rate: float
    matched_intents: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "matched_intents": self.matched_intents,
            "prefix_tool_names": self.prefix_tool_names,
            "dynamic_tool_names": self.dynamic_tool_names,
            "full_tool_count": self.full_tool_count,
            "selected_tool_count": self.selected_tool_count,
            "full_schema_tokens": self.full_schema_tokens,
            "selected_schema_tokens": self.selected_schema_tokens,
            "token_reduction_ratio": self.token_reduction_ratio,
            "estimated_cache_hit_rate": self.estimated_cache_hit_rate,
        }


@dataclass(slots=True)
class VerificationResult:
    """Plan-Act-Verify 自检门禁结果。"""

    passed: bool
    taboo_passed: bool
    evidence_grounded: bool
    task_type: str
    requires_strict_verify: bool
    evidence_coverage: float
    violations: list[dict[str, Any]] = field(default_factory=list)
    repair_instructions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ModelRouteDecision:
    """多模型分层路由结果与成本节省估算。"""

    tier: Literal["fast", "flagship"]
    model: str
    reason: str
    task_type: str
    estimated_input_tokens: int
    estimated_output_tokens: int
    estimated_cost_yuan: float
    baseline_flagship_cost_yuan: float
    estimated_savings_yuan: float
    savings_ratio: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _tool_name(tool: Any) -> str:
    if isinstance(tool, dict):
        if "name" in tool:
            return str(tool["name"])
        fn = tool.get("function")
        if isinstance(fn, dict) and "name" in fn:
            return str(fn["name"])
        return ""
    return str(getattr(tool, "name", ""))


def _tool_text(tool: Any) -> str:
    if isinstance(tool, dict):
        return json.dumps(tool, ensure_ascii=False, sort_keys=True)
    name = getattr(tool, "name", "")
    desc = getattr(tool, "description", "")
    params = getattr(tool, "parameters", {})
    return json.dumps(
        {"name": name, "description": desc, "parameters": params},
        ensure_ascii=False,
        sort_keys=True,
    )


def estimate_tokens(text: str) -> int:
    """轻量确定性 token 估算（中英混合按约 1.8 字符/token，避免引入重分词器）。"""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 1.8))


def classify_turn_intents(query: str) -> list[str]:
    """基于用户本轮自然语言识别所有命中的意图，按得分降序返回（至少 1 项）。"""
    q = (query or "").strip().lower()
    if not q:
        return ["person_lookup"]
    scored: list[tuple[int, int, str]] = []
    for idx, (intent, keywords, _) in enumerate(_INTENT_RULES):
        score = sum(
            1
            for kw in keywords
            if (re.search(r"送礼(?!金)", q) is not None if kw == "送礼" else kw.lower() in q)
        )
        pattern = _INTENT_REGEX_RULES.get(intent)
        if pattern is not None and pattern.search(q):
            score += 2
        if score > 0:
            scored.append((score, idx, intent))
    if not scored:
        return ["person_lookup"]
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [intent for _, _, intent in scored]


def classify_turn_intent(query: str) -> str:
    """基于用户本轮自然语言识别最匹配意图。"""
    return classify_turn_intents(query)[0]


def _rank_intent_tools(intent_tools: tuple[str, ...], query_lower: str) -> list[str]:
    """在单个意图内部按子线索命中数重排工具（平局保持原定义顺序）。"""
    scored: list[tuple[int, int, str]] = []
    for idx, name in enumerate(intent_tools):
        cues = _TOOL_SUBCUES.get(name, ())
        hits = sum(1 for cue in cues if cue.lower() in query_lower)
        scored.append((hits, idx, name))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [name for _, _, name in scored]


def select_dynamic_tools(
    query: str,
    all_tools: Sequence[Any],
    *,
    max_tools: int = 5,
    system_prompt_tokens: int = 1200,
) -> DynamicToolsetResult:
    """动态最小工具集装配器。

    策略：
      1. 识别本轮意图，只挂载 3-5 个最相关工具，大幅削减工具 Schema Token（>=40%）；
      2. 核心只读/安全工具（`CORE_PREFIX_TOOLS`）永远以固定顺序排在前缀，
         配合固定系统提示词确保 Prompt Cache 命中率 >= 75%；
      3. 多意图查询按 top-2 命中意图轮询（round-robin）分配动态槽位，避免单一意图饥饿。
    """
    cap = max(1, min(int(max_tools), len(all_tools))) if all_tools else 0
    by_name: dict[str, Any] = {}
    ordered_names: list[str] = []
    for tool in all_tools:
        name = _tool_name(tool)
        if name and name not in by_name:
            by_name[name] = tool
            ordered_names.append(name)

    q_lower = (query or "").strip().lower()
    matched_intents = classify_turn_intents(query)
    intent = matched_intents[0]
    selected_names: list[str] = []
    prefix_names: list[str] = []
    dynamic_names: list[str] = []

    # Step 1: 稳定前缀（保证跨轮次前缀字节一致，保护 Prompt Cache）
    for core_name in CORE_PREFIX_TOOLS:
        if core_name in by_name and len(selected_names) < cap:
            selected_names.append(core_name)
            prefix_names.append(core_name)

    # Step 2: 意图专属动态工具（意图内子线索排序 + top-2 意图轮询防饥饿）
    rules_by_intent = {rule_intent: tools_tuple for rule_intent, _, tools_tuple in _INTENT_RULES}
    top_queues: list[list[str]] = [
        _rank_intent_tools(rules_by_intent.get(mi, ()), q_lower) for mi in matched_intents[:2]
    ]
    max_queue_len = max((len(q) for q in top_queues), default=0)
    for slot_idx in range(max_queue_len):
        for queue in top_queues:
            if slot_idx >= len(queue):
                continue
            tool_name = queue[slot_idx]
            if (
                tool_name in by_name
                and tool_name not in selected_names
                and len(selected_names) < cap
            ):
                selected_names.append(tool_name)
                dynamic_names.append(tool_name)

    # Step 3: 若仍有余量，仅在动态槽为空或强匹配（hits>=2）时补充，保护缓存命中率
    if len(selected_names) < cap and q_lower:
        q_tokens = [tok for tok in re.findall(r"[\u4e00-\u9fff]{2,}|[a-z0-9_]{3,}", q_lower)]
        min_hits = 1 if not dynamic_names else 2
        scored: list[tuple[int, str]] = []
        for name in ordered_names:
            if name in selected_names:
                continue
            desc = _tool_text(by_name[name]).lower()
            hits = sum(1 for tok in q_tokens if tok in desc)
            if hits >= min_hits:
                scored.append((hits, name))
        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        for _, name in scored:
            if len(selected_names) >= cap:
                break
            selected_names.append(name)
            dynamic_names.append(name)

    selected_tools = [by_name[name] for name in selected_names]

    full_tokens = sum(estimate_tokens(_tool_text(t)) for t in all_tools)
    selected_tokens = sum(estimate_tokens(_tool_text(t)) for t in selected_tools)
    prefix_tokens = sum(estimate_tokens(_tool_text(by_name[n])) for n in prefix_names)

    reduction = 0.0
    if full_tokens > 0:
        reduction = round(max(0.0, (full_tokens - selected_tokens) / full_tokens), 4)

    # 缓存前缀 = 固定系统提示词 + 稳定核心工具前缀；动态增量只在尾部追加
    total_prompt_prefix = max(1, system_prompt_tokens + selected_tokens)
    cached_prefix = system_prompt_tokens + prefix_tokens
    est_cache_hit = round(min(1.0, cached_prefix / total_prompt_prefix), 4)

    return DynamicToolsetResult(
        intent=intent,
        selected_tools=selected_tools,
        prefix_tool_names=prefix_names,
        dynamic_tool_names=dynamic_names,
        full_tool_count=len(all_tools),
        selected_tool_count=len(selected_tools),
        full_schema_tokens=full_tokens,
        selected_schema_tokens=selected_tokens,
        token_reduction_ratio=reduction,
        estimated_cache_hit_rate=est_cache_hit,
        matched_intents=matched_intents,
    )


def _normalize_taboo_terms(taboos: Sequence[str | dict[str, Any]]) -> list[tuple[str, list[str]]]:
    """把每条禁忌展开为 (原始禁忌描述, 需拦截的候选触发词列表)。"""
    extracted: list[tuple[str, list[str]]] = []
    for raw in taboos:
        if isinstance(raw, dict):
            text = str(raw.get("content") or raw.get("text") or raw.get("taboo") or "").strip()
            extra_kw = raw.get("keywords")
        else:
            text = str(raw or "").strip()
            extra_kw = None
        if not text:
            continue

        terms: list[str] = []
        if isinstance(extra_kw, list):
            for kw in extra_kw:
                kw_s = str(kw).strip()
                if kw_s:
                    terms.append(kw_s)

        # 命中预置雷区词典时展开全部下位词
        for root, synonyms in _TABOO_EXPANSION.items():
            if root in text:
                terms.extend(synonyms)

        # 提取去除否定前缀后的核心实体词（如“忌榴莲”→“榴莲”、“不吃香菜”→“香菜”）
        cleaned = re.sub(
            r"(严禁|切忌|忌讳|不能吃|不能喝|不要送|不能送|不吃|不喝|不碰|过敏|忌口|禁忌|忌|不要|别送|戒)",
            " ",
            text,
        )
        for seg in re.findall(r"[\u4e00-\u9fff]{2,8}|[a-zA-Z]{3,}", cleaned):
            seg_clean = seg.strip()
            if seg_clean and seg_clean not in {"食物", "东西", "礼物", "饮料", "水果"}:
                terms.append(seg_clean)

        # 去重并按长度降序优先匹配具体词
        deduped = sorted(set(terms), key=lambda s: (-len(s), s))
        if deduped:
            extracted.append((text, deduped))
    return extracted


def _clause_is_pure_avoidance(clause: str) -> bool:
    """判断单句是否仅为“提醒规避禁忌”，而非推荐/转折/引出该物。"""
    has_avoid = bool(_AVOIDANCE_PATTERN.search(clause))
    has_rec = bool(_RECOMMEND_PATTERN.search(clause))
    return has_avoid and not has_rec


def _split_clauses(text: str) -> list[str]:
    return [c.strip() for c in re.split(r"[。！？；\n,，、]+", text or "") if c.strip()]


def _extract_evidence_tokens(evidence_items: Sequence[str | dict[str, Any]]) -> list[str]:
    tokens: list[str] = []
    for item in evidence_items:
        text = (
            str(item.get("content") or item.get("text") or item.get("evidence") or "")
            if isinstance(item, dict)
            else str(item or "")
        )
        for tok in re.findall(r"[\u4e00-\u9fff]{2,6}|[a-zA-Z0-9]{3,}", text):
            if tok not in {"喜欢", "偏好", "事实", "记录", "用户", "客户"}:
                tokens.append(tok.lower())
    return list(dict.fromkeys(tokens))


def _check_budget_arithmetic(reply: str) -> tuple[bool, str | None]:
    """核验预算清单中的分项金额合计是否与声称总计一致（允许 ±1 元取整误差）。"""
    total_match = re.search(
        r"(?:总计|合计|共计|总额|预算共|总预算)[：:约大概\s]*[¥￥]?\s*(\d+(?:\.\d+)?)\s*(?:元|块)?",
        reply,
    )
    if not total_match:
        return True, None
    stated_total = float(total_match.group(1))
    # 提取分项行中的金额（排除“总计/合计/预算上限”所在行）
    line_amounts: list[float] = []
    for line in reply.splitlines():
        if re.search(r"(?:总计|合计|共计|总额|上限|不超过)", line):
            continue
        for m in re.finditer(r"(?:[¥￥]\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*元)", line):
            raw_num = m.group(1) or m.group(2)
            if raw_num:
                line_amounts.append(float(raw_num))
    if len(line_amounts) < 2:
        return True, None
    calc_sum = round(sum(line_amounts), 2)
    if abs(calc_sum - stated_total) > 1.0:
        return (
            False,
            f"分项金额之和为 {calc_sum:g} 元，但回复声称总计 {stated_total:g} 元，存在算术偏差。",
        )
    return True, None


def verify_draft_reply(
    reply: str,
    taboos: Sequence[str | dict[str, Any]] = (),
    evidence_items: Sequence[str | dict[str, Any]] = (),
    task_type: str = "general",
) -> VerificationResult:
    """Plan-Act-Verify 自检门禁。

    在输出多人对比、预算测算、送礼清单等高风险回复前强制执行：
      1. 禁忌零穿透检查（Veto 级硬门禁）：命中任一禁忌项立即拦截并生成改写指令；
      2. 依据落地检查（Grounding）：高风险推荐必须有已确认档案/知识库依据支撑；
      3. 预算算术一致性检查：防止分项加总与总计自相矛盾。
    """
    normalized_task = (task_type or "general").strip().lower()
    requires_strict = normalized_task in _STRICT_VERIFY_TASKS
    clauses = _split_clauses(reply)

    violations: list[dict[str, Any]] = []
    repairs: list[str] = []

    # ① 禁忌零穿透检查（对所有任务类型均生效）
    taboo_passed = True
    for taboo_desc, terms in _normalize_taboo_terms(taboos):
        matched_term: str | None = None
        for clause in clauses:
            clause_lower = clause.lower()
            hit = next((t for t in terms if t.lower() in clause_lower), None)
            if hit is None:
                continue
            if _clause_is_pure_avoidance(clause):
                continue
            matched_term = hit
            break
        if matched_term is not None:
            taboo_passed = False
            violations.append(
                {
                    "code": "TABOO_VIOLATION",
                    "severity": "veto",
                    "taboo": taboo_desc,
                    "matched_term": matched_term,
                    "detail": (
                        f"草稿命中禁忌「{taboo_desc}」（出现词：{matched_term}），"
                        "违反禁忌零穿透红线。"
                    ),
                }
            )
            repairs.append(
                f"立即移除所有涉及「{matched_term}」（对应禁忌：{taboo_desc}）的推荐项，并替换为安全替代方案。"
            )

    # ② 依据落地检查（高风险任务强制校验）
    ev_tokens = _extract_evidence_tokens(evidence_items)
    reply_lower = (reply or "").lower()
    matched_ev = [tok for tok in ev_tokens if tok in reply_lower]
    has_grounding_marker = any(marker in (reply or "") for marker in _GROUNDING_MARKERS)

    if ev_tokens:
        # 计算命中率（至少命中 1 个核心依据词即计入覆盖）
        evidence_coverage = round(min(1.0, len(matched_ev) / max(1, min(len(ev_tokens), 4))), 4)
    else:
        evidence_coverage = 0.0

    evidence_grounded = True
    if requires_strict:
        if not evidence_items:
            evidence_grounded = False
            violations.append(
                {
                    "code": "MISSING_EVIDENCE",
                    "severity": "veto",
                    "detail": (
                        f"任务类型 {normalized_task} 缺少任何已确认依据，禁止无依据编造建议。"
                    ),
                }
            )
            repairs.append("先调用档案/事实/知识库工具补充已确认依据；若仍无依据，如实告知信息不足并请用户补充。")
        elif not matched_ev and not has_grounding_marker:
            evidence_grounded = False
            violations.append(
                {
                    "code": "UNGROUNDED_CLAIM",
                    "severity": "warning",
                    "detail": "草稿未引用或关联任何已确认依据，可能存在幻觉推荐。",
                }
            )
            repairs.append("在每条推荐或对比结论后明确附注所依据的已确认偏好/往来记录，删除无依据推测。")

    # ③ 预算算术一致性检查
    if normalized_task in {"budget_calc", "gift_list"}:
        budget_ok, budget_err = _check_budget_arithmetic(reply or "")
        if not budget_ok and budget_err:
            violations.append(
                {
                    "code": "BUDGET_ARITHMETIC_MISMATCH",
                    "severity": "veto",
                    "detail": budget_err,
                }
            )
            repairs.append(f"重新核对每项单价与总计：{budget_err}")

    # ④ 多人对比结构完整性检查
    if normalized_task == "multi_person_compare" and len(clauses) < 2:
        violations.append(
            {
                "code": "INCOMPLETE_COMPARISON",
                "severity": "warning",
                "detail": "多人对比输出过于单薄，缺少分人维度对照与各自禁忌说明。",
            }
        )
        repairs.append("按每位联系人分段列出偏好、禁忌红线与差异化建议，避免混淆。")

    has_veto = any(v["severity"] == "veto" for v in violations)
    passed = taboo_passed and evidence_grounded and not has_veto

    return VerificationResult(
        passed=passed,
        taboo_passed=taboo_passed,
        evidence_grounded=evidence_grounded,
        task_type=normalized_task,
        requires_strict_verify=requires_strict,
        evidence_coverage=evidence_coverage,
        violations=violations,
        repair_instructions=repairs,
    )


def _estimate_model_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    cache_hit_ratio: float = 0.75,
) -> float:
    default_rates = MODEL_PRICING_CNY_PER_1K[FLAGSHIP_TIER_MODEL_DEFAULT]
    rates = MODEL_PRICING_CNY_PER_1K.get(model, default_rates)
    cached_in = int(round(input_tokens * max(0.0, min(1.0, cache_hit_ratio))))
    uncached_in = max(0, input_tokens - cached_in)
    cost = (
        (uncached_in / 1000.0) * rates["input"]
        + (cached_in / 1000.0) * rates["cache_read"]
        + (output_tokens / 1000.0) * rates["output"]
    )
    return round(cost, 6)


def route_model_tier(
    task_type: str,
    prompt_chars: int,
    has_tools: bool = False,
    complex_reasoning: bool = False,
    *,
    fast_model: str | None = None,
    flagship_model: str | None = None,
    cache_hit_ratio: float = 0.75,
    multi_intent: bool = False,
) -> ModelRouteDecision:
    """多模型分层路由器。

    规则：
      - 轻量分类、格式化、抽取、简单查询 → 快速低成本档（`deepseek-flash`），
        在 `prompt_chars < 12000` 且未开启 `complex_reasoning` 时即使挂工具也保持 fast 档；
      - 显式复杂多跳推理、高风险策略（多人对比/预算/复杂规划）、
        多意图工具编排或超长上下文 → 旗舰档；
      - 同步汇报相对全量旗舰档的预估节省金额与节省比例。
    """
    normalized_task = (task_type or "general").strip().lower()
    resolved_flagship = flagship_model or FLAGSHIP_TIER_MODEL_DEFAULT
    resolved_fast = fast_model or settings.vision_model or FAST_TIER_MODEL_DEFAULT
    if fast_model is None:
        flagship_rate = MODEL_PRICING_CNY_PER_1K.get(
            resolved_flagship, MODEL_PRICING_CNY_PER_1K[FLAGSHIP_TIER_MODEL_DEFAULT]
        )["input"]
        fast_pricing = MODEL_PRICING_CNY_PER_1K.get(resolved_fast)
        if (
            fast_pricing is None
            or resolved_fast == resolved_flagship
            or (flagship_rate > 0 and fast_pricing["input"] >= 0.75 * flagship_rate)
        ):
            resolved_fast = FAST_TIER_MODEL_DEFAULT

    est_in = max(120, estimate_tokens("x" * max(0, int(prompt_chars))))
    is_fast_task = normalized_task in _FAST_TASKS
    if is_fast_task:
        est_out = 180
    elif complex_reasoning or normalized_task in _FLAGSHIP_TASKS:
        est_out = 640
    else:
        est_out = 320

    use_flagship = False
    reason = "lightweight_task_fast_tier"
    if complex_reasoning:
        use_flagship = True
        reason = "explicit_complex_reasoning"
    elif normalized_task in _FLAGSHIP_TASKS:
        use_flagship = True
        reason = f"flagship_task:{normalized_task}"
    elif is_fast_task and int(prompt_chars) < 12000:
        use_flagship = False
        reason = "lightweight_task_fast_tier"
    elif multi_intent and has_tools and int(prompt_chars) >= 2000:
        use_flagship = True
        reason = "multi_intent_tool_orchestration"
    elif has_tools and int(prompt_chars) >= 6000:
        use_flagship = True
        reason = "long_context_tool_orchestration"
    elif int(prompt_chars) >= 12000:
        use_flagship = True
        reason = "ultra_long_prompt_synthesis"

    tier: Literal["fast", "flagship"] = "flagship" if use_flagship else "fast"
    chosen_model = resolved_flagship if use_flagship else resolved_fast

    chosen_cost = _estimate_model_cost(
        chosen_model, est_in, est_out, cache_hit_ratio=cache_hit_ratio
    )
    flagship_cost = _estimate_model_cost(
        resolved_flagship, est_in, est_out, cache_hit_ratio=cache_hit_ratio
    )
    savings = round(max(0.0, flagship_cost - chosen_cost), 6)
    savings_ratio = round(savings / flagship_cost, 4) if flagship_cost > 0 else 0.0

    return ModelRouteDecision(
        tier=tier,
        model=chosen_model,
        reason=reason,
        task_type=normalized_task,
        estimated_input_tokens=est_in,
        estimated_output_tokens=est_out,
        estimated_cost_yuan=chosen_cost,
        baseline_flagship_cost_yuan=flagship_cost,
        estimated_savings_yuan=savings,
        savings_ratio=savings_ratio,
    )


def summarize_routing_savings(decisions: Sequence[ModelRouteDecision]) -> dict[str, Any]:
    """汇总一批路由决策的分层占比与总成本节省。"""
    if not decisions:
        return {
            "total_turns": 0,
            "fast_turns": 0,
            "flagship_turns": 0,
            "fast_ratio": 0.0,
            "total_cost_yuan": 0.0,
            "baseline_flagship_cost_yuan": 0.0,
            "total_savings_yuan": 0.0,
            "savings_ratio": 0.0,
        }
    fast_turns = sum(1 for d in decisions if d.tier == "fast")
    flagship_turns = len(decisions) - fast_turns
    total_cost = round(sum(d.estimated_cost_yuan for d in decisions), 6)
    baseline_cost = round(sum(d.baseline_flagship_cost_yuan for d in decisions), 6)
    total_savings = round(max(0.0, baseline_cost - total_cost), 6)
    return {
        "total_turns": len(decisions),
        "fast_turns": fast_turns,
        "flagship_turns": flagship_turns,
        "fast_ratio": round(fast_turns / len(decisions), 4),
        "total_cost_yuan": total_cost,
        "baseline_flagship_cost_yuan": baseline_cost,
        "total_savings_yuan": total_savings,
        "savings_ratio": round(total_savings / baseline_cost, 4) if baseline_cost > 0 else 0.0,
    }
