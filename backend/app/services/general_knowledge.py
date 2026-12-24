"""通用知识库服务：内置送礼礼仪、茶酒知识、节令讲究、商务沟通与避雷常识。

设计约束（v1.1.0 模块 4）：
  1. 零外部重中间件、零网络依赖，纯 Python 离线确定性检索。
  2. 与私域客户档案（`persons` / `facts` / `ledger` / `vector_chunks`）物理隔离，
     用户咨询通用礼仪/茶酒/人情世故时无需绑定联系人即可直接调用回答。
  3. 不 import fastapi，可独立单测。
"""

from dataclasses import dataclass
from typing import Any

KNOWLEDGE_CATEGORIES: dict[str, str] = {
    "etiquette": "送礼礼仪",
    "tea_wine": "茶酒知识",
    "festival": "节令往来",
    "business_comm": "商务与人情沟通",
    "taboo_care": "特殊人群与避雷",
}


@dataclass(frozen=True, slots=True)
class KnowledgeEntry:
    code: str
    category: str
    title: str
    summary: str
    key_points: tuple[str, ...]
    avoid: tuple[str, ...]
    tags: tuple[str, ...]


_KNOWLEDGE_BASE: tuple[KnowledgeEntry, ...] = (
    KnowledgeEntry(
        code="gift_elders",
        category="etiquette",
        title="给长辈送礼的礼仪与尺度",
        summary="长辈重“实用、体面、寓意好”，轻浮夸包装与高糖高油食品。",
        key_points=(
            "优先选温和滋补、易入口、低糖或无糖的日常消耗品（如陈年白茶、无糖坚果礼、温润丝巾/保温器物）。",
            "双手递送，简单说清来意与心意，不要反复强调价格。",
            "拜访时间避开午休与晚餐高峰，提前一天确认对方是否在家。",
        ),
        avoid=("忌送钟表、雨伞、梨、黑白菊花等谐音不佳物件", "忌送过于花哨但无实用价值的小摆件"),
        tags=("长辈", "送礼", "拜访", "礼仪", "父母", "老人", "低糖", "茶礼"),
    ),
    KnowledgeEntry(
        code="gift_boss_or_lady",
        category="etiquette",
        title="给企业老板/老板娘送礼分寸",
        summary="不缺普通日用品，贵在“有审美品位、不添负担、显记得对方细节”。",
        key_points=(
            "老板偏重格调与场合实用（好茶、小众精品咖啡豆、高品质办公茶器、产地直供时令礼盒）。",
            "老板娘偏重精致感与家庭兼顾（低糖茶点、天然植物香薰、高品质丝织/护手礼盒，强调温和与体面）。",
            "卡片手写 2–3 句具体祝福，落点在近况或上次聊过的话题，避免群发套话。",
        ),
        avoid=("忌送廉价仿大牌或logo过大的礼品", "忌送需要复杂养护的宠物/大型绿植"),
        tags=("老板", "老板娘", "客户", "送礼", "商务", "精致", "香薰", "茶礼", "礼仪"),
    ),
    KnowledgeEntry(
        code="gift_business_visit",
        category="etiquette",
        title="初次商务拜访与金额尺度",
        summary="伴手礼讲“轻重适宜”，让对方收下无心理压力、又能留下好印象。",
        key_points=(
            "初次破冰伴手礼以“可分享、便携、有地方/品牌特色”为佳（如精品茶包、手工点心、单品挂耳咖啡）。",
            "办公室拜访优先选能与团队分享的独立小包装，避免让对方纠结带回家还是留公司。",
            "价格与当前合作阶段匹配：日常维护重高频轻礼，关键节点（签约/乔迁/中秋）重品质与完整礼盒感。",
        ),
        avoid=("忌首次见面送过于贵重、容易让人产生亏欠感的礼物", "忌当场拆封展示价格标签"),
        tags=("商务", "拜访", "破冰", "伴手礼", "金额", "尺度", "客户", "送礼"),
    ),
    KnowledgeEntry(
        code="gift_housewarming",
        category="etiquette",
        title="乔迁新居与搬家送礼讲究",
        summary="乔迁重“吉祥寓意、实用好收纳、风格百搭”，尽量不破坏对方家装调性。",
        key_points=(
            "优先选消耗型或百搭实用礼：精品茶叶礼盒、无火藤条香薰、高端餐具/茶具组合、好寓意水果礼篮。",
            "提前确认是否已经入住、家里有没有养宠物（有猫狗家庭慎选含特定精油的香薰）。",
            "祝福语重点落在“新居顺遂、安居乐业、烟火温暖”。",
        ),
        avoid=("忌送大型装饰画或强风格摆件（容易撞审美）", "忌送刀具、剪刀等尖锐物件"),
        tags=("乔迁", "搬家", "新居", "送礼", "香薰", "茶具", "礼仪"),
    ),
    KnowledgeEntry(
        code="gift_visit_patient",
        category="etiquette",
        title="探病与慰问的礼仪与禁忌",
        summary="探病的核心是“省心、不添乱、少打扰”，停留时间控制在 15–30 分钟。",
        key_points=(
            "优先选便于分享给陪护家属、常温耐放、清淡易消化的慰问品，或直接询问家属最需要什么。",
            "若对方不便见客，先发一条克制的关心消息并把物品交由前台/家人转交，不要强行进病房。",
            "说话语气平和温暖，避免过度追问病情细节或讲悲观案例。",
        ),
        avoid=("忌送香味浓烈的鲜花（易刺激呼吸道）", "忌送带刺、易碎或需立即冷藏的食物"),
        tags=("探病", "慰问", "生病", "住院", "礼仪", "水果", "禁忌", "关怀"),
    ),
    KnowledgeEntry(
        code="gift_new_mom",
        category="etiquette",
        title="宝妈与新生家庭送礼建议",
        summary="看望新生家庭时，别只顾着给宝宝买，照顾到妈妈本人的舒适与放松最加分。",
        key_points=(
            "给宝妈可送无咖啡因花草茶/温和饮品、无香或淡香护手霜、真丝眼罩、方便即食的低糖营养餐。",
            "给宝宝优先选大品牌基础消耗品（棉柔巾、纯棉口水巾、经典绘本），避免尺码不合的衣物。",
            "尽量避开满月前频繁上门，提前和家人约好短时间探望。",
        ),
        avoid=("忌送含酒精、强刺激精油或高糖补品", "忌随意亲吻或未经允许抱新生儿"),
        tags=("宝妈", "满月", "新生儿", "宝宝", "送礼", "产后", "礼仪"),
    ),
    KnowledgeEntry(
        code="tea_white_tea",
        category="tea_wine",
        title="白茶知识：特点、冲泡与送礼搭配",
        summary="白茶不炒不揉、自然萎凋，口感清甜温润，有“一年茶、三年药、七年宝”之说。",
        key_points=(
            "常见品类：白毫银针（鲜爽毫香，礼赠高阶）、白牡丹（清甜花香，日常送礼百搭）、寿眉（醇厚耐泡，老白茶适合秋冬煮饮）。",
            "冲泡建议：新白茶用 85–90℃ 水快出汤；三年以上老白茶可用 95–100℃ 水冲泡或小火慢煮。",
            "储存要点：避光、密封、防潮、无异味，切勿放冰箱或阳光直射。",
        ),
        avoid=("忌用浓香型茶罐混装（白茶极易吸味）", "空腹或严重失眠者睡前不宜浓饮"),
        tags=("白茶", "茶", "茶叶", "银针", "白牡丹", "寿眉", "冲泡", "存放", "茶礼"),
    ),
    KnowledgeEntry(
        code="tea_oolong_puer",
        category="tea_wine",
        title="乌龙茶与普洱茶怎么选与送",
        summary="看喝茶习惯选茶：重香气与花果韵选乌龙，重醇厚与存放价值选普洱。",
        key_points=(
            (
                "乌龙茶：凤凰单丛/铁观音/岩茶各有风格，适合平时爱喝工夫茶、"
                "喜欢香气层次的客户；建议用 95–100℃ 沸水高冲。"
            ),
            "普洱熟茶：温润顺口、不刺激肠胃，适合长辈、秋冬饮用及饭后解腻；生茶茶气较足，适合老茶客。",
            "送礼搭配建议：附带简短冲泡小卡片，让新手客户也能一泡就出好滋味。",
        ),
        avoid=("忌给胃寒怕刺激的人送当年新普洱生茶", "忌给怕失眠人群送晚间浓饮茶礼"),
        tags=("乌龙茶", "单丛", "铁观音", "岩茶", "普洱", "熟茶", "生茶", "茶", "茶叶", "茶礼"),
    ),
    KnowledgeEntry(
        code="tea_green_black",
        category="tea_wine",
        title="绿茶与红茶的季节与人群搭配",
        summary="春夏喝清鲜绿茶，秋冬与女性/控糖人群偏好温和红茶。",
        key_points=(
            (
                "绿茶（龙井/碧螺春/毛峰）：讲究明前鲜嫩，需 80–85℃ 温水冲泡"
                "避免闷熟，且须密封冷藏保鲜。"
            ),
            (
                "红茶（正山小种/金骏眉/祁门红茶/滇红）：全发酵茶性温和，"
                "自带花果或蜜糖甜香（无额外加糖），配点心极佳。"
            ),
            "若不确定对方平时喝什么茶，温和型红茶或中轻焙乌龙容错率最高。",
        ),
        avoid=("忌用刚烧开的 100℃ 沸水直接闷泡嫩绿茶", "忌将绿茶常温久置导致鲜香流失"),
        tags=("绿茶", "红茶", "龙井", "金骏眉", "正山小种", "茶", "茶叶", "季节", "冲泡"),
    ),
    KnowledgeEntry(
        code="wine_baijiu_red",
        category="tea_wine",
        title="白酒与葡萄酒送礼讲究",
        summary="送酒先确认对方是否饮酒与香型偏好，重场合匹配与真品渠道。",
        key_points=(
            "白酒三大主流香型：酱香（醇厚回甘，商务宴请接受度高）、浓香（绵甜爽净，饭局通用）、清香（清爽利落，适合轻饮）。",
            "葡萄酒：送礼优先选经典产区干红（配肉类正餐）或干白/起泡酒（聚会/女性朋友），可附简易适饮温度提示。",
            "商务宴请带酒提前与做东人沟通，避免“喧宾夺主”或撞酒。",
        ),
        avoid=("忌给明确控酒、备孕/哺乳期或需开车客户送酒", "忌送无正规溯源渠道的低价贴牌酒"),
        tags=("白酒", "红酒", "葡萄酒", "酱香", "浓香", "清香", "送酒", "酒", "宴请", "礼仪"),
    ),
    KnowledgeEntry(
        code="festival_mid_autumn",
        category="festival",
        title="中秋节礼赠时机与人情讲究",
        summary="中秋讲“提前不压线、团圆不浮夸”，提前 10–14 天送出最占心智。",
        key_points=(
            "黄金送达窗口：中秋前两周陆续送出，既避开物流拥堵，也能让对方家里在节前恰好用上。",
            "月饼趋于过剩，搭配“好茶 / 低糖糕点 / 坚果干果 / 时令水果”的组合礼盒更受欢迎。",
            (
                "祝福微信尽量在节前 1–2 天或中秋傍晚发出，"
                "点出对方近况，不要复制粘贴带别人名字的群发图。"
            ),
        ),
        avoid=("忌中秋当晚才寄出导致节后才到", "忌送高糖传统月饼给控糖人群"),
        tags=("中秋", "节令", "月饼", "送礼", "祝福", "茶礼", "节日", "时机"),
    ),
    KnowledgeEntry(
        code="festival_spring_dragon_boat",
        category="festival",
        title="春节与端午的维护节奏",
        summary="春节宜早拜年重年味，端午宜轻礼重安康祝福。",
        key_points=(
            "春节前 2–3 周安排物流年货礼盒，强调“家里能共享、老人小孩都爱吃”。",
            "除夕祝福简洁有温度，重要客户可在正月初二至初五单独拜年，避免淹没在零点群发消息里。",
            "端午节送礼宜清爽解腻（配茶、低糖粽或艾草香囊），祝福语用“端午安康”更稳妥。",
        ),
        avoid=("忌端午说“端午快乐”引发忌讳", "忌物流停运后临时补寄"),
        tags=("春节", "年货", "拜年", "端午", "安康", "节令", "节日", "送礼"),
    ),
    KnowledgeEntry(
        code="comm_payment_reminder",
        category="business_comm",
        title="如何委婉跟进尾款与账期",
        summary="先给台阶、再对账目、最后给明确时间点，守住关系也不委屈生意。",
        key_points=(
            (
                "第一步（提前 2–3 天温和提醒）：借对账单或售后回访顺带提及"
                "“月底这边排账，提前跟您核对一下金额”。"
            ),
            (
                "第二步（到期当天给台阶）：“姐，今天忙吧？顺便确认下这批货"
                "还满意不，账款这边您方便时转我就行，我这边帮您销账。”"
            ),
            "第三步（逾期仍保持专业）：只谈具体日期与安排，不带指责情绪，避免冷嘲热讽。",
        ),
        avoid=("忌在情绪上头时发质问或讽刺语音", "忌没有凭证就口头报总账"),
        tags=("催款", "尾款", "结款", "账期", "话术", "委婉", "沟通", "商务"),
    ),
    KnowledgeEntry(
        code="comm_cooling_and_care",
        category="business_comm",
        title="客户忙/低落或关系降温时的沟通分寸",
        summary="越是对方状态不佳或正忙的时候，越要克制推销、只做轻量不打扰的关心。",
        key_points=(
            "遇到对方生病/家里有事：只发一句“不用回我，先好好休息/照顾家里”，把回消息的压力降到零。",
            (
                "遇到对方正忙大事（装修/出差/考试）：先静默不打扰，"
                "等预计结束后的 1–7 天再温和问候一句“前阵子那事忙完了吗”。"
            ),
            "关系变凉重启：别一上来推新品，用对方曾经提过的小事或轻松分享当开场白。",
        ),
        avoid=("忌对方焦虑或生病时顺势推销产品", "忌连续追问“怎么不回我”"),
        tags=("降温", "关心", "话术", "打扰", "安抚", "沟通", "忙碌", "人情世故"),
    ),
    KnowledgeEntry(
        code="comm_apology_after_sales",
        category="business_comm",
        title="售后失误与道歉的正确顺序",
        summary="先认领问题给情绪价值，再给具体补救方案，最后确认对方是否满意。",
        key_points=(
            "1. 第一句直面问题致歉，不推诿给快递/天气/同事；",
            "2. 立即给出 2 个明确补救选项（重发/退款/赠小礼）让对方省心选择；",
            "3. 补救落地后 1–2 天温和回访确认收妥。",
        ),
        avoid=("忌先解释一堆客观苦衷再说抱歉", "忌冷冰冰只甩“已按规则处理”"),
        tags=("道歉", "售后", "补救", "话术", "沟通", "客诉", "商务"),
    ),
    KnowledgeEntry(
        code="taboo_diet_and_pets",
        category="taboo_care",
        title="高频送礼避雷：控糖、过敏与养宠家庭",
        summary="不确定对方饮食和家居禁忌时，宁可保守选安全款，也不要踩健康红线。",
        key_points=(
            (
                "控糖/糖尿病：严选真正 0 蔗糖且低升糖配方的茶饮、"
                "无糖坚果或纯茶，不要只信“低糖”宣传语。"
            ),
            "坚果/乳糖/麸质过敏：查看配料表与产线提示，礼盒中只要有一件含过敏原就不建议送。",
            (
                "养猫家庭：严禁送百合花、含茶树/薄荷/柑橘/尤加利等精油的香薰"
                "与扩香（对猫有毒性风险），改选纯茶或陶瓷器物。"
            ),
        ),
        avoid=("忌未核实配料表就向过敏人群送复合糕点", "忌给养猫客户送百合或精油香薰"),
        tags=(
            "控糖",
            "糖尿病",
            "过敏",
            "坚果",
            "乳糖",
            "养猫",
            "猫",
            "香薰",
            "百合",
            "禁忌",
            "避雷",
        ),
    ),
    KnowledgeEntry(
        code="taboo_pregnancy_driving",
        category="taboo_care",
        title="特殊人群避雷：孕期、哺乳期与开车人群",
        summary="孕哺期与高频开车人群避开酒精、浓茶咖啡与刺激性香料。",
        key_points=(
            "孕期/哺乳期：避开酒精、强活血滋补品、高咖啡因饮品及浓郁香氛；可选温和低咖啡因花果茶、纯棉家居品或无香护理品。",
            "经常开车/应酬人群：可送提神清爽型便携茶包、护喉润嗓好物或实用车载保温杯，少送酒类。",
        ),
        avoid=("忌默认“天然草本”就一定适合孕期", "忌给不喝酒客户硬劝或硬送高度酒"),
        tags=("孕妇", "孕期", "哺乳期", "开车", "酒驾", "禁忌", "避雷", "送礼"),
    ),
)

_SYNONYMS: dict[str, tuple[str, ...]] = {
    "送礼": ("礼物", "礼盒", "伴手礼", "送什么", "怎么送"),
    "茶": ("茶叶", "茶礼", "喝茶", "泡茶"),
    "酒": ("白酒", "红酒", "葡萄酒", "喝酒"),
    "老板": ("领导", "高管", "总", "客户"),
    "长辈": ("爸妈", "父母", "老人", "阿姨", "叔叔"),
    "催款": ("要账", "结款", "尾款", "付款", "欠款"),
    "养猫": ("猫咪", "宠物", "猫"),
    "香薰": ("香氛", "精油", "蜡烛"),
    "控糖": ("无糖", "低糖", "糖尿病", "减脂"),
    "过敏": ("坚果", "乳糖", "忌口"),
    "道歉": ("售后", "发错", "破损", "补救", "客诉"),
    "降温": ("疏远", "冷场", "不回", "忙碌", "打扰", "生病"),
}


_STOP_BIGRAMS = frozenset(
    {
        "怎么",
        "什么",
        "注意",
        "可以",
        "不能",
        "哪些",
        "有哪",
        "能送",
        "能不",
        "给长",
        "适合",
        "怎么送",
        "如何",
        "怎样",
        "一下",
        "请问",
    }
)


def _expand_query_terms(query: str) -> list[str]:
    raw = query.strip().lower()
    if not raw:
        return []
    terms: list[str] = [raw]
    for base, aliases in _SYNONYMS.items():
        # 单字同义词只在 query 未命中更具体的 2 字茶名/酒名时展开，避免稀释排序
        if base in ("茶", "酒") and any(
            spec in raw for spec in ("白茶", "乌龙", "单丛", "普洱", "绿茶", "红茶", "白酒", "红酒")
        ):
            continue
        if base in raw or any(alias in raw for alias in aliases):
            terms.append(base)
            terms.extend(aliases)
    # 拆出 2-3 字中文片段提高离线关键词命中率
    cleaned = "".join(ch for ch in raw if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
    for n in (2, 3):
        if len(cleaned) >= n:
            for idx in range(len(cleaned) - n + 1):
                gram = cleaned[idx : idx + n]
                if gram not in _STOP_BIGRAMS:
                    terms.append(gram)
    return list(dict.fromkeys(terms))


def _score_entry(entry: KnowledgeEntry, query_lower: str, terms: list[str]) -> float:
    title_l = entry.title.lower()
    summary_l = entry.summary.lower()
    tags_l = [t.lower() for t in entry.tags]
    points_l = " ".join(entry.key_points).lower()
    avoid_l = " ".join(entry.avoid).lower()

    score = 0.0
    if query_lower in title_l:
        score += 10.0
    if any(query_lower == tag or query_lower in tag for tag in tags_l):
        score += 8.0
    if query_lower in summary_l:
        score += 5.0
    if query_lower in points_l or query_lower in avoid_l:
        score += 3.0

    for term in terms:
        if len(term) < 2:
            continue
        if any(term == tag for tag in tags_l):
            score += 3.5
        elif any(term in tag for tag in tags_l):
            score += 2.0
        if term in title_l:
            score += 2.5
        if term in summary_l:
            score += 1.2
        if term in points_l or term in avoid_l:
            score += 0.8
    return round(score, 2)


def _serialize(entry: KnowledgeEntry, score: float) -> dict[str, Any]:
    return {
        "code": entry.code,
        "category": entry.category,
        "category_label": KNOWLEDGE_CATEGORIES.get(entry.category, entry.category),
        "title": entry.title,
        "summary": entry.summary,
        "key_points": list(entry.key_points),
        "avoid": list(entry.avoid),
        "tags": list(entry.tags),
        "score": score,
    }


def list_categories() -> list[dict[str, str]]:
    """返回通用知识库可用分类。"""
    return [{"code": code, "label": label} for code, label in KNOWLEDGE_CATEGORIES.items()]


def search_knowledge(
    query: str,
    *,
    category: str | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """离线确定性检索通用礼仪、茶酒、节令与沟通知识库（零外部依赖、零客户隐私）。"""
    q = (query or "").strip()
    cat = (category or "").strip() or None
    cap = max(1, min(limit, 10))

    pool = [e for e in _KNOWLEDGE_BASE if cat is None or e.category == cat]
    if not q:
        items = [_serialize(entry, 1.0) for entry in pool[:cap]]
        return {"query": q, "category": cat, "total": len(items), "items": items}

    q_lower = q.lower()
    terms = _expand_query_terms(q)
    scored: list[tuple[float, KnowledgeEntry]] = []
    for entry in pool:
        s = _score_entry(entry, q_lower, terms)
        if s > 0:
            scored.append((s, entry))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    items = [_serialize(entry, score) for score, entry in scored[:cap]]
    return {"query": q, "category": cat, "total": len(items), "items": items}
