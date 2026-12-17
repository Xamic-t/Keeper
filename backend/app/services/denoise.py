"""Batch M2：高水分对话前置降噪与同义去重（docs/67 §4）。

两级降噪闸门：
  ① 第一级（确定性快速拦截）：识别纯寒暄、纯营业时间/定位/常规单品询货、
     以及无结款日/非赠礼且金额 < 阈值（默认 200 元）的小额碎账。
     命中后仍保留原文进 RAG 与推进 `last_interaction_at`，但不调重型模型、0 待确认卡片。
  ② 第二级（v6 语义脱水 + 后置过滤）：混合对话放行给 `v6_extract.md` 脱水，
     并在此模块做小额碎账过滤与事实规范化/向量同义防重（cos >= 0.88）。

安全偏置：只要出现任何跨天记忆价值信号（偏好/禁忌/家庭宠物/生活事件/大单意向/日期/账期/赠礼/大额），
第一级一律放行，绝不误杀。
"""

import re
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation

from app.services import embedding
from app.services.preference_inference import cosine_similarity

DEFAULT_SMALL_LEDGER_THRESHOLD = Decimal("200")
SEMANTIC_DUP_THRESHOLD = 0.88

# 只要命中以下任意长期高价值线索，第一级绝不拦截（放行给 v6 语义脱水）
_HIGH_VALUE_SIGNALS: tuple[str, ...] = (
    # 偏好与口味
    "喜欢",
    "爱喝",
    "爱吃",
    "偏爱",
    "控糖",
    "低糖",
    "无糖",
    "戒糖",
    "白茶",
    "普洱",
    "手冲",
    "咖啡",
    # 禁忌与过敏
    "过敏",
    "不吃",
    "不喝",
    "忌口",
    "忌",
    "受不了",
    "乳糖不耐",
    "别放",
    "不要坚果",
    "不能吃",
    # 家庭、宠物与生活大事
    "女儿",
    "儿子",
    "孩子",
    "宝宝",
    "老公",
    "老婆",
    "妈妈",
    "爸爸",
    "猫",
    "狗",
    "宠物",
    "生病",
    "住院",
    "手术",
    "受伤",
    "医院",
    "搬家",
    "结婚",
    "怀孕",
    "高考",
    "出差",
    "离职",
    "升职",
    "换工作",
    "留学",
    # 关键日期与大单意向
    "生日",
    "团建",
    "茶歇",
    "团购",
    "礼盒",
    "定制",
    "批量",
    "企业",
    "公司",
    "伴手礼",
    "采购",
    # 账期 / 定金 / 赠礼
    "欠",
    "账期",
    "结款",
    "定金",
    "尾款",
    "礼物",
    "送礼",
    "赠",
    "红包",
    "打赏",
    "退款",
)

# 纯寒暄 / 确认词（剥去标点空白后完全匹配或组合匹配）
_GREETING_EXACT: frozenset[str] = frozenset(
    {
        "好",
        "好的",
        "好哒",
        "好嘞",
        "好呀",
        "好哦",
        "行",
        "行的",
        "可以",
        "没问题",
        "嗯",
        "嗯嗯",
        "嗯好",
        "哦",
        "哦哦",
        "收到",
        "收到了",
        "知道了",
        "明白",
        "了解",
        "谢谢",
        "谢谢啦",
        "谢谢老板",
        "多谢",
        "感谢",
        "辛苦了",
        "麻烦了",
        "不客气",
        "ok",
        "okay",
        "okok",
        "yes",
        "在吗",
        "在的",
        "在呢",
        "你好",
        "您好",
        "哈喽",
        "早",
        "早安",
        "晚安",
        "拜拜",
        "回头见",
        "一会儿见",
        "马上到",
        "到了",
        "我到了",
        "取好了",
        "拿到了",
        "已转",
        "已付",
        "转好了",
        "转过去了",
    }
)

# 纯日常事务水话模式（询货 / 留货 / 营业时间 / 定位）
_ROUTINE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(今天|明天|现在|下午|晚上)?(还有|有|卖|出炉).{0,10}(吗|嘛|么|没|没有)?$"),
    re.compile(r"^(帮我|帮忙|帮|给)?(留|拿|来|要|带|装|切).{1,12}$"),
    re.compile(r"(几点|啥时候|什么时候|今天|明天).{0,6}(开门|关门|营业|打烊|出炉|做好)"),
    re.compile(r"(发个|发一下|给我|求).{0,4}(定位|地址|位置|二维码|收款码)"),
    re.compile(r"^(到了|快到了|在门口了|门口了).{0,8}(发个定位|拿一下|出来拿)?$"),
    re.compile(r"^(好的|嗯嗯|收到|谢谢|麻烦).{0,8}$"),
)

# 小额零散收付款模式（不含账期/赠礼）
_SMALL_PAYMENT_RE = re.compile(
    r"(已转|转了|转你|转过去|付了|已付|扫了|扫码|微信转|支付宝转)\s*[¥￥]?\s*(\d+(?:\.\d{1,2})?)\s*(元|块|rmb)?"
)
_ANY_AMOUNT_RE = re.compile(r"[¥￥]?\s*(\d+(?:\.\d{1,2})?)\s*(元|块|rmb)")

_DEBT_OR_GIFT_KEYWORDS: tuple[str, ...] = ("欠", "账期", "结款", "定金", "尾款", "赠", "礼", "红包")

_NORM_RE = re.compile(r"[\s，,。\.！!？?、；;:：“”\"'‘’（）()【】\[\]-]+")


def normalize_fact_text(text: str) -> str:
    """规范化事实文本用于同义/标点无关查重。"""
    return _NORM_RE.sub("", (text or "").strip().lower())


def _split_clauses(text: str) -> list[str]:
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    # 去掉常见聊天前缀（如 "[12:00] 对方:" / "陈姐:" / "我:"）
    lines = []
    for raw_line in cleaned.splitlines():
        line = re.sub(
            r"^\s*(\[[^\]]+\]\s*)?[^\s:：，,。！？!?]{1,16}\s*[:：]\s*",
            "",
            raw_line.strip(),
        )
        if line:
            lines.append(line)
    parts: list[str] = []
    for line in lines:
        for seg in re.split(r"[，,。！？!?；;~～]+", line):
            seg = seg.strip()
            if seg:
                parts.append(seg)
    return parts


def _extract_max_amount(text: str) -> Decimal | None:
    amounts: list[Decimal] = []
    for match in _SMALL_PAYMENT_RE.finditer(text):
        try:
            amounts.append(Decimal(match.group(2)))
        except InvalidOperation:
            continue
    for match in _ANY_AMOUNT_RE.finditer(text):
        try:
            amounts.append(Decimal(match.group(1)))
        except InvalidOperation:
            continue
    return max(amounts) if amounts else None


def is_pure_noise(
    text: str,
    *,
    small_ledger_threshold: Decimal = DEFAULT_SMALL_LEDGER_THRESHOLD,
) -> tuple[bool, str | None]:
    """第一级确定性快速降噪。命中返回 (True, reason)，否则 (False, None)。"""
    raw = (text or "").strip()
    if not raw:
        return True, "empty"

    # 长文本通常是多轮对话，交给二级 VLM 脱水，防止漏掉夹杂信号
    if len(raw) > 120:
        return False, None

    lower = raw.lower()
    if any(signal in lower for signal in _HIGH_VALUE_SIGNALS):
        return False, None

    # 含大额数字（>= 阈值）不拦截
    max_amt = _extract_max_amount(lower)
    if max_amt is not None and max_amt >= small_ledger_threshold:
        return False, None

    clauses = _split_clauses(raw)
    if not clauses:
        return True, "empty"

    has_small_payment = False
    has_routine = False
    for clause in clauses:
        norm = normalize_fact_text(clause)
        if not norm:
            continue
        if norm in _GREETING_EXACT:
            continue
        if _SMALL_PAYMENT_RE.search(clause.lower()):
            has_small_payment = True
            continue
        if any(pat.search(clause) for pat in _ROUTINE_PATTERNS):
            has_routine = True
            continue
        # 只要有一句不在水话白名单内，宁可放行给二级脱水，绝不误杀
        return False, None

    if has_small_payment:
        return True, "small_payment"
    if has_routine:
        return True, "routine_inquiry"
    return True, "short_greeting"


def should_skip_ledger(
    *,
    kind: str,
    amount: Decimal,
    note: str | None,
    evidence: str | None,
    small_ledger_threshold: Decimal = DEFAULT_SMALL_LEDGER_THRESHOLD,
) -> bool:
    """金额往来分层过滤：赠礼、含账期/定金/欠款说明、或金额 >= 阈值必留；小额日常碎账跳过。"""
    if kind == "gift":
        return False
    if amount >= small_ledger_threshold:
        return False
    combined = f"{note or ''} {evidence or ''}"
    if any(kw in combined for kw in _DEBT_OR_GIFT_KEYWORDS):
        return False
    return True


async def filter_duplicate_facts(
    candidates: Sequence[str],
    existing: Sequence[str],
) -> list[bool]:
    """返回与 `candidates` 等长的布尔列表：True 表示与已有或批内前项重复应压制。

    两层防重：
      1) 标点空白无关的规范化精确查重（始终生效）
      2) 当 embedding 可用时，余弦相似度 >= 0.88 视为同义重复压制
    """
    if not candidates:
        return []

    seen_norm = {normalize_fact_text(item) for item in existing if normalize_fact_text(item)}
    suppressed = [False] * len(candidates)
    surviving_indices: list[int] = []

    for idx, text in enumerate(candidates):
        norm = normalize_fact_text(text)
        if not norm or norm in seen_norm:
            suppressed[idx] = True
            continue
        seen_norm.add(norm)
        surviving_indices.append(idx)

    if not surviving_indices or not embedding.available():
        return suppressed

    existing_clean = [item.strip() for item in existing if (item or "").strip()]
    surviving_texts = [candidates[idx].strip() for idx in surviving_indices]
    if not existing_clean and len(surviving_texts) < 2:
        return suppressed

    vectors = await embedding.embed(surviving_texts + existing_clean)
    if not vectors or len(vectors) != len(surviving_texts) + len(existing_clean):
        return suppressed

    cand_vecs = vectors[: len(surviving_texts)]
    accepted_pairs: list[tuple[str, list[float]]] = list(
        zip(existing_clean, vectors[len(surviving_texts) :], strict=True)
    )
    for idx, text, vec in zip(surviving_indices, surviving_texts, cand_vecs, strict=True):
        cand_vals = _extract_value_tokens(text)
        is_sem_dup = False
        for ref_text, ref_vec in accepted_pairs:
            if cosine_similarity(vec, ref_vec) >= SEMANTIC_DUP_THRESHOLD:
                # 若两条语义极近但关键数值/年级不同（如预算 5000→8000、高二→高三），
                # 属于状态更新冲突而非重复，放行给冲突提示处理，不静默吞掉。
                ref_vals = _extract_value_tokens(ref_text)
                if cand_vals and ref_vals and cand_vals != ref_vals:
                    continue
                is_sem_dup = True
                break
        if is_sem_dup:
            suppressed[idx] = True
        else:
            accepted_pairs.append((text, vec))

    return suppressed


_VALUE_TOKEN_RE = re.compile(
    r"\d+(?:\.\d+)?|[小初高大研][一二三四五六]|(?:[一二三四五六七八九十百千万]+)年级"
)


def _extract_value_tokens(text: str) -> tuple[str, ...]:
    """提取数值与年级等关键变更词元，避免语义查重误杀数值/年级更新。"""
    return tuple(_VALUE_TOKEN_RE.findall(text or ""))


_CONFLICT_CATEGORIES: frozenset[str] = frozenset(
    {"permanent", "structure", "preference", "situation", "taboo"}
)


def _char_bigrams(norm: str) -> set[str]:
    if len(norm) < 2:
        return {norm} if norm else set()
    return {norm[i : i + 2] for i in range(len(norm) - 1)}


def _common_prefix_len(a: str, b: str) -> int:
    limit = min(len(a), len(b))
    idx = 0
    while idx < limit and a[idx] == b[idx]:
        idx += 1
    return idx


def find_conflicting_fact(
    candidate_content: str,
    candidate_category: str,
    existing_confirmed: Sequence[tuple[int, str, str]],
) -> int | None:
    """检测新事实是否可能是同人同类别旧已确认事实的状态更新（如「高二」→「高三」）。

    规则（离线确定性，不额外调模型）：
      - 仅对比同 category 且在可更新类目内（permanent/structure/preference/situation/taboo）
      - 文本完全相同不是冲突（应由查重压制），跳过
      - 若共享前缀 >= 3 字且文本不同，或字符二元文法 Jaccard >= 0.45，视为潜在旧记录更新
    """
    if candidate_category not in _CONFLICT_CATEGORIES:
        return None
    cand_norm = normalize_fact_text(candidate_content)
    if len(cand_norm) < 3:
        return None
    cand_bi = _char_bigrams(cand_norm)

    best_id: int | None = None
    best_score = 0.0
    for fact_id, category, content in existing_confirmed:
        if category != candidate_category:
            continue
        ref_norm = normalize_fact_text(content)
        if not ref_norm or ref_norm == cand_norm:
            continue
        prefix_len = _common_prefix_len(cand_norm, ref_norm)
        ref_bi = _char_bigrams(ref_norm)
        union = len(cand_bi | ref_bi)
        jaccard = (len(cand_bi & ref_bi) / union) if union else 0.0
        score = max(jaccard, 0.55 if prefix_len >= 3 else 0.0)
        if score >= 0.45 and score > best_score:
            best_score = score
            best_id = fact_id
    return best_id
