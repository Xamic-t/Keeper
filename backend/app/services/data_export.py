"""合法个人档案导出与全量便携备份服务（v1.1.1）。

职责边界：
  · 零 fastapi 依赖，完全可脱离 HTTP 单测；
  · 严格依赖 PostgreSQL RLS 隔离租户，查询绝不写 `where user_id`；
  · 日志仅记 person_id / 格式 / 计数，绝不输出任何 PII 原文；
  · 所有 CSV/表格单元格均经公式注入中和（拦截 `= + - @ \\t \\r \\n`）；
  · 绝不导出密码哈希、推送通道密钥、同步令牌哈希或服务器本地文件路径。
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.sanitize import neutralize_formula_cell
from app.models.event import Event
from app.models.fact import Fact, Tag
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.person_tag import PersonTag
from app.models.preference import InferredPreference
from app.models.product import Product
from app.models.profile_field import ProfileField
from app.models.relationship import Relationship
from app.models.todo import Todo
from app.models.todo_template import TodoTemplate
from app.services import redactor

logger = logging.getLogger(__name__)

_SUPPORTED_FORMATS = frozenset({"md", "json"})
_UNSAFE_FILENAME_RE = re.compile(r"[^\w\u4e00-\u9fff-]+")
_ASCII_ONLY_RE = re.compile(r"[^A-Za-z0-9._-]+")

_LAYER_ORDER: tuple[tuple[str, str], ...] = (
    ("meta", "元数据层 (meta)"),
    ("behavior", "行为层 (behavior)"),
    ("attitude", "态度层 (attitude)"),
    ("unclassified", "其他活跃事实"),
)

_WECHAT_KEYS = frozenset({"wechat", "wx", "vx", "wxid", "wechat_id", "微信号", "微信"})
_PHONE_KEYS = frozenset({"phone", "mobile", "tel", "telephone", "手机号", "电话"})
_EMAIL_KEYS = frozenset({"email", "mail", "邮箱"})
_ADDRESS_KEYS = frozenset({"address", "addr", "收货地址", "地址"})
_ID_KEYS = frozenset({"id_card", "id_number", "id_num", "identity", "身份证", "证件号"})


@dataclass(frozen=True, slots=True)
class ExportBundle:
    """可下载导出产物。"""

    content: str
    media_type: str
    filename: str
    content_disposition: str


def neutralize_csv_cell(value: Any) -> str:
    """对 CSV/表格单元格做公式注入中和（拦截 `= + - @ \\t \\r \\n`）。"""
    return neutralize_formula_cell(value)


def render_csv_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    """将表头与行数据渲染为防公式注入的 CSV 文本。"""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([neutralize_csv_cell(col) for col in headers])
    for row in rows:
        writer.writerow([neutralize_csv_cell(cell) for cell in row])
    return buf.getvalue()


def _safe_md_cell(value: Any) -> str:
    """Markdown 表格单元格安全转义：防公式注入 + 去换行 + 转义竖线。"""
    cleaned = neutralize_csv_cell(value)
    cleaned = cleaned.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return cleaned.replace("|", r"\|")


def _safe_filename_stem(text: str, fallback: str = "person") -> str:
    cleaned = _UNSAFE_FILENAME_RE.sub("_", (text or "").strip()).strip("_")
    return cleaned[:60] or fallback


def build_content_disposition(ascii_filename: str, utf8_filename: str | None = None) -> str:
    """构造兼容 RFC 5987 的 Content-Disposition 头，避免非 latin-1 字符报错。"""
    safe_ascii = _ASCII_ONLY_RE.sub("_", ascii_filename).strip("_") or "export.txt"
    if not utf8_filename or utf8_filename == safe_ascii:
        return f'attachment; filename="{safe_ascii}"'
    encoded = quote(utf8_filename, safe="")
    return f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{encoded}"


def _validate_format(fmt: str) -> str:
    normalized = (fmt or "").strip().lower()
    if normalized not in _SUPPORTED_FORMATS:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "不支持的导出格式，仅支持 md 或 json",
            status_code=400,
        )
    return normalized


def _iso(dt: Any) -> str | None:
    if dt is None:
        return None
    return dt.isoformat()


def _serialize_relationship(rel: Relationship | None) -> dict[str, Any]:
    if rel is None:
        return {
            "circle": "core",
            "roles": [],
            "stage": "new",
            "stage_source": "auto",
            "value_tier": "unknown",
            "birthday_type": None,
            "birthday_solar": None,
            "birthday_lunar": None,
            "gift_budget_min": None,
            "gift_budget_max": None,
            "taboo": [],
            "temp_score": None,
            "temp_trend": None,
            "last_interaction_at": None,
            "total_in": "0.00",
            "total_out": "0.00",
        }
    return {
        "circle": rel.circle,
        "roles": list(rel.roles or []),
        "stage": rel.stage,
        "stage_source": rel.stage_source,
        "value_tier": rel.value_tier,
        "birthday_type": rel.birthday_type,
        "birthday_solar": _iso(rel.birthday_solar),
        "birthday_lunar": rel.birthday_lunar,
        "gift_budget_min": str(rel.gift_budget_min) if rel.gift_budget_min is not None else None,
        "gift_budget_max": str(rel.gift_budget_max) if rel.gift_budget_max is not None else None,
        "taboo": list(rel.taboo or []),
        "temp_score": rel.temp_score,
        "temp_trend": rel.temp_trend,
        "last_interaction_at": _iso(rel.last_interaction_at),
        "total_in": str(rel.total_in),
        "total_out": str(rel.total_out),
    }


def _serialize_fact(fact: Fact) -> dict[str, Any]:
    return {
        "id": fact.id,
        "person_id": fact.person_id,
        "content": fact.content,
        "category": fact.category,
        "layer": fact.layer,
        "weight": fact.weight,
        "confidence": fact.confidence,
        "evidence": fact.evidence,
        "status": fact.status,
        "captured_by": fact.captured_by,
        "captured_at": _iso(fact.captured_at),
        "tag_hint": fact.tag_hint,
        "scene_role": fact.scene_role,
        "ends_at": _iso(fact.ends_at),
        "created_at": _iso(fact.created_at),
    }


def _serialize_ledger(item: Ledger) -> dict[str, Any]:
    return {
        "id": item.id,
        "person_id": item.person_id,
        "direction": item.direction,
        "kind": item.kind,
        "amount": str(item.amount),
        "currency": item.currency,
        "occurred_at": _iso(item.occurred_at),
        "due_date": _iso(item.due_date),
        "settled_at": _iso(item.settled_at),
        "note": item.note,
        "status": item.status,
        "created_at": _iso(item.created_at),
    }


def _serialize_event(item: Event) -> dict[str, Any]:
    return {
        "id": item.id,
        "person_id": item.person_id,
        "type": item.type,
        "title": item.title,
        "occurs_on": _iso(item.occurs_on),
        "rrule": item.rrule,
        "lunar": item.lunar,
        "status": item.status,
        "is_done": bool(item.is_done),
        "created_at": _iso(item.created_at),
    }


def _serialize_todo(item: Todo) -> dict[str, Any]:
    return {
        "id": item.id,
        "person_id": item.person_id,
        "title": item.title,
        "detail": item.detail,
        "source": item.source,
        "ai_reason": item.ai_reason,
        "due_date": _iso(item.due_date),
        "status": item.status,
        "remind_policy": item.remind_policy,
        "remind_offsets": list(item.remind_offsets or []),
        "done_at": _iso(item.done_at),
        "created_at": _iso(item.created_at),
    }


def _snippet(text: str | None, max_len: int = 240) -> str:
    compact = re.sub(r"\s+", " ", (text or "").strip())
    if len(compact) <= max_len:
        return compact
    return compact[: max_len - 1] + "…"


def _build_recent_communications(
    raw_inputs: Sequence[RawInput], segments: Sequence[ChatSegment]
) -> list[dict[str, Any]]:
    by_raw: dict[int, list[ChatSegment]] = {}
    orphan_segments: list[ChatSegment] = []
    known_raw_ids = {r.id for r in raw_inputs if r.id is not None}

    for seg in segments:
        if seg.raw_input_id in known_raw_ids:
            by_raw.setdefault(seg.raw_input_id, []).append(seg)
        else:
            orphan_segments.append(seg)

    summaries: list[dict[str, Any]] = []
    for raw in raw_inputs:
        segs = sorted(by_raw.get(raw.id or -1, []), key=lambda s: (s.seq, s.id or 0))
        said_times = [s.said_at for s in segs if s.said_at is not None]
        last_said = max(said_times) if said_times else None
        if segs:
            preview = " / ".join(
                f"{'我' if s.speaker == 'me' else '对方'}: {_snippet(s.content, 80)}"
                for s in segs[:4]
            )
            summary_text = _snippet(preview, 280)
        else:
            summary_text = _snippet(raw.raw_text or raw.ocr_text, 280)
        summaries.append(
            {
                "raw_input_id": raw.id,
                "kind": raw.kind,
                "source_channel": raw.source_channel,
                "status": raw.status,
                "created_at": _iso(raw.created_at),
                "last_said_at": _iso(last_said),
                "segment_count": len(segs),
                "summary": summary_text,
            }
        )

    if orphan_segments:
        min_dt = datetime.min.replace(tzinfo=UTC)
        segs = sorted(orphan_segments, key=lambda s: s.said_at or min_dt)
        preview = " / ".join(
            f"{'我' if s.speaker == 'me' else '对方'}: {_snippet(s.content, 80)}"
            for s in segs[-4:]
        )
        summaries.append(
            {
                "raw_input_id": None,
                "kind": "chat_segments",
                "source_channel": "web",
                "status": "done",
                "created_at": None,
                "last_said_at": _iso(segs[-1].said_at),
                "segment_count": len(segs),
                "summary": _snippet(preview, 280),
            }
        )
    return summaries


def _collect_taboos(rel: Relationship | None, facts: Sequence[Fact]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for entry in (rel.taboo if rel else []) or []:
        text = str(entry).strip()
        if text and text not in seen:
            seen.add(text)
            items.append({"content": text, "source": "relationship", "evidence": None})
    for fact in facts:
        if fact.category != "taboo":
            continue
        text = fact.content.strip()
        if text and text not in seen:
            seen.add(text)
            items.append({"content": text, "source": "fact", "evidence": fact.evidence})
    return items


def _group_layered_facts(facts: Sequence[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {
        "meta": [],
        "behavior": [],
        "attitude": [],
        "unclassified": [],
    }
    for fact in facts:
        layer = fact.get("layer")
        bucket = layer if layer in ("meta", "behavior", "attitude") else "unclassified"
        grouped[bucket].append(fact)
    return grouped


def _render_person_dossier_md(dossier: dict[str, Any]) -> str:
    person = dossier["person"]
    rel = dossier["relationship"]
    lines: list[str] = [
        f"# {person['nickname']} · 私域记忆档案",
        "",
        f"- 导出时间：{dossier['exported_at']}",
        f"- 主体类型：{person['subject_type']} · 圈层：{rel['circle']} · 关系阶段：{rel['stage']}",
    ]
    if person["aliases"]:
        lines.append(f"- 别名：{'、'.join(str(a) for a in person['aliases'])}")
    if rel["roles"]:
        lines.append(f"- 角色：{'、'.join(str(r) for r in rel['roles'])}")
    if person["persona_tags"]:
        lines.append(f"- 人群标签：{'、'.join(str(t) for t in person['persona_tags'])}")
    if dossier["tags"]["person_tags"]:
        pt_labels = [
            f"{t['label']}({t['category']})" for t in dossier["tags"]["person_tags"]
        ]
        lines.append(f"- 人设标签：{'、'.join(pt_labels)}")
    if dossier["tags"]["derived_tags"]:
        dt_labels = [f"{t['key']}:{t['value']}" for t in dossier["tags"]["derived_tags"]]
        lines.append(f"- 派生标签：{'、'.join(dt_labels)}")
    if rel["birthday_solar"] or rel["birthday_lunar"]:
        bday = rel["birthday_solar"] or json.dumps(rel["birthday_lunar"], ensure_ascii=False)
        lines.append(f"- 生日（{rel['birthday_type'] or '未标'}）：{bday}")
    if rel["gift_budget_min"] is not None or rel["gift_budget_max"] is not None:
        lines.append(
            f"- 送礼预算：{rel['gift_budget_min'] or '未设'} ~ {rel['gift_budget_max'] or '未设'}"
        )
    if person["note"]:
        lines.append(f"- 备注：{person['note']}")
    if person["summary"]:
        lines.extend(["", "## 画像综述", "", person["summary"]])

    lines.extend(["", "## 禁忌与红线", ""])
    if dossier["taboos"]:
        for item in dossier["taboos"]:
            ev = f"（依据：{item['evidence']}）" if item.get("evidence") else ""
            lines.append(f"- {item['content']}{ev}")
    else:
        lines.append("- 暂无禁忌记录")

    lines.extend(["", "## 分层活跃事实", ""])
    has_facts = False
    for layer_key, layer_title in _LAYER_ORDER:
        bucket = dossier["layered_facts"][layer_key]
        if not bucket:
            continue
        has_facts = True
        lines.extend(
            [
                f"### {layer_title}",
                "",
                "| 分类 | 事实内容 | 依据 | 置信度 |",
                "|---|---|---|---|",
            ]
        )
        for fact in bucket:
            lines.append(
                f"| {_safe_md_cell(fact['category'])} | {_safe_md_cell(fact['content'])} "
                f"| {_safe_md_cell(fact.get('evidence') or '')} "
                f"| {_safe_md_cell(round(float(fact['confidence']), 2))} |"
            )
        lines.append("")
    if not has_facts:
        lines.extend(["暂无活跃事实。", ""])

    ledger_summary = dossier["ledger"]["summary"]
    lines.extend(
        [
            "## 往来与互动记录",
            "",
            f"- 累计收到：{ledger_summary['total_in']} · 累计付出：{ledger_summary['total_out']} "
            f"· 共 {ledger_summary['count']} 笔",
            "",
        ]
    )
    if dossier["ledger"]["items"]:
        lines.extend(
            [
                "| 日期 | 方向 | 类型 | 金额 | 备注 |",
                "|---|---|---|---|---|",
            ]
        )
        for row in dossier["ledger"]["items"]:
            direction = "收到" if row["direction"] == "in" else "付出"
            lines.append(
                f"| {_safe_md_cell(row['occurred_at'])} | {_safe_md_cell(direction)} "
                f"| {_safe_md_cell(row['kind'])} | {_safe_md_cell(row['amount'])} "
                f"| {_safe_md_cell(row.get('note') or '')} |"
            )
        lines.append("")

    lines.extend(["## 重要日期与事件", ""])
    if dossier["events"]:
        lines.extend(["| 日期 | 类型 | 标题 | 重复规则 |", "|---|---|---|---|"])
        for ev in dossier["events"]:
            lines.append(
                f"| {_safe_md_cell(ev['occurs_on'])} | {_safe_md_cell(ev['type'])} "
                f"| {_safe_md_cell(ev['title'])} | {_safe_md_cell(ev.get('rrule') or '')} |"
            )
        lines.append("")
    else:
        lines.extend(["暂无事件记录。", ""])

    lines.extend(["## 近期沟通摘要", ""])
    if dossier["recent_communications"]:
        lines.extend(["| 时间 | 渠道/类型 | 片段数 | 摘要 |", "|---|---|---|---|"])
        for comm in dossier["recent_communications"]:
            ts = comm.get("last_said_at") or comm.get("created_at") or ""
            channel = f"{comm['source_channel']}/{comm['kind']}"
            lines.append(
                f"| {_safe_md_cell(ts)} | {_safe_md_cell(channel)} "
                f"| {_safe_md_cell(comm['segment_count'])} | {_safe_md_cell(comm['summary'])} |"
            )
        lines.append("")
    else:
        lines.extend(["暂无近期沟通记录。", ""])

    if dossier["todos"]:
        lines.extend(["## 关联待办", ""])
        for td in dossier["todos"]:
            due = f"（截止 {td['due_date']}）" if td.get("due_date") else ""
            lines.append(f"- [{td['status']}] {td['title']}{due}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


async def export_person_dossier(
    session: AsyncSession,
    person_id: int,
    fmt: str = "md",
) -> ExportBundle:
    """导出单人完整私域记忆档案（Markdown / JSON 附件，严格依赖 RLS）。"""
    normalized_fmt = _validate_format(fmt)

    person = await session.get(Person, person_id)
    if person is None or person.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    rel = (
        await session.execute(select(Relationship).where(Relationship.person_id == person_id))
    ).scalar_one_or_none()

    now = datetime.now(UTC)
    facts = list(
        (
            await session.execute(
                select(Fact)
                .where(
                    Fact.person_id == person_id,
                    Fact.status == "confirmed",
                    Fact.deleted_at.is_(None),
                )
                .order_by(Fact.weight.desc(), Fact.created_at.desc(), Fact.id.desc())
            )
        )
        .scalars()
        .all()
    )
    person_tags = list(
        (
            await session.execute(
                select(PersonTag)
                .where(PersonTag.person_id == person_id)
                .order_by(PersonTag.is_pinned.desc(), PersonTag.category, PersonTag.id)
            )
        )
        .scalars()
        .all()
    )
    derived_tags = list(
        (
            await session.execute(
                select(Tag)
                .where(
                    Tag.person_id == person_id,
                    or_(Tag.expires_at.is_(None), Tag.expires_at > now),
                )
                .order_by(Tag.key, Tag.value)
            )
        )
        .scalars()
        .all()
    )
    ledgers = list(
        (
            await session.execute(
                select(Ledger)
                .where(
                    Ledger.person_id == person_id,
                    Ledger.status == "confirmed",
                    Ledger.deleted_at.is_(None),
                )
                .order_by(Ledger.occurred_at.desc(), Ledger.id.desc())
            )
        )
        .scalars()
        .all()
    )
    events = list(
        (
            await session.execute(
                select(Event)
                .where(
                    Event.person_id == person_id,
                    Event.status == "confirmed",
                    Event.deleted_at.is_(None),
                )
                .order_by(Event.occurs_on.desc(), Event.id.desc())
            )
        )
        .scalars()
        .all()
    )
    todos = list(
        (
            await session.execute(
                select(Todo)
                .where(Todo.person_id == person_id, Todo.deleted_at.is_(None))
                .order_by(Todo.created_at.desc(), Todo.id.desc())
            )
        )
        .scalars()
        .all()
    )
    inferred_prefs = list(
        (
            await session.execute(
                select(InferredPreference)
                .where(
                    InferredPreference.person_id == person_id,
                    InferredPreference.status == "active",
                )
                .order_by(InferredPreference.confidence.desc(), InferredPreference.id.desc())
            )
        )
        .scalars()
        .all()
    )
    raw_inputs = list(
        (
            await session.execute(
                select(RawInput)
                .where(RawInput.person_id == person_id, RawInput.status != "ignored")
                .order_by(RawInput.created_at.desc(), RawInput.id.desc())
                .limit(20)
            )
        )
        .scalars()
        .all()
    )
    raw_ids = [r.id for r in raw_inputs if r.id is not None]
    seg_filter = (
        or_(ChatSegment.person_id == person_id, ChatSegment.raw_input_id.in_(raw_ids))
        if raw_ids
        else (ChatSegment.person_id == person_id)
    )
    segments = list(
        (
            await session.execute(
                select(ChatSegment)
                .where(seg_filter)
                .order_by(ChatSegment.said_at.desc().nullslast(), ChatSegment.id.desc())
                .limit(60)
            )
        )
        .scalars()
        .all()
    )

    serialized_facts = [_serialize_fact(f) for f in facts]
    rel_dict = _serialize_relationship(rel)
    dossier: dict[str, Any] = {
        "schema_version": "keeper.person_dossier.v1",
        "exported_at": now.isoformat(),
        "person": {
            "id": person.id,
            "nickname": person.nickname,
            "aliases": list(person.aliases or []),
            "subject_type": person.subject_type,
            "persona_tags": list(person.persona_tags or []),
            "platform_ids": dict(person.platform_ids or {}),
            "contact": dict(person.contact or {}),
            "profile": dict(person.profile or {}),
            "note": person.note,
            "summary": person.summary,
            "created_at": _iso(person.created_at),
            "updated_at": _iso(person.updated_at),
        },
        "relationship": rel_dict,
        "tags": {
            "persona_tags": list(person.persona_tags or []),
            "person_tags": [
                {
                    "id": pt.id,
                    "label": pt.label,
                    "category": pt.category,
                    "is_pinned": bool(pt.is_pinned),
                }
                for pt in person_tags
            ],
            "derived_tags": [{"key": t.key, "value": t.value} for t in derived_tags],
        },
        "taboos": _collect_taboos(rel, facts),
        "layered_facts": _group_layered_facts(serialized_facts),
        "facts": serialized_facts,
        "ledger": {
            "summary": {
                "total_in": rel_dict["total_in"],
                "total_out": rel_dict["total_out"],
                "count": len(ledgers),
            },
            "items": [_serialize_ledger(item) for item in ledgers],
        },
        "events": [_serialize_event(item) for item in events],
        "todos": [_serialize_todo(item) for item in todos],
        "inferred_preferences": [
            {
                "kind": ip.kind,
                "product_id": ip.product_id,
                "label": ip.label,
                "price_label": ip.price_label,
                "reason": ip.reason,
                "confidence": ip.confidence,
            }
            for ip in inferred_prefs
        ],
        "recent_communications": _build_recent_communications(raw_inputs, segments),
    }

    stem = _safe_filename_stem(person.nickname, fallback=f"person-{person_id}")
    if normalized_fmt == "json":
        content = json.dumps(dossier, ensure_ascii=False, indent=2)
        media_type = "application/json; charset=utf-8"
        ascii_name = f"keeper-person-{person_id}.json"
        utf8_name = f"keeper-{stem}-{person_id}.json"
    else:
        content = _render_person_dossier_md(dossier)
        media_type = "text/markdown; charset=utf-8"
        ascii_name = f"keeper-person-{person_id}.md"
        utf8_name = f"keeper-{stem}-{person_id}.md"

    logger.info(
        "export_person_dossier person_id=%s fmt=%s facts=%d ledger=%d events=%d",
        person_id,
        normalized_fmt,
        len(serialized_facts),
        len(ledgers),
        len(events),
    )
    return ExportBundle(
        content=content,
        media_type=media_type,
        filename=utf8_name,
        content_disposition=build_content_disposition(ascii_name, utf8_name),
    )


class _BackupRedactor:
    """跨整份备份共享确定性 name_map，确保同一实体在全表一致映射为 [PERSON_N]。"""

    def __init__(self, known_names: Iterable[str]) -> None:
        self.known_names = [n.strip() for n in known_names if n and n.strip()]
        self.name_map: dict[str, str] = {}
        self.entity_counts: dict[str, int] = {}

    def _merge_counts(self, counts: dict[str, int]) -> None:
        for key, value in counts.items():
            self.entity_counts[key] = self.entity_counts.get(key, 0) + value

    def redact_name(self, raw_name: str | None) -> str | None:
        if raw_name is None:
            return None
        name = raw_name.strip()
        if not name:
            return ""
        if name not in self.name_map:
            self.name_map[name] = f"[PERSON_{len(self.name_map) + 1}]"
        self.entity_counts["person"] = self.entity_counts.get("person", 0) + 1
        return self.name_map[name]

    def redact_text(self, value: str | None) -> str | None:
        if value is None:
            return None
        if not value:
            return ""
        res = redactor.redact_text(value, known_names=self.known_names, name_map=self.name_map)
        self._merge_counts(res.entity_counts)
        return res.text

    @staticmethod
    def _sensitive_placeholder(lower_key: str) -> tuple[str, str] | None:
        if lower_key in _WECHAT_KEYS:
            return "wechat", "[WECHAT]"
        if lower_key in _PHONE_KEYS:
            return "phone", "[PHONE]"
        if lower_key in _EMAIL_KEYS:
            return "email", "[EMAIL]"
        if lower_key in _ADDRESS_KEYS:
            return "address", "[ADDRESS]"
        if lower_key in _ID_KEYS:
            return "id_num", "[ID_NUM]"
        return None

    def _redact_value(self, val: Any, *, lower_key: str = "") -> Any:
        if isinstance(val, dict):
            return self.redact_mapping(val)
        if isinstance(val, list):
            return [self._redact_value(item, lower_key=lower_key) for item in val]
        if isinstance(val, str) and val.strip():
            sensitive = self._sensitive_placeholder(lower_key)
            if sensitive is not None:
                entity_key, placeholder = sensitive
                self.entity_counts[entity_key] = self.entity_counts.get(entity_key, 0) + 1
                return placeholder
            return self.redact_text(val)
        return val

    def redact_mapping(self, data: dict[str, Any]) -> dict[str, Any]:
        return {
            key: self._redact_value(val, lower_key=str(key).strip().lower())
            for key, val in data.items()
        }


def _apply_backup_redaction(backup: dict[str, Any]) -> dict[str, Any]:
    known_names: list[str] = []
    for p in backup["persons"]:
        if p.get("nickname"):
            known_names.append(str(p["nickname"]))
        for alias in p.get("aliases") or []:
            if alias:
                known_names.append(str(alias))

    red = _BackupRedactor(known_names)
    for p in backup["persons"]:
        p["nickname"] = red.redact_name(p.get("nickname"))
        p["aliases"] = [red.redact_name(a) for a in (p.get("aliases") or []) if a]
        p["persona_tags"] = [red.redact_text(t) for t in (p.get("persona_tags") or [])]
        p["platform_ids"] = red.redact_mapping(p.get("platform_ids") or {})
        p["contact"] = red.redact_mapping(p.get("contact") or {})
        p["profile"] = red.redact_mapping(p.get("profile") or {})
        p["note"] = red.redact_text(p.get("note"))
        p["summary"] = red.redact_text(p.get("summary"))
        rel = p.get("relationship") or {}
        if "taboo" in rel:
            rel["taboo"] = [red.redact_text(t) for t in (rel.get("taboo") or [])]
        for pt in p.get("person_tags") or []:
            pt["label"] = red.redact_text(pt.get("label"))
        for dt in p.get("derived_tags") or []:
            dt["value"] = red.redact_text(dt.get("value"))

    for fact in backup["facts"]:
        fact["content"] = red.redact_text(fact.get("content"))
        fact["evidence"] = red.redact_text(fact.get("evidence"))
        fact["tag_hint"] = red.redact_text(fact.get("tag_hint"))

    for row in backup["ledger"]:
        row["note"] = red.redact_text(row.get("note"))

    for ev in backup["events"]:
        ev["title"] = red.redact_text(ev.get("title"))

    for td in backup["todos"]:
        td["title"] = red.redact_text(td.get("title"))
        td["detail"] = red.redact_text(td.get("detail"))
        td["ai_reason"] = red.redact_text(td.get("ai_reason"))

    for tpl in backup["todo_templates"]:
        tpl["title"] = red.redact_text(tpl.get("title"))
        tpl["detail"] = red.redact_text(tpl.get("detail"))

    for prod in backup["products"]:
        prod["name"] = red.redact_text(prod.get("name"))
        prod["selling_points"] = red.redact_text(prod.get("selling_points"))
        prod["target_audience"] = red.redact_text(prod.get("target_audience"))

    for pref in backup["inferred_preferences"]:
        pref["label"] = red.redact_text(pref.get("label"))
        pref["reason"] = red.redact_text(pref.get("reason"))
        pref["cluster_summary"] = red.redact_text(pref.get("cluster_summary"))

    for raw in backup["raw_inputs"]:
        raw["original_filename"] = red.redact_text(raw.get("original_filename"))
        raw["raw_text"] = red.redact_text(raw.get("raw_text"))
        raw["ocr_text"] = red.redact_text(raw.get("ocr_text"))

    for seg in backup["chat_segments"]:
        seg["content"] = red.redact_text(seg.get("content"))

    backup["redaction_summary"] = dict(red.entity_counts)
    return backup


def _render_backup_md(backup: dict[str, Any]) -> str:
    counts = backup["counts"]
    lines: list[str] = [
        "# Keeper 个人数据全量备份",
        "",
        f"- 导出时间：{backup['exported_at']}",
        f"- 脱敏状态：{'已确定性脱敏' if backup['redacted'] else '原始完整数据'}",
        f"- 统计：联系人 {counts['persons']} 人 · 事实 {counts['facts']} 条 · "
        f"往来 {counts['ledger']} 笔 · 事件 {counts['events']} 条 · "
        f"待办 {counts['todos']} 条 · 产品 {counts['products']} 件",
        "",
        "## 联系人总览",
        "",
    ]
    if backup["persons"]:
        lines.extend(
            [
                "| ID | 昵称 | 圈层 | 阶段 | 人群标签 | 禁忌 | 备注 |",
                "|---|---|---|---|---|---|---|",
            ]
        )
        for p in backup["persons"]:
            rel = p.get("relationship") or {}
            lines.append(
                f"| {_safe_md_cell(p['id'])} | {_safe_md_cell(p['nickname'])} "
                f"| {_safe_md_cell(rel.get('circle', ''))} | {_safe_md_cell(rel.get('stage', ''))} "
                f"| {_safe_md_cell('、'.join(p.get('persona_tags') or []))} "
                f"| {_safe_md_cell('、'.join(rel.get('taboo') or []))} "
                f"| {_safe_md_cell(p.get('note') or '')} |"
            )
        lines.append("")
    else:
        lines.extend(["暂无联系人数据。", ""])

    lines.extend(["## 事实明细", ""])
    if backup["facts"]:
        lines.extend(
            [
                "| 联系人ID | 层级 | 分类 | 内容 | 依据 | 状态 |",
                "|---|---|---|---|---|---|",
            ]
        )
        for f in backup["facts"]:
            lines.append(
                f"| {_safe_md_cell(f['person_id'])} | {_safe_md_cell(f.get('layer') or '')} "
                f"| {_safe_md_cell(f['category'])} | {_safe_md_cell(f['content'])} "
                f"| {_safe_md_cell(f.get('evidence') or '')} | {_safe_md_cell(f['status'])} |"
            )
        lines.append("")
    else:
        lines.extend(["暂无事实数据。", ""])

    lines.extend(["## 往来记录", ""])
    if backup["ledger"]:
        lines.extend(
            [
                "| 联系人ID | 日期 | 方向 | 类型 | 金额 | 备注 |",
                "|---|---|---|---|---|---|",
            ]
        )
        for row in backup["ledger"]:
            lines.append(
                f"| {_safe_md_cell(row['person_id'])} | {_safe_md_cell(row['occurred_at'])} "
                f"| {_safe_md_cell(row['direction'])} | {_safe_md_cell(row['kind'])} "
                f"| {_safe_md_cell(row['amount'])} | {_safe_md_cell(row.get('note') or '')} |"
            )
        lines.append("")
    else:
        lines.extend(["暂无往来记录。", ""])

    lines.extend(["## 事件与待办", ""])
    if backup["events"]:
        lines.extend(["| 日期 | 联系人ID | 类型 | 标题 |", "|---|---|---|---|"])
        for ev in backup["events"]:
            lines.append(
                f"| {_safe_md_cell(ev['occurs_on'])} | {_safe_md_cell(ev.get('person_id') or '')} "
                f"| {_safe_md_cell(ev['type'])} | {_safe_md_cell(ev['title'])} |"
            )
        lines.append("")
    if backup["todos"]:
        lines.extend(["| 状态 | 截止日 | 标题 | 备注 |", "|---|---|---|---|"])
        for td in backup["todos"]:
            lines.append(
                f"| {_safe_md_cell(td['status'])} | {_safe_md_cell(td.get('due_date') or '')} "
                f"| {_safe_md_cell(td['title'])} | {_safe_md_cell(td.get('detail') or '')} |"
            )
        lines.append("")

    if backup["products"]:
        lines.extend(
            [
                "## 产品库",
                "",
                "| 名称 | 分类 | 价格区间 | 状态 | 卖点 |",
                "|---|---|---|---|---|",
            ]
        )
        for prod in backup["products"]:
            price = f"{prod.get('price_min') or ''}~{prod.get('price_max') or ''}".strip("~")
            lines.append(
                f"| {_safe_md_cell(prod['name'])} | {_safe_md_cell(prod['category'])} "
                f"| {_safe_md_cell(price)} | {_safe_md_cell(prod['status'])} "
                f"| {_safe_md_cell(prod.get('selling_points') or '')} |"
            )
        lines.append("")

    if backup["chat_segments"]:
        lines.extend(
            [
                "## 近期沟通片段",
                "",
                "| 联系人ID | 时间 | 说话人 | 内容 |",
                "|---|---|---|---|",
            ]
        )
        for seg in backup["chat_segments"][:100]:
            lines.append(
                f"| {_safe_md_cell(seg.get('person_id') or '')} "
                f"| {_safe_md_cell(seg.get('said_at') or '')} "
                f"| {_safe_md_cell(seg['speaker'])} | {_safe_md_cell(seg['content'])} |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


async def export_user_backup(
    session: AsyncSession,
    fmt: str = "json",
    redact: bool = False,
) -> ExportBundle:
    """导出当前用户全量可迁移个人业务数据备份（JSON / Markdown，可选确定性脱敏）。"""
    normalized_fmt = _validate_format(fmt)
    now = datetime.now(UTC)

    persons = list(
        (
            await session.execute(
                select(Person).where(Person.deleted_at.is_(None)).order_by(Person.id)
            )
        )
        .scalars()
        .all()
    )
    relationships = list(
        (await session.execute(select(Relationship).order_by(Relationship.person_id)))
        .scalars()
        .all()
    )
    rel_by_person = {r.person_id: r for r in relationships}

    person_tags = list(
        (
            await session.execute(
                select(PersonTag).order_by(
                    PersonTag.person_id, PersonTag.is_pinned.desc(), PersonTag.id
                )
            )
        )
        .scalars()
        .all()
    )
    pt_by_person: dict[int, list[dict[str, Any]]] = {}
    for pt in person_tags:
        pt_by_person.setdefault(pt.person_id, []).append(
            {
                "id": pt.id,
                "label": pt.label,
                "category": pt.category,
                "is_pinned": bool(pt.is_pinned),
            }
        )

    derived_tags = list(
        (await session.execute(select(Tag).order_by(Tag.person_id, Tag.key, Tag.value)))
        .scalars()
        .all()
    )
    dt_by_person: dict[int, list[dict[str, Any]]] = {}
    for t in derived_tags:
        dt_by_person.setdefault(t.person_id, []).append({"key": t.key, "value": t.value})

    facts = list(
        (
            await session.execute(
                select(Fact)
                .join(Person, Person.id == Fact.person_id)
                .where(
                    Fact.status.in_(("confirmed", "pending")),
                    Fact.deleted_at.is_(None),
                    Person.deleted_at.is_(None),
                )
                .order_by(Fact.person_id, Fact.weight.desc(), Fact.id)
            )
        )
        .scalars()
        .all()
    )
    ledgers = list(
        (
            await session.execute(
                select(Ledger)
                .join(Person, Person.id == Ledger.person_id)
                .where(
                    Ledger.status.in_(("confirmed", "pending")),
                    Ledger.deleted_at.is_(None),
                    Person.deleted_at.is_(None),
                )
                .order_by(Ledger.occurred_at.desc(), Ledger.id.desc())
            )
        )
        .scalars()
        .all()
    )
    events = list(
        (
            await session.execute(
                select(Event)
                .outerjoin(Person, Person.id == Event.person_id)
                .where(
                    Event.status.in_(("confirmed", "pending")),
                    Event.deleted_at.is_(None),
                    or_(Event.person_id.is_(None), Person.deleted_at.is_(None)),
                )
                .order_by(Event.occurs_on.desc(), Event.id.desc())
            )
        )
        .scalars()
        .all()
    )
    todos = list(
        (
            await session.execute(
                select(Todo)
                .outerjoin(Person, Person.id == Todo.person_id)
                .where(
                    Todo.deleted_at.is_(None),
                    or_(Todo.person_id.is_(None), Person.deleted_at.is_(None)),
                )
                .order_by(Todo.id)
            )
        )
        .scalars()
        .all()
    )
    todo_templates = list(
        (
            await session.execute(
                select(TodoTemplate).order_by(TodoTemplate.position, TodoTemplate.id)
            )
        )
        .scalars()
        .all()
    )
    products = list(
        (
            await session.execute(
                select(Product).where(Product.deleted_at.is_(None)).order_by(Product.id)
            )
        )
        .scalars()
        .all()
    )
    profile_fields = list(
        (await session.execute(select(ProfileField).order_by(ProfileField.id))).scalars().all()
    )
    inferred_prefs = list(
        (
            await session.execute(
                select(InferredPreference)
                .where(InferredPreference.status == "active")
                .order_by(InferredPreference.person_id, InferredPreference.confidence.desc())
            )
        )
        .scalars()
        .all()
    )
    raw_inputs = list(
        (
            await session.execute(
                select(RawInput)
                .where(RawInput.status != "ignored")
                .order_by(RawInput.created_at.desc(), RawInput.id.desc())
            )
        )
        .scalars()
        .all()
    )
    chat_segments = list(
        (
            await session.execute(
                select(ChatSegment).order_by(
                    ChatSegment.raw_input_id, ChatSegment.seq, ChatSegment.id
                )
            )
        )
        .scalars()
        .all()
    )

    person_rows = [
        {
            "id": p.id,
            "status": p.status,
            "nickname": p.nickname,
            "aliases": list(p.aliases or []),
            "subject_type": p.subject_type,
            "persona_tags": list(p.persona_tags or []),
            "platform_ids": dict(p.platform_ids or {}),
            "contact": dict(p.contact or {}),
            "profile": dict(p.profile or {}),
            "note": p.note,
            "summary": p.summary,
            "created_at": _iso(p.created_at),
            "updated_at": _iso(p.updated_at),
            "relationship": _serialize_relationship(rel_by_person.get(p.id or -1)),
            "person_tags": pt_by_person.get(p.id or -1, []),
            "derived_tags": dt_by_person.get(p.id or -1, []),
        }
        for p in persons
    ]

    backup: dict[str, Any] = {
        "schema_version": "keeper.user_backup.v1",
        "exported_at": now.isoformat(),
        "redacted": bool(redact),
        "counts": {
            "persons": len(person_rows),
            "facts": len(facts),
            "ledger": len(ledgers),
            "events": len(events),
            "todos": len(todos),
            "todo_templates": len(todo_templates),
            "products": len(products),
            "profile_fields": len(profile_fields),
            "inferred_preferences": len(inferred_prefs),
            "raw_inputs": len(raw_inputs),
            "chat_segments": len(chat_segments),
        },
        "persons": person_rows,
        "facts": [_serialize_fact(f) for f in facts],
        "ledger": [_serialize_ledger(item) for item in ledgers],
        "events": [_serialize_event(item) for item in events],
        "todos": [_serialize_todo(item) for item in todos],
        "todo_templates": [
            {
                "id": tpl.id,
                "title": tpl.title,
                "detail": tpl.detail,
                "position": tpl.position,
                "is_active": bool(tpl.is_active),
            }
            for tpl in todo_templates
        ],
        "products": [
            {
                "id": prod.id,
                "name": prod.name,
                "category": prod.category,
                "price_min": str(prod.price_min) if prod.price_min is not None else None,
                "price_max": str(prod.price_max) if prod.price_max is not None else None,
                "status": prod.status,
                "selling_points": prod.selling_points,
                "scene_tags": list(prod.scene_tags or []),
                "target_audience": prod.target_audience,
                "avoid_taboos": list(prod.avoid_taboos or []),
            }
            for prod in products
        ],
        "profile_fields": [
            {
                "key": pf.key,
                "label": pf.label,
                "type": pf.type,
                "layer": pf.layer,
                "subject_type": pf.subject_type,
                "options": list(pf.options or []),
                "required": bool(pf.required),
                "is_active": bool(pf.is_active),
            }
            for pf in profile_fields
        ],
        "inferred_preferences": [
            {
                "id": ip.id,
                "person_id": ip.person_id,
                "kind": ip.kind,
                "product_id": ip.product_id,
                "label": ip.label,
                "price_label": ip.price_label,
                "is_seasonal": bool(ip.is_seasonal),
                "reason": ip.reason,
                "cluster_summary": ip.cluster_summary,
                "confidence": ip.confidence,
            }
            for ip in inferred_prefs
        ],
        "raw_inputs": [
            {
                "id": raw.id,
                "person_id": raw.person_id,
                "kind": raw.kind,
                "source_channel": raw.source_channel,
                "original_filename": raw.original_filename,
                "raw_text": raw.raw_text,
                "ocr_text": raw.ocr_text,
                "status": raw.status,
                "denoise_status": raw.denoise_status,
                "created_at": _iso(raw.created_at),
            }
            for raw in raw_inputs
        ],
        "chat_segments": [
            {
                "id": seg.id,
                "raw_input_id": seg.raw_input_id,
                "person_id": seg.person_id,
                "speaker": seg.speaker,
                "content": seg.content,
                "said_at": _iso(seg.said_at),
                "seq": seg.seq,
            }
            for seg in chat_segments
        ],
    }

    if redact:
        backup = _apply_backup_redaction(backup)

    date_tag = now.strftime("%Y%m%d")
    suffix = "-redacted" if redact else ""
    if normalized_fmt == "json":
        content = json.dumps(backup, ensure_ascii=False, indent=2)
        media_type = "application/json; charset=utf-8"
        filename = f"keeper-backup-{date_tag}{suffix}.json"
    else:
        content = _render_backup_md(backup)
        media_type = "text/markdown; charset=utf-8"
        filename = f"keeper-backup-{date_tag}{suffix}.md"

    logger.info(
        "export_user_backup fmt=%s redact=%s persons=%d facts=%d",
        normalized_fmt,
        redact,
        len(person_rows),
        len(facts),
    )
    return ExportBundle(
        content=content,
        media_type=media_type,
        filename=filename,
        content_disposition=build_content_disposition(filename),
    )
