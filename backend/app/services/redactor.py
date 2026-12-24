"""确定性服务端实名实体脱敏管线（v1.1.0）。

所有 👎 Bad Case 上报入库前必经此管线：
  - 用户通讯录已有姓名/别名精准替换 → `[PERSON_N]`
  - 常见中文姓氏+称谓兜底 → `[PERSON_N]`
  - 手机号 → `[PHONE]`
  - 微信号 → `[WECHAT]`
  - 邮箱 → `[EMAIL]`
  - 敏感收货/居住地址 → `[ADDRESS]`
  - 长数字串（身份证/银行卡/订单号等 >=10 位） → `[ID_NUM]`
  - 明确金额表达 → `[AMOUNT]`
  - 生成不可逆 `reporter_hash`（HMAC-SHA256），严禁在 Bad Case 池存原始 `user_id`。
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from app.config import settings

BAD_CASE_TTL_DAYS = 30

# 中国大陆手机号（含空格/横线分隔）与带区号座机
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?86[-\s]?)?1[3-9]\d[-\s]?\d{4}[-\s]?\d{4}(?!\d)"
    r"|(?<!\d)0\d{2,3}[-\s]\d{7,8}(?!\d)"
)
# 邮箱
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# 微信号（带上下文触发词，兼容字母开头与纯数字 6-20 位，避免误伤普通英文单词）
_WECHAT_RE = re.compile(
    r"(?i)((?:微信号?|wxid|wx|vx|wechat)\s*[:：=]?\s*)"
    r"([A-Za-z][A-Za-z0-9_\-]{4,24}|\d{6,20})(?![A-Za-z0-9])"
)
# 敏感地址（带常见前缀触发词）
_ADDRESS_RE = re.compile(
    r"((?:收货地址|寄送到?|送到|地址|住在|位于|公司地址)\s*[:：]?\s*)"
    r"([^\n，。；！？、]{4,80}(?:省|市|区|县|镇|路|街|道|巷|号|室|栋|单元|楼|小区|大厦|苑|园)[^\n，。；！？]{0,40})"
)
# 明确货币金额
_AMOUNT_RE = re.compile(
    r"(?:[¥￥]\s*\d+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?\s*(?:元|块|人民币|万(?:元|块)?))"
)
# 中国大陆 18 位身份证号（兼容末尾 X/x 校验位，先于长数字串执行）
_ID_CARD_RE = re.compile(r"(?<![A-Za-z0-9])\d{17}[\dXx](?![A-Za-z0-9])")
# 长数字串（>= 10 位，覆盖银行卡号/旧身份证/长订单号，避免误伤版本/日期）
_LONG_DIGIT_RE = re.compile(r"(?<![A-Za-z0-9])\d{10,}(?![A-Za-z0-9])")
# 兜底：中文常见姓氏 + 称谓
_SURNAME_TITLE_RE = re.compile(
    r"(?<![\u4e00-\u9fa5])"
    r"([王李张刘陈杨黄赵吴周徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁潘于蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤]"
    r"(?:总|哥|姐|老板|老师|先生|女士|小姐|经理|主任|阿姨|叔叔|夫人|太太))"
)


@dataclass(frozen=True, slots=True)
class RedactionResult:
    """脱敏输出（仅含占位符计数，不记录原始实体词）。"""

    text: str
    entity_counts: dict[str, int]


def compute_reporter_hash(user_id: int) -> str:
    """生成不可逆匿名上报者哈希（基于 SECRET_KEY 的 HMAC-SHA256）。"""
    secret = settings.secret_key.get_secret_value().encode("utf-8")
    msg = f"keeper-bad-case-reporter:{user_id}".encode()
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def _normalize_names(known_names: Iterable[str] | None) -> list[str]:
    if not known_names:
        return []
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in known_names:
        if not raw:
            continue
        name = raw.strip()
        # 过滤过短单字，防止把普通高频汉字全部替换破坏语义
        if len(name) < 2 or name in seen:
            continue
        seen.add(name)
        cleaned.append(name)
    # 最长优先，避免子串先被替换留下残余
    cleaned.sort(key=len, reverse=True)
    return cleaned


def redact_text(
    text: str,
    *,
    known_names: Iterable[str] | None = None,
    name_map: dict[str, str] | None = None,
) -> RedactionResult:
    """对输入文本执行确定性 PII 脱敏。

    同一份上报对 input/output/note 可传入同一个 `name_map`，保证同一个人名
    在输入和输出里始终映射到同一个 `[PERSON_N]` 占位符。
    """
    if not text:
        return RedactionResult(text="", entity_counts={})

    result = text
    counts: dict[str, int] = {}
    mapping = name_map if name_map is not None else {}

    def _person_token(entity: str) -> str:
        if entity not in mapping:
            mapping[entity] = f"[PERSON_{len(mapping) + 1}]"
        return mapping[entity]

    # 1. 通讯录已有姓名/别名精准替换
    for name in _normalize_names(known_names):
        if name in result:
            token = _person_token(name)
            hits = result.count(name)
            result = result.replace(name, token)
            counts["person"] = counts.get("person", 0) + hits

    # 2. 邮箱（先于长数字/通用规则）
    result, n = _EMAIL_RE.subn("[EMAIL]", result)
    if n:
        counts["email"] = counts.get("email", 0) + n

    # 3. 手机号 / 座机
    result, n = _PHONE_RE.subn("[PHONE]", result)
    if n:
        counts["phone"] = counts.get("phone", 0) + n

    # 4. 微信号（保留“微信:”前缀，仅替换账号部分）
    result, n = _WECHAT_RE.subn(lambda m: f"{m.group(1)}[WECHAT]", result)
    if n:
        counts["wechat"] = counts.get("wechat", 0) + n

    # 5. 敏感地址
    result, n = _ADDRESS_RE.subn(lambda m: f"{m.group(1)}[ADDRESS]", result)
    if n:
        counts["address"] = counts.get("address", 0) + n

    # 6. 18 位身份证号（含 X/x 校验位，须先于长数字串）
    result, n = _ID_CARD_RE.subn("[ID_NUM]", result)
    if n:
        counts["id_num"] = counts.get("id_num", 0) + n

    # 7. 长数字串（银行卡/订单号）
    result, n = _LONG_DIGIT_RE.subn("[ID_NUM]", result)
    if n:
        counts["id_num"] = counts.get("id_num", 0) + n

    # 7. 明确金额表达
    result, n = _AMOUNT_RE.subn("[AMOUNT]", result)
    if n:
        counts["amount"] = counts.get("amount", 0) + n

    # 8. 兜底中文姓氏+称谓（避免漏掉尚未建档的联系人）
    def _replace_surname_title(match: re.Match[str]) -> str:
        counts["person"] = counts.get("person", 0) + 1
        return _person_token(match.group(1))

    result = _SURNAME_TITLE_RE.sub(_replace_surname_title, result)
    return RedactionResult(text=result, entity_counts=counts)


def sanitize_tool_trace(trace: Iterable[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """裁剪工具轨迹，仅保留安全结构字段（杜绝参数值/人名/返回正文混入）。"""
    if not trace:
        return []
    cleaned: list[dict[str, Any]] = []
    for item in trace:
        if not isinstance(item, dict):
            continue
        entry: dict[str, Any] = {
            "tool": str(item.get("tool") or "")[:64],
            "ok": bool(item.get("ok")),
        }
        if item.get("business_ok") is not None:
            entry["business_ok"] = bool(item.get("business_ok"))
        if isinstance(item.get("ms"), int) and not isinstance(item.get("ms"), bool):
            entry["ms"] = max(0, item["ms"])
        if isinstance(item.get("step"), int) and not isinstance(item.get("step"), bool):
            entry["step"] = max(0, item["step"])
        if isinstance(item.get("result_chars"), int) and not isinstance(
            item.get("result_chars"), bool
        ):
            entry["result_chars"] = max(0, item["result_chars"])
        cleaned.append(entry)
    return cleaned
