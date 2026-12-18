"""老客名单 Excel/CSV 批量导入与人工预览确认（v1.5.0 Day 9）。

严格遵守「人工确认闸门」：
  1. `GET /api/persons/import/template`：下载 3 行示例标准 `.xlsx` 模板
  2. `POST /api/persons/import/preview`：解析 `.xlsx`/`.csv`（≤5MB / ≤500 行），
     自动映射 8 类字段并与已有 confirmed 联系人按昵称/别名查重，**零写库**
  3. `POST /api/persons/import/confirm`：用户审核勾选 `create` / `merge` / `skip`
     后单事务落库（同步建 `persons` + `relationships`，合并时仅做非破坏性补全与去重并集）
"""

from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.sanitize import strip_formula_prefix, validate_xlsx_archive
from app.models.person import Person
from app.models.relationship import Relationship
from app.services import product_import as product_import_service

logger = logging.getLogger(__name__)

MAX_IMPORT_BYTES = product_import_service.MAX_IMPORT_BYTES
MAX_IMPORT_ROWS = product_import_service.MAX_IMPORT_ROWS

ImportAction = Literal["create", "merge", "skip"]

_HEADER_HINTS: dict[str, tuple[str, ...]] = {
    "nickname": ("称呼", "昵称", "姓名", "客户名", "联系人", "名字", "名称", "name", "nickname"),
    "aliases": ("别名", "备注名", "微信号", "小名", "外号", "alias", "aliases"),
    "circle": ("圈层", "分组", "层级", "客户等级", "circle", "group"),
    "roles": ("角色", "身份", "关系", "分类", "类型", "role", "roles"),
    "birthday": ("生日", "阳历生日", "农历生日", "出生日期", "birthday", "birth"),
    "taboo": ("禁忌", "雷区", "忌口", "过敏", "注意事项", "taboo"),
    "budget": ("预算", "送礼预算", "礼赠预算", "客单", "budget"),
    "note": ("备注", "说明", "简介", "补充", "note", "remark"),
}

_ROLE_ALIASES: dict[str, str] = {
    "客户": "customer",
    "顾客": "customer",
    "买家": "customer",
    "customer": "customer",
    "哥姐": "ge_jie",
    "大哥": "ge_jie",
    "大姐": "ge_jie",
    "榜一大哥": "ge_jie",
    "ge_jie": "ge_jie",
    "经销商": "dealer",
    "代理": "dealer",
    "渠道": "dealer",
    "dealer": "dealer",
    "供应商": "supplier",
    "货主": "supplier",
    "supplier": "supplier",
    "决策人": "decision_maker",
    "老板": "decision_maker",
    "decision_maker": "decision_maker",
    "终端用户": "end_user",
    "end_user": "end_user",
}

_POOL_TOKENS = frozenset({"泛客", "泛客池", "pool", "普通", "潜客", "潜在", "线索"})
_CORE_TOKENS = frozenset({"核心", "核心圈", "core", "vip", "重点", "老客", "熟客"})

_SOLAR_FULL_RE = re.compile(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?$")
_SOLAR_MD_RE = re.compile(r"^(\d{1,2})[-/.月](\d{1,2})日?$")
_LUNAR_NUM_RE = re.compile(r"^(?:农历|阴历)(闰)?(\d{1,2})[-/.月](\d{1,2})日?$")
_LUNAR_CN_RE = re.compile(
    r"^(?:农历|阴历)(闰)?(正|冬|腊|十[一二]?|[一二三四五六七八九])月"
    r"(初[一二三四五六七八九十]|十[一二三四五六七八九]?|廿[一二三四五六七八九十]?|"
    r"二十[一二三四五六七八九]?|三十)日?$"
)

_CN_MONTHS: dict[str, int] = {
    "正": 1, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
    "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "冬": 11, "十二": 12, "腊": 12,
}
_CN_DIGITS: dict[str, int] = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


def _parse_cn_lunar_day(token: str) -> int | None:
    if token == "三十":
        return 30
    if token == "初十":
        return 10
    if token == "二十" or token == "廿":
        return 20
    if token.startswith("初") and len(token) == 2:
        return _CN_DIGITS.get(token[1])
    if token.startswith("十"):
        if len(token) == 1:
            return 10
        d = _CN_DIGITS.get(token[1])
        return 10 + d if d is not None else None
    if token.startswith("廿"):
        if len(token) == 2 and token[1] == "十":
            return 30
        d = _CN_DIGITS.get(token[1])
        return 20 + d if d is not None else None
    if token.startswith("二十") and len(token) == 3:
        d = _CN_DIGITS.get(token[2])
        return 20 + d if d is not None else None
    return None


@dataclass(slots=True)
class PersonImportRowPreview:
    row_index: int
    nickname: str
    aliases: list[str]
    circle: Literal["core", "pool"]
    roles: list[str]
    birthday_type: Literal["solar", "lunar"] | None
    birthday_solar: date | None
    birthday_lunar: dict[str, Any] | None
    taboo: list[str]
    gift_budget_min: Decimal | None
    gift_budget_max: Decimal | None
    note: str | None
    matched_person_id: int | None = None
    matched_nickname: str | None = None
    match_reason: str | None = None
    default_action: ImportAction = "create"


@dataclass(slots=True)
class PersonImportPreviewResult:
    headers: list[str]
    suggested_mapping: dict[str, str | None]
    total_rows: int
    duplicate_count: int
    items: list[PersonImportRowPreview] = field(default_factory=list)


@dataclass(slots=True)
class PersonImportConfirmItem:
    action: ImportAction
    nickname: str
    aliases: list[str] = field(default_factory=list)
    circle: Literal["core", "pool"] = "core"
    roles: list[str] = field(default_factory=lambda: ["customer"])
    birthday_type: Literal["solar", "lunar"] | None = None
    birthday_solar: date | None = None
    birthday_lunar: dict[str, Any] | None = None
    taboo: list[str] = field(default_factory=list)
    gift_budget_min: Decimal | None = None
    gift_budget_max: Decimal | None = None
    note: str | None = None
    matched_person_id: int | None = None


@dataclass(slots=True)
class PersonImportConfirmResult:
    created: int = 0
    merged: int = 0
    skipped: int = 0
    person_ids: list[int] = field(default_factory=list)


def build_template_xlsx() -> bytes:
    """生成 3 行示例的标准 `.xlsx` 老客名单导入模板。"""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "老客名单"
    ws.append(["称呼", "别名", "圈层", "角色", "生日", "禁忌", "送礼预算", "备注"])
    ws.append(
        [
            "王姐",
            "王总,王女士",
            "核心圈",
            "客户",
            "1985-08-15",
            "不吃辣,酒精过敏",
            "300-600",
            "杭州茶叶贸易，喜欢清淡武夷岩茶",
        ]
    )
    ws.append(
        [
            "李总",
            "老李",
            "核心圈",
            "决策人,经销商",
            "农历八月十五",
            "控糖",
            "800-1500",
            "年底企业采购负责人",
        ]
    )
    ws.append(
        [
            "小陈",
            "",
            "泛客池",
            "客户",
            "05-20",
            "",
            "200",
            "直播间首次咨询过礼盒",
        ]
    )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def guess_mapping(headers: list[str]) -> dict[str, str | None]:
    """按常见中英文表头猜测列映射。"""
    mapping: dict[str, str | None] = {key: None for key in _HEADER_HINTS}
    used: set[str] = set()
    for field_name, hints in _HEADER_HINTS.items():
        for header in headers:
            if header in used:
                continue
            low = header.strip().lower()
            if any(h in low for h in hints):
                mapping[field_name] = header
                used.add(header)
                break
    return mapping


def _split_list(raw: str | None, *, max_items: int = 20, max_len: int = 40) -> list[str]:
    if not raw:
        return []
    parts = re.split(r"[,，、;；/|]+", raw.strip())
    out: list[str] = []
    for p in parts:
        cleaned = strip_formula_prefix(p)[:max_len]
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out[:max_items]


def _parse_circle(raw: str | None) -> Literal["core", "pool"]:
    text = (raw or "").strip().lower()
    if not text:
        return "core"
    if any(tok in text for tok in _POOL_TOKENS):
        return "pool"
    if any(tok in text for tok in _CORE_TOKENS):
        return "core"
    return "core"


def _parse_roles(raw: str | None) -> list[str]:
    tokens = _split_list(raw, max_items=5, max_len=20)
    if not tokens:
        return ["customer"]
    out: list[str] = []
    for tok in tokens:
        mapped = _ROLE_ALIASES.get(tok.lower(), tok)
        if mapped and mapped not in out:
            out.append(mapped)
    return out[:5] or ["customer"]


def _parse_birthday(
    raw: str | None,
) -> tuple[Literal["solar", "lunar"] | None, date | None, dict[str, Any] | None]:
    text = (raw or "").strip()
    if not text:
        return None, None, None
    # Excel 导出的 datetime 字符串如 "1985-08-15 00:00:00"
    if " " in text and len(text) >= 10:
        text = text.split(" ", 1)[0]

    lunar_m = _LUNAR_NUM_RE.match(text)
    if lunar_m:
        is_leap = bool(lunar_m.group(1))
        month, day = int(lunar_m.group(2)), int(lunar_m.group(3))
        if 1 <= month <= 12 and 1 <= day <= 30:
            return "lunar", None, {"month": month, "day": day, "is_leap": is_leap}
        return None, None, None

    lunar_cn = _LUNAR_CN_RE.match(text)
    if lunar_cn:
        is_leap = bool(lunar_cn.group(1))
        month = _CN_MONTHS.get(lunar_cn.group(2), 0)
        day = _parse_cn_lunar_day(lunar_cn.group(3)) or 0
        if 1 <= month <= 12 and 1 <= day <= 30:
            return "lunar", None, {"month": month, "day": day, "is_leap": is_leap}
        return None, None, None

    full_m = _SOLAR_FULL_RE.match(text)
    if full_m:
        try:
            d = date(int(full_m.group(1)), int(full_m.group(2)), int(full_m.group(3)))
            if 1900 <= d.year <= 2100:
                return "solar", d, None
        except ValueError:
            return None, None, None

    md_m = _SOLAR_MD_RE.match(text)
    if md_m:
        try:
            d = date(2000, int(md_m.group(1)), int(md_m.group(2)))
            return "solar", d, None
        except ValueError:
            return None, None, None
    return None, None, None


def _norm_key(name: str) -> str:
    return re.sub(r"\s+", "", name.strip()).lower()


async def _load_existing_lookup(
    session: AsyncSession,
) -> tuple[dict[str, Person], dict[str, Person]]:
    """加载当前租户所有 confirmed 联系人的昵称与别名查重索引（RLS 自动限定当前 user_id）。"""
    rows = list(
        (await session.execute(select(Person).where(Person.status == "confirmed"))).scalars().all()
    )
    by_nickname: dict[str, Person] = {}
    by_alias: dict[str, Person] = {}
    for p in rows:
        nk = _norm_key(p.nickname)
        if nk:
            by_nickname[nk] = p
        for al in p.aliases or []:
            ak = _norm_key(str(al))
            if ak and ak not in by_alias:
                by_alias[ak] = p
    return by_nickname, by_alias


async def preview_import(
    session: AsyncSession,
    *,
    filename: str | None,
    content: bytes,
    mapping_override: dict[str, str | None] | None = None,
) -> PersonImportPreviewResult:
    """解析表格并与已有联系人查重，仅返回预览清单，绝不写库。"""
    if filename and filename.lower().endswith(".xlsx"):
        validate_xlsx_archive(content)
    headers, data_rows = product_import_service.parse_spreadsheet(filename, content)
    suggested = guess_mapping(headers)
    if mapping_override:
        for key in suggested:
            if key in mapping_override:
                val = mapping_override[key]
                suggested[key] = val if (val and val in headers) else None

    if not suggested.get("nickname"):
        # 回退到第 1 列作为称呼列，避免空映射无法预览
        suggested["nickname"] = headers[0]

    header_idx = {h: idx for idx, h in enumerate(headers)}
    by_nickname, by_alias = await _load_existing_lookup(session)

    def _cell(row: list[str], field_name: str) -> str:
        col = suggested.get(field_name)
        if not col:
            return ""
        idx = header_idx.get(col)
        if idx is None or idx >= len(row):
            return ""
        return row[idx].strip()

    items: list[PersonImportRowPreview] = []
    seen_in_file: set[str] = set()
    duplicate_count = 0

    for row_no, row in enumerate(data_rows, start=2):
        raw_nick = strip_formula_prefix(_cell(row, "nickname"))[:50]
        if not raw_nick:
            continue
        aliases = _split_list(_cell(row, "aliases"), max_items=10, max_len=50)
        circle = _parse_circle(_cell(row, "circle"))
        roles = _parse_roles(_cell(row, "roles"))
        b_type, b_solar, b_lunar = _parse_birthday(_cell(row, "birthday"))
        taboo = _split_list(_cell(row, "taboo"), max_items=20, max_len=40)
        budget_min, budget_max = product_import_service.parse_price_range(_cell(row, "budget"))
        raw_note = strip_formula_prefix(_cell(row, "note"))[:2000] or None

        nk = _norm_key(raw_nick)
        matched: Person | None = None
        match_reason: str | None = None
        if nk in by_nickname:
            matched = by_nickname[nk]
            match_reason = "与已有联系人重名"
        elif nk in by_alias:
            matched = by_alias[nk]
            match_reason = "命中已有联系人别名"
        else:
            for al in aliases:
                ak = _norm_key(al)
                if ak in by_nickname:
                    matched = by_nickname[ak]
                    match_reason = f"别名「{al}」命中已有联系人"
                    break
                if ak in by_alias:
                    matched = by_alias[ak]
                    match_reason = f"别名「{al}」命中已有别名"
                    break

        default_action: ImportAction = "create"
        if matched is not None:
            duplicate_count += 1
            default_action = "merge"
        elif nk in seen_in_file:
            duplicate_count += 1
            match_reason = "表内重复行"
            default_action = "skip"
        seen_in_file.add(nk)

        items.append(
            PersonImportRowPreview(
                row_index=row_no,
                nickname=raw_nick,
                aliases=aliases,
                circle=circle,
                roles=roles,
                birthday_type=b_type,
                birthday_solar=b_solar,
                birthday_lunar=b_lunar,
                taboo=taboo,
                gift_budget_min=budget_min,
                gift_budget_max=budget_max,
                note=raw_note,
                matched_person_id=matched.id if matched else None,
                matched_nickname=matched.nickname if matched else None,
                match_reason=match_reason,
                default_action=default_action,
            )
        )

    if not items:
        raise AppError(ErrorCode.VALIDATION_ERROR, "表格里没有可导入的有效联系人", status_code=400)

    return PersonImportPreviewResult(
        headers=headers,
        suggested_mapping=suggested,
        total_rows=len(items),
        duplicate_count=duplicate_count,
        items=items,
    )


def _merge_unique(existing: list[str] | None, incoming: list[str], *, limit: int) -> list[str]:
    out = [str(x).strip() for x in (existing or []) if str(x).strip()]
    for item in incoming:
        cleaned = item.strip()
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out[:limit]


async def confirm_import(
    session: AsyncSession,
    *,
    user_id: int,
    items: list[PersonImportConfirmItem],
) -> PersonImportConfirmResult:
    """单事务执行人工确认后的老客名单导入（create / merge / skip）。"""
    if not items:
        raise AppError(ErrorCode.VALIDATION_ERROR, "没有可确认的导入条目", status_code=400)
    if len(items) > MAX_IMPORT_ROWS:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"单次最多确认导入 {MAX_IMPORT_ROWS} 位联系人",
            status_code=400,
        )

    result = PersonImportConfirmResult()

    for item in items:
        if item.action == "skip":
            result.skipped += 1
            continue

        clean_nick = strip_formula_prefix(item.nickname)[:50]
        if not clean_nick:
            result.skipped += 1
            continue

        if item.action == "merge" and item.matched_person_id is not None:
            existing = await session.get(Person, item.matched_person_id)
            if existing is None:
                result.skipped += 1
                continue
            rel = (
                await session.execute(
                    select(Relationship).where(Relationship.person_id == existing.id)
                )
            ).scalar_one_or_none()

            extra_aliases = list(item.aliases)
            if _norm_key(clean_nick) != _norm_key(existing.nickname):
                extra_aliases.insert(0, clean_nick)
            merged_aliases = _merge_unique(existing.aliases, extra_aliases, limit=20)
            if merged_aliases:
                existing.aliases = merged_aliases
            if item.note:
                clean_note = strip_formula_prefix(item.note)[:2000]
                if not existing.note:
                    existing.note = clean_note
                elif clean_note not in existing.note:
                    existing.note = f"{existing.note}\n{clean_note}"[:2000]
            session.add(existing)

            if rel is not None:
                if item.roles:
                    rel.roles = _merge_unique(rel.roles, item.roles, limit=5)
                if item.taboo:
                    rel.taboo = _merge_unique(rel.taboo, item.taboo, limit=20)
                if rel.birthday_type is None and item.birthday_type is not None:
                    rel.birthday_type = item.birthday_type
                    rel.birthday_solar = item.birthday_solar
                    rel.birthday_lunar = item.birthday_lunar
                if rel.gift_budget_min is None and item.gift_budget_min is not None:
                    rel.gift_budget_min = item.gift_budget_min
                if rel.gift_budget_max is None and item.gift_budget_max is not None:
                    rel.gift_budget_max = item.gift_budget_max
                session.add(rel)

            result.merged += 1
            if existing.id is not None:
                result.person_ids.append(existing.id)
            continue

        # create
        person = Person(
            user_id=user_id,
            nickname=clean_nick,
            aliases=item.aliases or None,
            note=strip_formula_prefix(item.note)[:2000] if item.note else None,
            status="confirmed",
        )
        session.add(person)
        await session.flush()

        rel = Relationship(
            user_id=user_id,
            person_id=person.id or 0,
            circle=item.circle,
            roles=item.roles or ["customer"],
            stage="new",
            stage_source="auto",
            birthday_type=item.birthday_type,
            birthday_solar=item.birthday_solar,
            birthday_lunar=item.birthday_lunar,
            gift_budget_min=item.gift_budget_min,
            gift_budget_max=item.gift_budget_max,
            taboo=item.taboo or None,
        )
        session.add(rel)
        result.created += 1
        if person.id is not None:
            result.person_ids.append(person.id)

    await session.commit()
    logger.info(
        "person import confirmed user_id=%s created=%s merged=%s skipped=%s",
        user_id,
        result.created,
        result.merged,
        result.skipped,
    )
    return result
