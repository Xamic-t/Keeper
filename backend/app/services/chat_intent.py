"""对话入口显式意图路由器（Chat Ingest Intent Router，specs/13-products.md）。

职责：在进入 Harness 或原生对话前，用确定性规则明确区分四类核心场景与纯应答：
  1. `ingest_product_file`  —— 上传/拖入 `.xlsx` / `.csv` 产品表
  2. `ingest_product_text`  —— 发送商品清单或明确上架/导入新品文本
  3. `ingest_chat_material` —— 上传聊天截图，或明确粘贴/归档聊天记录
  4. `recommend_product` / `write_action` / `query` —— 查人查品、选礼推品与白名单写动作
  5. `ack`                  —— 纯应答词（嗯/好的/收到），防模型误触重复写动作

不 import fastapi，纯 Python 确定性逻辑，零额外大模型往返延迟，便于单测回归。
"""

import re
from dataclasses import dataclass
from pathlib import Path

SPREADSHEET_EXTENSIONS = frozenset({".xlsx", ".csv"})
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
SPREADSHEET_MIME_TYPES = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel",
        "text/csv",
        "application/csv",
    }
)

ACK_WORDS = frozenset(
    {
        "嗯",
        "嗯嗯",
        "好",
        "好的",
        "好嘞",
        "行",
        "可以",
        "收到",
        "谢谢",
        "谢了",
        "知道了",
        "明白",
        "对的",
        "对",
        "ok",
        "okay",
        "thanks",
    }
)

_EXPLICIT_PRODUCT_IMPORT_RE = re.compile(
    r"(?:导入|录入|上架|新增|添加|入库|更新|批量加|帮我加|上新)"
    r"[^\n。！？?!]{0,10}"
    r"(?:产品|商品|新品|sku|货品|货单|清单|价目表|菜单)",
    re.IGNORECASE,
)
_PRODUCT_LIST_HEADER_RE = re.compile(
    r"^\s*(?:新品清单|商品清单|产品清单|在售清单|价目表|菜单|上新清单|本周上新|今日上新)\s*[：:\-—]?",
    re.IGNORECASE,
)
_QUESTION_OR_QUERY_RE = re.compile(
    r"(?:有哪些|有什么|哪款|哪种|多少钱|怎么卖|查一下|帮我查|搜一下|适合|推荐|推什么|送什么|[？?]\s*$)"
)
_LEDGER_OR_PERSON_PREF_RE = re.compile(
    r"(?:转了|收了|给了|定金|尾款|结款|红包|退款|转账|付了|欠我|喜欢吃|喜欢喝|爱吃|爱喝|讨厌|过敏|忌口)"
)
_PRODUCT_LINE_PRICE_RE = re.compile(
    r"(?:¥\s*\d+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?\s*(?:[-~–—]\s*\d+(?:\.\d{1,2})?)?\s*(?:元|块|/盒|/份|/袋|/瓶|/套|/罐))"
)
_EXPLICIT_CHAT_INGEST_RE = re.compile(
    r"(?:投喂|归档|抽取|整理|录入)[^\n。！？?!]{0,8}(?:聊天|对话|记录|消息)"
)
_CHAT_SPEAKER_LINE_RE = re.compile(
    r"^\s*([^\s:：]{1,16})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?\s*[：:]\s*\S+"
)
_TIMESTAMP_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_RECOMMEND_RE = re.compile(
    r"(?:推什么|推荐什么|送什么|挑一款|选礼|送礼|推品|哪款适合|适合.{0,8}(?:推|买|送)|"
    r"推荐.{0,10}(?:产品|商品|礼盒|伴手礼|茶|甜点|款)|伴手礼|买什么好)"
)
_WRITE_ACTION_RE = re.compile(
    r"(?:提醒我|建个?待办|建待办|记个?待办|加个?待办|生日是|记个?事件|建个?事件|结款|"
    r"记一?笔|转了|收了|给了|定金|尾款|退款|帮我记|记一下|记下来)"
)
_QUERY_PRODUCT_RE = re.compile(
    r"(?:产品|商品|新品|在售|限定|库存|价目|哪款|茶歇|礼盒|欧包|甜点|咖啡|茶叶)"
)
_GENERAL_KNOWLEDGE_RE = re.compile(
    r"(?:白茶|乌龙|单丛|铁观音|岩茶|普洱|绿茶|红茶|龙井|金骏眉|泡茶|冲泡|茶叶保存|醒茶|"
    r"白酒|酱香|浓香|清香|红酒|葡萄酒|醒酒|配餐|礼仪|讲究|风俗|禁忌|避雷|"
    r"怎么送礼|送礼注意|送长辈|送领导|送老板|乔迁送|探病|满月酒|端午安康|"
    r"委婉催.*款|怎么催.*款|催尾款|怎么道歉|人情世故|话术怎么说|怎么破冰|养猫能不能)"
)
_CASUAL_GREETING_RE = re.compile(
    r"^(?:你好|您好|嗨|哈喽|早上好|中午好|下午好|晚上好|晚安|在吗|在不在|"
    r"辛苦了|早安|hi|hello|hey|忙完啦|下播了|今天好累|心情不错)[呀啊哦啦呢吧！!。.~～\s]*$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ChatIntentDecision:
    """对话意图判定结果。"""

    intent: str
    sub_intent: str | None = None
    reason: str = ""


def is_acknowledgement(text: str) -> bool:
    """判断是否为纯应答词（嗯/好的/收到），防模型误触重复写动作。"""
    cleaned = (text or "").strip().strip("。．.！!，,、~～ ")
    return cleaned.lower() in ACK_WORDS


def is_spreadsheet_upload(filename: str | None, content_type: str | None = None) -> bool:
    """判断附件是否为 `.xlsx` 或 `.csv` 产品表格。"""
    suffix = Path(filename or "").suffix.lower()
    if suffix in SPREADSHEET_EXTENSIONS:
        return True
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    return ctype in SPREADSHEET_MIME_TYPES


def is_image_upload(filename: str | None, content_type: str | None = None) -> bool:
    """判断附件是否为图片。"""
    suffix = Path(filename or "").suffix.lower()
    if suffix in IMAGE_EXTENSIONS:
        return True
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    return ctype.startswith("image/")


def _looks_like_chat_transcript(lines: list[str]) -> bool:
    """检测多行带说话人/时间戳的聊天记录文本。"""
    if len(lines) < 2:
        return False
    speakers: set[str] = set()
    matched_lines = 0
    has_timestamp = False
    for line in lines[:20]:
        if _TIMESTAMP_RE.search(line):
            has_timestamp = True
        m = _CHAT_SPEAKER_LINE_RE.match(line)
        if m:
            speaker = m.group(1)
            # 排除商品属性键值对（如「价格：38元」「分类：烘焙」）
            if speaker in {
                "产品",
                "商品",
                "名称",
                "品名",
                "价格",
                "售价",
                "分类",
                "卖点",
                "禁忌",
                "状态",
            }:
                continue
            speakers.add(speaker)
            matched_lines += 1
    return matched_lines >= 2 and (len(speakers) >= 2 or has_timestamp)


def _looks_like_product_list_text(cleaned: str, lines: list[str]) -> bool:
    """检测商品清单文本：显式导入产品指令，或多行「品名 + 价格」结构。"""
    if _LEDGER_OR_PERSON_PREF_RE.search(cleaned):
        # 含明显客户往来/个人偏好词时，除非明确写了导入产品清单指令且无记账特征，否则绝不误判
        if not (
            _EXPLICIT_PRODUCT_IMPORT_RE.search(cleaned)
            or _PRODUCT_LIST_HEADER_RE.match(cleaned)
        ):
            return False

    if _EXPLICIT_PRODUCT_IMPORT_RE.search(cleaned):
        # 必须带有具体内容（不是纯问句「怎么导入产品」）
        if not re.search(r"(?:怎么|如何|能不能|可以|在哪).{0,6}(?:导入|上架|新增)", cleaned):
            return True

    if _PRODUCT_LIST_HEADER_RE.match(cleaned) and (
        len(lines) >= 2 or _PRODUCT_LINE_PRICE_RE.search(cleaned)
    ):
        return True

    if _QUESTION_OR_QUERY_RE.search(cleaned):
        return False
    if _looks_like_chat_transcript(lines):
        return False

    # 多行结构：至少 2 行含明确价格标价且行长克制（典型商品清单）
    price_lines = [
        line
        for line in lines
        if _PRODUCT_LINE_PRICE_RE.search(line) and 3 <= len(line) <= 120
    ]
    return len(price_lines) >= 2


def classify_chat_intent(
    text: str,
    *,
    filename: str | None = None,
    content_type: str | None = None,
) -> ChatIntentDecision:
    """显式识别对话输入意图。"""
    if filename or content_type:
        if is_spreadsheet_upload(filename, content_type):
            return ChatIntentDecision(
                intent="ingest_product_file",
                sub_intent="spreadsheet",
                reason="检测到 Excel/CSV 表格附件",
            )
        if is_image_upload(filename, content_type):
            return ChatIntentDecision(
                intent="ingest_chat_material",
                sub_intent="screenshot",
                reason="检测到图片附件，按聊天材料投喂处理",
            )

    cleaned = (text or "").strip()
    if not cleaned:
        return ChatIntentDecision(intent="query", sub_intent="empty", reason="空输入")

    if is_acknowledgement(cleaned):
        return ChatIntentDecision(intent="ack", sub_intent="ack", reason="纯应答词，跳过写动作")

    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]

    if _looks_like_product_list_text(cleaned, lines):
        return ChatIntentDecision(
            intent="ingest_product_text",
            sub_intent="product_list",
            reason="识别为商品清单/新品录入文本，进入待审核暂存",
        )

    if _EXPLICIT_CHAT_INGEST_RE.search(cleaned) or _looks_like_chat_transcript(lines):
        return ChatIntentDecision(
            intent="ingest_chat_material",
            sub_intent="chat_text",
            reason="识别为聊天记录归档投喂",
        )

    if _CASUAL_GREETING_RE.match(cleaned):
        return ChatIntentDecision(
            intent="general_chat",
            sub_intent="casual",
            reason="识别为日常闲聊/问候，无需绑定联系人",
        )

    if _GENERAL_KNOWLEDGE_RE.search(cleaned) and not re.search(
        r"(?:店里|推荐|推什么|推品)", cleaned
    ):
        return ChatIntentDecision(
            intent="general_chat",
            sub_intent="general_knowledge",
            reason="识别为通用礼仪/茶酒/人情世故常识咨询，优先参考通用知识库",
        )

    if _RECOMMEND_RE.search(cleaned):
        return ChatIntentDecision(
            intent="recommend_product",
            sub_intent="gift_or_product",
            reason="识别为选礼/推品建议请求",
        )

    if _WRITE_ACTION_RE.search(cleaned):
        return ChatIntentDecision(
            intent="write_action",
            sub_intent="assistant_action",
            reason="识别为待办/事件/事实/往来写入请求",
        )

    if _QUERY_PRODUCT_RE.search(cleaned):
        return ChatIntentDecision(
            intent="query",
            sub_intent="query_product",
            reason="识别为产品查询请求",
        )

    return ChatIntentDecision(intent="query", sub_intent="general", reason="通用档案与资料查询")
