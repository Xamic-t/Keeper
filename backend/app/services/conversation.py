"""助理对话：一轮问答 + 动作执行。

对应文档：`docs/32-助理整合计划.md`、`ARCHITECTURE` 19.7.10

和 `services/chat.py`（投喂对话框）的分工：
  · `chat.py`    —— 规则路由，两个意图（投喂 / 查人），不调模型，快、稳、便宜
  · `conversation.py` —— 真模型对话，多轮、能执行动作，慢一点，是"助理"

四条设计约束：
  ① **模型不许直接改档案**：`add_fact` 只落 `pending`，用户在确认页点过才算数
  ② **动作走白名单**：只允许建待办 / 建事件 / 记事实 / 记往来，删改一律不做；
     一轮最多 3 个（`MAX_ACTIONS_PER_TURN`），防"一口气建 20 条"。
     Harness 路径每个写工具只送 1 条、切片恒为长度 1，改由
     `services/turn_budget.py` 按 `(user_id, run_id)` 活跃轮计数（docs/40 H2）
  ③ **上下文用快照 + 最近 N 轮**，不做全量历史：20 人规模够用，也不会把 token 烧光
  ④ **模型失败要可重试**：用户消息先落库再调模型，失败时那条消息还在，
     前端重发即可，不会丢用户刚打的字
"""

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import BUSINESS_TZ, local_today
from app.core.errors import AppError, ErrorCode
from app.db import scoped_session
from app.models.chat import ChatMessage
from app.models.event import Event
from app.models.fact import Fact, Tag
from app.models.input import RawInput
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.todo import Todo
from app.services import assistant as assistant_service
from app.services import chat_intent, idempotency
from app.services import event as event_service
from app.services import extract as extract_service
from app.services import general_knowledge as knowledge_service
from app.services import ingest as ingest_service
from app.services import ledger as ledger_service
from app.services import person as person_service
from app.services import product_import as product_import_service
from app.services import profile as profile_service
from app.services import quota as quota_service
from app.services import rag as rag_service
from app.services import temperature as temperature_service
from app.services import todo as todo_service
from app.services.ingest import UploadItem
from app.services.vision import vision

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"
PROMPT_VERSION = "v5"

# 一条消息最多多少字
MAX_MESSAGE_CHARS = 4000
# 带多少轮历史给模型（一轮 = 用户 + 助理各一条）
HISTORY_TURNS = 8
# 一轮最多执行几个动作
MAX_ACTIONS_PER_TURN = 3
# 快照里各列表的长度上限（人物 20 人规模，全给没关系）
SNAPSHOT_LIMIT = 20
# 每个人最多带几条已确认事实/标签进上下文。
# 给多了 prompt 会膨胀（20 人 × 10 条），给少了模型只会说"没记着"——3 条是甜点。
FACTS_PER_PERSON = 3
TAGS_PER_PERSON = 3
# 本轮点名的人多给这些（docs/37 F4）；没点名的人只留名字
FOCUS_FACTS_PER_PERSON = 5
FOCUS_TAGS_PER_PERSON = 5

ALLOWED_ACTIONS = {"create_todo", "create_event", "add_fact", "create_ledger"}

# 纯应答词。用户只回了这些，说明他在确认/让我们继续，**不是在提新要求**。
# 模型有时会顺着上一轮的历史再执行一遍动作（实测"嗯"会重复建待办），
# 机器侧兜一道：这种消息不执行任何动作，只回话。
_ACK_WORDS = {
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
ALLOWED_EVENT_TYPES = {"birthday", "payment_due", "festival", "custom"}
ALLOWED_CATEGORIES = {"permanent", "preference", "situation", "taboo", "mood", "structure"}


@dataclass(slots=True)
class SpreadsheetUpload:
    """对话内上传的产品表格（.xlsx / .csv），由路由层读字节后交给 service。"""

    filename: str | None
    content: bytes


@dataclass(slots=True)
class ActionResult:
    """一个动作的执行结果。前端拿它渲染"✅ 已创建待办 · 查看"。"""

    type: str
    ok: bool
    summary: str
    ref_id: int | None = None
    reason: str | None = None
    meta: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": self.type,
            "ok": self.ok,
            "summary": self.summary,
            "ref_id": self.ref_id,
            "reason": self.reason,
        }
        if self.meta is not None:
            payload["meta"] = self.meta
        return payload


@dataclass(slots=True)
class TurnResult:
    """一轮对话的结果。"""

    reply: str
    actions: list[dict[str, Any]] = field(default_factory=list)
    user_message_id: int | None = None
    assistant_message_id: int | None = None
    raw_input_id: int | None = None
    # 模型撞到本轮 max_tokens（finish_reason=length），回答可能没说完（docs/50 A3）
    truncated: bool = False
    intent: str | None = None
    extraction_log_id: int | None = None
    written_items: list[dict[str, Any]] = field(default_factory=list)


# ── 上下文快照 ────────────────────────────────────────────


async def _facts_by_person(
    session: AsyncSession,
    focused_ids: set[int] | None = None,
    limit: int = FACTS_PER_PERSON,
) -> dict[int, list[str]]:
    """每个已确认事实的短句，按人分组，每人最多 `limit` 条。

    `focused_ids` 不为 None 时只查这些人（本轮点名的）；空集合直接返回空，
    谁都不点名就由调用方决定要不要退回全量。
    为什么不带 evidence：模型的回答里引用出处靠不住（容易编），
    而事实本身是用户点过确认的。要看出处回档案页看。
    """
    if focused_ids is not None and not focused_ids:
        return {}
    stmt = (
        select(Fact.person_id, Fact.content)
        .where(Fact.status == "confirmed")
        .order_by(Fact.person_id, Fact.weight.desc(), Fact.created_at.desc())
    )
    if focused_ids is not None:
        stmt = stmt.where(Fact.person_id.in_(focused_ids))
    rows = (await session.execute(stmt)).all()

    grouped: dict[int, list[str]] = {}
    for person_id, content in rows:
        bucket = grouped.setdefault(person_id, [])
        if len(bucket) < limit:
            bucket.append(str(content)[:60])
    return grouped


async def _tags_by_person(
    session: AsyncSession,
    focused_ids: set[int] | None = None,
    limit: int = TAGS_PER_PERSON,
) -> dict[int, list[str]]:
    """标签按 "key:value" 给人看，每人最多 `limit` 个。"""
    if focused_ids is not None and not focused_ids:
        return {}
    stmt = select(Tag.person_id, Tag.key, Tag.value).order_by(Tag.person_id)
    if focused_ids is not None:
        stmt = stmt.where(Tag.person_id.in_(focused_ids))
    rows = (await session.execute(stmt)).all()

    grouped: dict[int, list[str]] = {}
    for person_id, key, value in rows:
        bucket = grouped.setdefault(person_id, [])
        if len(bucket) < limit:
            bucket.append(f"{key}:{value}")
    return grouped


def _focused_person_ids(persons: list[Person], text: str) -> set[int]:
    """本轮原话里点名了谁：昵称或任一别名出现在文本里就算（docs/37 F4）。"""
    cleaned = text or ""
    if not cleaned:
        return set()
    focused: set[int] = set()
    for person in persons:
        names = [person.nickname, *(str(item) for item in (person.aliases or []))]
        if any(name and name in cleaned for name in names) and person.id is not None:
            focused.add(person.id)
    return focused


async def build_snapshot(session: AsyncSession, *, focus_text: str = "") -> dict[str, Any]:
    """给模型看的最小上下文：人名 + 别名 + 未来 7 天的日子 + 今天该做的待办。

    **动态上下文（docs/37 F4）**：本轮原话点名了谁，就只给谁多加载事实/标签
    （上限 FOCUS_*），没点名的人只留名字 —— 更准，也更省 token。
    一个都没点名（泛问"大家最近怎么样"）时退回全量：那种问题不该被掏空上下文。
    """
    today = local_today()

    persons = list(
        (
            await session.execute(
                select(Person).order_by(Person.updated_at.desc()).limit(SNAPSHOT_LIMIT)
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
                    Event.occurs_on.between(today, today + timedelta(days=7)),
                    Event.status == "confirmed",
                )
                .order_by(Event.occurs_on)
                .limit(SNAPSHOT_LIMIT)
            )
        )
        .scalars()
        .all()
    )
    todos = list(
        (
            await session.execute(
                select(Todo)
                .where(Todo.due_date.is_not(None), Todo.due_date <= today, Todo.status == "open")
                .order_by(Todo.due_date)
                .limit(SNAPSHOT_LIMIT)
            )
        )
        .scalars()
        .all()
    )

    person_names = {person.id: person.nickname for person in persons}
    focused_ids = _focused_person_ids(persons, focus_text)
    focused = focused_ids or None  # 没点名 → 保持全量，不裁剪
    facts_by_person = await _facts_by_person(
        session, focused, limit=FOCUS_FACTS_PER_PERSON if focused else FACTS_PER_PERSON
    )
    tags_by_person = await _tags_by_person(
        session, focused, limit=FOCUS_TAGS_PER_PERSON if focused else TAGS_PER_PERSON
    )

    snapshot: dict[str, Any] = {
        "今天": today.isoformat(),
        "人物": [
            {
                "昵称": person.nickname,
                "别名": list(person.aliases or []),
                "标签": tags_by_person.get(person.id or 0, []),
                "事实": facts_by_person.get(person.id or 0, []),
            }
            for person in persons
        ],
        "未来7天事件": [
            {
                "标题": event.title,
                "类型": event.type,
                "日期": event.occurs_on.isoformat(),
                "人": person_names.get(event.person_id or 0, ""),
            }
            for event in events
        ],
        "今天该做的待办": [
            {"标题": todo.title, "截止": todo.due_date.isoformat() if todo.due_date else ""}
            for todo in todos
        ],
    }

    # 统一 RAG 实时推品接入原生/降级对话：当点名某位联系人且有推品意图时，注入过四道硬闸门的安全候选
    if (
        len(focused_ids) == 1
        and chat_intent.classify_chat_intent(focus_text).intent == "recommend_product"
    ):
        target_pid = next(iter(focused_ids))
        rec = await rag_service.recommend_products_for_person(
            session, target_pid, query=focus_text, limit=3
        )
        if rec["active_product_count"] > 0:
            snapshot["安全可推自有产品"] = [
                {
                    "商品名": item["label"],
                    "分类": item.get("category") or "",
                    "价位": item.get("price_label") or "",
                    "季节限定": bool(item.get("is_seasonal")),
                    "理由": item["reason"],
                    "依据": item.get("evidence_snippets") or [],
                }
                for item in rec["items"]
            ]

    return snapshot


def render_prompt(snapshot: dict[str, Any]) -> str:
    """把模板里的 {snapshot} 换成真数据。模板缺了就直接报错，不静默降级。"""
    template_path = PROMPTS_DIR / f"{PROMPT_VERSION}_assistant.md"
    try:
        template = template_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise AppError(ErrorCode.INTERNAL_ERROR, "助理提示词缺失", status_code=500) from exc

    return template.replace("{snapshot}", json.dumps(snapshot, ensure_ascii=False, indent=2))


async def _history(session: AsyncSession, turns: int = HISTORY_TURNS) -> list[ChatMessage]:
    """最近 N 轮消息，按时间正序（模型要正序）。"""
    rows = list(
        (
            await session.execute(
                select(ChatMessage).order_by(ChatMessage.id.desc()).limit(turns * 2)
            )
        )
        .scalars()
        .all()
    )
    return list(reversed(rows))


def build_messages(
    system_prompt: str, history: list[ChatMessage], user_text: str
) -> list[dict[str, Any]]:
    """拼成 OpenAI 兼容的 messages 数组。"""
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for item in history:
        # 动作结果不塞回模型：它已经知道结果在 reply 里，重复喂只会让它复读
        messages.append({"role": item.role, "content": item.content or ""})
    messages.append({"role": "user", "content": user_text})
    return messages


# ── 动作执行 ──────────────────────────────────────────────


async def _resolve_person(session: AsyncSession, name: str | None) -> Person | None:
    """按昵称/别名找一个人：精确 → 别名包含 → LIKE 模糊（**唯一命中**才算）。

    docs/37 T2：用户常写简称（"王姐"），库里可能是"王姐（抖音）"。
    模糊命中多个时不替用户猜，返回 None，由 `_unknown_person_reason` 把候选摆出来。
    """
    if not name:
        return None
    cleaned = name.strip()
    if not cleaned:
        return None
    person = (
        await session.execute(select(Person).where(Person.nickname == cleaned))
    ).scalar_one_or_none()
    if person is not None:
        return person
    # 别名是 JSONB 数组，用 containment 查，避免全表拉到内存
    person = (
        await session.execute(select(Person).where(Person.aliases.contains([cleaned])))
    ).scalar_one_or_none()
    if person is not None:
        return person
    # contains(autoescape=True) 自己转义 % / _，模型给的名字带通配符也安全。
    # 只取 2 条：够判断"是不是唯一"，不用把全表拉回来。
    matches = list(
        (
            await session.execute(
                select(Person).where(Person.nickname.contains(cleaned, autoescape=True)).limit(2)
            )
        )
        .scalars()
        .all()
    )
    return matches[0] if len(matches) == 1 else None


async def _person_candidates(
    session: AsyncSession, name: str | None, limit: int = 3
) -> list[str]:
    """和输入沾边的人名，给失败 reason 用（docs/37 T5）。"""
    if not name:
        return []
    cleaned = name.strip()
    if not cleaned:
        return []
    rows = list(
        (
            await session.execute(
                select(Person.nickname)
                .where(Person.nickname.contains(cleaned, autoescape=True))
                .order_by(Person.nickname)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [str(row) for row in rows]


async def _unknown_person_reason(session: AsyncSession, name: str | None) -> str:
    """把"没认出人"写成一句能行动的话：带上候选，用户改一句就能重试。"""
    wanted = (name or "").strip()
    candidates = await _person_candidates(session, wanted)
    if candidates:
        return f"没认出「{wanted}」，是不是：{'、'.join(candidates)}？确认一下再记"
    if not wanted:
        return "没说是谁，先确认是哪个人"
    return f"没认出「{wanted}」，先确认是哪个人"


def _parse_date(value: Any) -> date | None:
    """模型给的日期字符串。解析不出就返回 None，绝不猜。"""
    if not value:
        return None
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        return None


async def _create_todo(
    session: AsyncSession, user_id: int, payload: dict[str, Any]
) -> ActionResult:
    title = str(payload.get("title") or "").strip()
    if not title:
        return ActionResult("create_todo", False, "建待办失败", reason="没给标题")

    person = await _resolve_person(session, payload.get("person"))
    wanted = str(payload.get("person") or "").strip()
    if wanted and person is None:
        # 说了是谁但认不出来：**不要静默建一条不带人的待办**。
        # 那样用户会以为"记到王姐头上了"，实际是一条孤儿待办——比失败更糟。
        return ActionResult(
            "create_todo",
            False,
            "建待办失败",
            reason=await _unknown_person_reason(session, wanted),
        )
    due_on = _parse_date(payload.get("due_on"))
    todo = await todo_service.create_todo(
        session,
        user_id,
        title=title[:100],
        due_date=due_on,
        person_id=person.id if person else None,
        # source 白名单是 template/ai/reminder/manual（todos 表的 ck_todo_source），
        # 助理建的就是"AI 生成的"，用已有的 ai，不为了这一处改表约束
        source="ai",
        ai_reason="助理对话中创建",
    )
    who = f"（{person.nickname}）" if person else ""
    when = f"，{due_on.isoformat()}" if due_on else ""
    return ActionResult(
        "create_todo",
        True,
        f"已创建待办：{title}{who}{when}",
        ref_id=todo.id,
    )


async def _create_event(
    session: AsyncSession, user_id: int, payload: dict[str, Any]
) -> ActionResult:
    title = str(payload.get("title") or "").strip()
    event_type = str(payload.get("event_type") or "").strip()
    occurs_on = _parse_date(payload.get("occurs_on"))

    if not title:
        return ActionResult("create_event", False, "建事件失败", reason="没给标题")
    if event_type not in ALLOWED_EVENT_TYPES:
        return ActionResult(
            "create_event", False, "建事件失败", reason=f"不支持的类型 {event_type}"
        )
    if occurs_on is None:
        return ActionResult("create_event", False, "建事件失败", reason="日期看不懂")

    person = await _resolve_person(session, payload.get("person"))
    if person is None and event_type in {"birthday", "payment_due"}:
        # 生日/结款必须挂在人身上，否则日历上就是一条"某人的生日"但不知道是谁
        return ActionResult(
            "create_event",
            False,
            "建事件失败",
            reason=await _unknown_person_reason(session, payload.get("person")),
        )

    event = await event_service.create_event(
        session,
        user_id,
        type=event_type,
        title=title[:100],
        occurs_on=occurs_on,
        person_id=person.id if person else None,
    )
    who = f"（{person.nickname}）" if person else ""
    written = extract_service.build_event_written_item(event, person.nickname if person else None)
    return ActionResult(
        "create_event",
        True,
        f"已建事件：{title}{who} · {occurs_on.isoformat()}",
        ref_id=event.id,
        meta={
            "entity_type": "event",
            "person_id": person.id if person else None,
            "is_high_risk": written["is_high_risk"],
            "written_items": [written],
        },
    )


async def _add_fact(session: AsyncSession, user_id: int, payload: dict[str, Any]) -> ActionResult:
    """记一条事实——经归属与分类校验、记忆 2.0 冲突消解后直写 confirmed，支持 1 秒撤销。"""
    content = str(payload.get("content") or "").strip()
    category = str(payload.get("category") or "").strip()
    if not content:
        return ActionResult("add_fact", False, "记事实失败", reason="没给内容")
    if category not in ALLOWED_CATEGORIES:
        # 不再静默改写成 situation（docs/40 M4）：prompt 明说「只能是这 6 类、
        # 不确定就不要建」，悄悄换个类别会让用户看到一条自己没说过的分类。
        # 返回 ok=false + 人话原因，模型据此反问，和另外三个写工具的口径一致。
        return ActionResult(
            "add_fact",
            False,
            "记事实失败",
            reason=f"类别 {category or '（没填）'} 不支持，只能是 "
            + " / ".join(sorted(ALLOWED_CATEGORIES)),
        )

    person = await _resolve_person(session, payload.get("person"))
    if person is None:
        return ActionResult(
            "add_fact",
            False,
            "记事实失败",
            reason=await _unknown_person_reason(session, payload.get("person")),
        )

    # D-30：对话里补的事实也可以标三层；态度数据必须留采集方式与时间
    layer = str(payload.get("layer") or "").strip() or None
    if layer not in {"meta", "behavior", "attitude"}:
        layer = None
    fact = Fact(
        user_id=user_id,
        person_id=person.id,
        content=content[:500],
        category=category,
        confidence=0.8,
        source_type="manual",
        status="confirmed",
        layer=layer,
        captured_by="chat",
        captured_at=datetime.now(UTC) if layer == "attitude" else None,
        last_confirmed_at=datetime.now(UTC),
    )
    session.add(fact)
    await session.flush()
    from app.models.vector import VectorChunk
    from app.services import confirm as confirm_service
    from app.services import memory_v2

    conflict_res = await memory_v2.resolve_fact_conflict(
        session, new_fact=fact, auto_commit=False
    )
    if conflict_res.superseded_fact_ids:
        await session.execute(
            delete(VectorChunk).where(
                VectorChunk.source_type == "fact",
                VectorChunk.source_id.in_(conflict_res.superseded_fact_ids),
            )
        )
    await confirm_service.derive_tags(session, fact, user_id)
    person.summary_stale = True
    session.add(person)
    written = extract_service.build_fact_written_item(fact, person.nickname)
    return ActionResult(
        "add_fact",
        True,
        f"已记下：{person.nickname} · {content[:40]}",
        ref_id=fact.id,
        meta={
            "entity_type": "fact",
            "person_id": person.id,
            "is_high_risk": written["is_high_risk"],
            "written_items": [written],
        },
    )


async def _create_ledger(
    session: AsyncSession, user_id: int, payload: dict[str, Any]
) -> ActionResult:
    """记一笔往来（V2 清单 A3 的第 4 个写工具，2026-11-05 补齐）。

    和 `_create_todo` 同一条纪律：**认不出人、金额/方向/类型不对，一律不建**，
    返回 ok=false + 人话原因，让模型反问用户。
    校验自己做完后才调 `ledger_service.create_ledger`——它内部会抛 AppError，
    那样会被侧车当成"工具调用失败"，用户就看不到"金额不对"这种能改的提示了。
    """
    person = await _resolve_person(session, payload.get("person"))
    wanted = str(payload.get("person") or "").strip()
    if person is None:
        return ActionResult(
            "create_ledger",
            False,
            "记往来失败",
            reason=await _unknown_person_reason(session, wanted),
        )

    direction = str(payload.get("direction") or "").strip()
    if direction not in {"in", "out"}:
        return ActionResult(
            "create_ledger",
            False,
            "记往来失败",
            reason="方向只能是 in（对方给我）/ out（我给对方）",
        )

    kind = str(payload.get("kind") or "").strip()
    if kind not in ledger_service.LEDGER_KINDS:
        return ActionResult(
            "create_ledger",
            False,
            "记往来失败",
            reason=f"不支持的往来类型 {kind or '（没填）'}",
        )

    try:
        amount = Decimal(str(payload.get("amount") or "").strip())
    except (InvalidOperation, ValueError):
        return ActionResult("create_ledger", False, "记往来失败", reason="金额看不懂")
    if amount <= 0:
        return ActionResult("create_ledger", False, "记往来失败", reason="金额必须大于 0")

    occurred_on = _parse_date(payload.get("occurred_on")) or local_today()
    note = str(payload.get("note") or "").strip()[:200] or None

    # 结款日不开放给模型：那是要在往来页确认的事，让它猜只会写出错的日历事件
    ledger = await ledger_service.create_ledger(
        session,
        user_id,
        person_id=int(person.id),
        direction=direction,
        kind=kind,
        amount=amount,
        occurred_at=occurred_on,
        note=note,
    )
    arrow = "收" if direction == "in" else "给"
    written = extract_service.build_ledger_written_item(ledger, person.nickname)
    return ActionResult(
        "create_ledger",
        True,
        f"记下了：{arrow}{person.nickname} {amount} 元 · {kind} · {occurred_on.isoformat()}",
        ref_id=ledger.id,
        meta={
            "entity_type": "ledger",
            "person_id": person.id,
            "is_high_risk": True,
            "written_items": [written],
        },
    )


async def execute_actions(
    session: AsyncSession,
    user_id: int,
    actions: list[Any],
    *,
    idempotency_text: str = "",
    pending_cache: list[tuple[str, dict[str, Any]]] | None = None,
) -> tuple[list[ActionResult], list[dict[str, Any]]]:
    """执行模型给的动作。返回 (结果, 被拒绝的动作原文)。

    单个动作失败不影响其它动作：模型可能一口气给 3 个，其中一个认不出人，
    另外两个该成还得成。

    `idempotency_text` 是这一轮的用户原话（docs/37 T4）。原生对话有，
    Harness 工具路径没有（走 `run_single_action`，留空），键退化为
    「用户 + 动作 + 参数」。只缓存成功的动作：失败要留给用户改一句话重试。

    **幂等缓存必须晚于 commit 落盘（D-17）**：原来 `put` 发生在 handler 之后、
    事务提交之前——提交失败时缓存里还留着「已创建」，用户重试会拿到
    「10 分钟内已记过」，而库里其实没有。现在调用方传 `pending_cache` 收集
    (key, result)，**commit 成功之后**再统一 `idempotency.put`。
    """
    results: list[ActionResult] = []
    rejected: list[dict[str, Any]] = []

    for raw in actions[:MAX_ACTIONS_PER_TURN]:
        if not isinstance(raw, dict):
            continue
        action_type = str(raw.get("type") or "")
        if action_type not in ALLOWED_ACTIONS:
            rejected.append(raw)
            logger.warning("assistant rejected action type=%s", action_type)
            continue

        key = idempotency.make_key(user_id, idempotency_text, action_type, raw)
        # 整段串行化（docs/40 H3）：get 与 put 之间夹着 `await handler`，
        # 不加锁时单进程 asyncio 并发会两个请求都 miss、各写一次库。
        # 第二个请求等到第一个 put 完再 get，就命中缓存了。
        async with idempotency.lock_for(key):
            cached = idempotency.get(key)
            if cached is not None:
                # 命中：把第一次的结果原样还回去，但点明"没重复建"，
                # 否则用户会以为这句话没被听见、又发一遍。
                cached["summary"] = f"{cached['summary']}（10 分钟内已记过，未重复创建）"
                results.append(ActionResult(**cached))
                logger.info("assistant idempotent hit user_id=%s type=%s", user_id, action_type)
                continue

            handler = {
                "create_todo": _create_todo,
                "create_event": _create_event,
                "add_fact": _add_fact,
                "create_ledger": _create_ledger,
            }[action_type]
            result = await handler(session, user_id, raw)
            results.append(result)
            if result.ok:
                if pending_cache is not None:
                    # D-17：先收集，等调用方 commit 成功后再落缓存
                    pending_cache.append((key, result.as_dict()))
                else:
                    # 没传收集器的调用方（老代码 / 单测）保持原行为
                    idempotency.put(key, result.as_dict())
            else:
                rejected.append(raw)

    return results, rejected


async def run_single_action(
    session: AsyncSession, user_id: int, payload: dict[str, Any]
) -> ActionResult:
    """执行**一条**动作并提交。给 Harness 的写工具用。

    为什么不直接让 API 调 `execute_actions`：架构规定 api 层不许碰事务
    （`tests/test_architecture.py::test_api_does_not_access_database`）。
    这里既执行又提交，API 只负责把结果转成响应。

    侧车只有工具参数、没有用户原话，所以 `idempotency_text` 留空：
    幂等键退化成「用户 + 动作 + 参数」，见 `services/idempotency.py`。
    """
    pending_cache: list[tuple[str, dict[str, Any]]] = []
    results, _rejected = await execute_actions(
        session, user_id, [payload], idempotency_text="", pending_cache=pending_cache
    )
    if not results:
        raise AppError(
            ErrorCode.INVALID_STATE,
            "这个动作不在允许范围内",
            status_code=400,
        )
    await session.commit()
    # D-17：提交成功之后才落幂等缓存
    for key, payload_dict in pending_cache:
        idempotency.put(key, payload_dict)
    return results[0]


# ── 一轮对话 ──────────────────────────────────────────────


def is_acknowledgement(text: str) -> bool:
    """这句话是不是纯应答（"嗯""好的""收到"）。是的话不执行任何动作。"""
    return chat_intent.is_acknowledgement(text)


def _validate(text: str, has_attachment: bool) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) > MAX_MESSAGE_CHARS:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"一次最多 {MAX_MESSAGE_CHARS} 字",
            status_code=400,
        )
    if not cleaned and not has_attachment:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "说点什么，或者发一张截图 / 产品表格",
            status_code=400,
        )
    return cleaned


def _build_product_import_action(
    staged: product_import_service.ImportStageResult,
    *,
    filename: str | None = None,
) -> ActionResult:
    staged_count = len(staged.items)
    conflict_count = sum(1 for item in staged.items if item.conflict_product_id is not None)
    taboo_count = sum(1 for item in staged.items if item.avoid_taboos)
    preview_items = [
        {
            "name": item.name,
            "category": item.category,
            "price_label": (
                f"¥{item.price_min}"
                if item.price_min is not None and item.price_min == item.price_max
                else (
                    f"¥{item.price_min}–{item.price_max}"
                    if item.price_min is not None and item.price_max is not None
                    else None
                )
            ),
            "avoid_taboos": item.avoid_taboos[:4],
            "conflict": item.conflict_product_id is not None,
        }
        for item in staged.items[:5]
    ]
    parts = [f"已暂存 {staged_count} 件待审核产品"]
    if conflict_count:
        parts.append(f"{conflict_count} 件重名")
    if taboo_count:
        parts.append(f"{taboo_count} 件含成分/禁忌标签")
    return ActionResult(
        type="product_import",
        ok=True,
        summary=" · ".join(parts),
        ref_id=None,
        meta={
            "batch_id": staged.batch_id,
            "staged_count": staged_count,
            "conflict_count": conflict_count,
            "taboo_count": taboo_count,
            "ai_degraded": staged.ai_degraded,
            "filename": filename,
            "preview_items": preview_items,
        },
    )


def _format_product_import_reply(
    staged: product_import_service.ImportStageResult,
    *,
    source_desc: str,
) -> str:
    staged_count = len(staged.items)
    conflict_count = sum(1 for item in staged.items if item.conflict_product_id is not None)
    taboo_count = sum(1 for item in staged.items if item.avoid_taboos)
    lines = [
        f"已识别{source_desc}中的 **{staged_count} 件商品**，全部暂存为**待审核**（未直接上架）：",
    ]
    for item in staged.items[:5]:
        extras: list[str] = []
        if item.category and item.category != "未分类":
            extras.append(item.category)
        if item.price_min is not None:
            price_txt = (
                f"¥{item.price_min}"
                if item.price_max is None or item.price_min == item.price_max
                else f"¥{item.price_min}–{item.price_max}"
            )
            extras.append(price_txt)
        if item.avoid_taboos:
            extras.append(f"忌/成分：{'、'.join(item.avoid_taboos[:3])}")
        if item.conflict_product_id is not None:
            extras.append("重名待选覆盖/跳过")
        suffix = f"（{' · '.join(extras)}）" if extras else ""
        lines.append(f"1. **{item.name}**{suffix}")
    if staged_count > 5:
        lines.append(f"- 其余 {staged_count - 5} 件请在审核页查看")
    notes: list[str] = []
    if conflict_count:
        notes.append(f"发现 {conflict_count} 件与现有产品重名")
    if taboo_count:
        notes.append(f"{taboo_count} 件已标出成分/禁忌标签，请重点核对")
    if staged.ai_degraded:
        notes.append("AI 自动补全暂不可用，已完整保留原始字段")
    if notes:
        lines.append("")
        lines.append("提示：" + "；".join(notes) + "。")
    lines.append("点击下方「去产品页审核」核对成分禁忌后确认上架。")
    return "\n".join(lines)


async def run_product_file_turn(
    session: AsyncSession,
    user_id: int,
    *,
    text: str,
    attachment: SpreadsheetUpload,
) -> TurnResult:
    """对话上传 `.xlsx` / `.csv`：自动映射并暂存为 pending，严守人工审核闸门。"""
    _preview, staged = await product_import_service.auto_stage_spreadsheet(
        session,
        user_id,
        filename=attachment.filename,
        content=attachment.content,
        ai_enrich=True,
    )
    fname = (attachment.filename or "产品表.xlsx").strip()
    user_content = f"（上传产品表：{fname}）"
    if text:
        user_content = f"{text}\n{user_content}"

    action = _build_product_import_action(staged, filename=fname)
    reply_text = _format_product_import_reply(staged, source_desc=f"表格「{fname}」")

    user_message = ChatMessage(user_id=user_id, role="user", content=user_content)
    assistant_message = ChatMessage(
        user_id=user_id,
        role="assistant",
        content=reply_text,
        actions=[action.as_dict()],
    )
    session.add(user_message)
    session.add(assistant_message)
    await session.commit()
    await session.refresh(user_message)
    await session.refresh(assistant_message)
    logger.info(
        "chat product file staged user_id=%s batch_id=%s count=%s",
        user_id,
        staged.batch_id,
        len(staged.items),
    )
    return TurnResult(
        reply=reply_text,
        actions=[action.as_dict()],
        user_message_id=user_message.id,
        assistant_message_id=assistant_message.id,
        intent="ingest_product_file",
    )


async def run_product_text_turn(
    session: AsyncSession,
    user_id: int,
    *,
    text: str,
) -> TurnResult | None:
    """对话发送商品清单文本：解析并暂存 pending；无有效条目时返回 None 交回常规对话。"""
    try:
        staged = await product_import_service.stage_products_from_text(
            session, user_id, text, ai_enrich=True
        )
    except AppError as exc:
        if exc.code == ErrorCode.VALIDATION_ERROR:
            return None
        raise

    action = _build_product_import_action(staged)
    reply_text = _format_product_import_reply(staged, source_desc="商品清单文本")

    user_message = ChatMessage(user_id=user_id, role="user", content=text)
    assistant_message = ChatMessage(
        user_id=user_id,
        role="assistant",
        content=reply_text,
        actions=[action.as_dict()],
    )
    session.add(user_message)
    session.add(assistant_message)
    await session.commit()
    await session.refresh(user_message)
    await session.refresh(assistant_message)
    logger.info(
        "chat product text staged user_id=%s batch_id=%s count=%s",
        user_id,
        staged.batch_id,
        len(staged.items),
    )
    return TurnResult(
        reply=reply_text,
        actions=[action.as_dict()],
        user_message_id=user_message.id,
        assistant_message_id=assistant_message.id,
        intent="ingest_product_text",
    )


async def _load_written_items_for_raw_input(
    session: AsyncSession, raw_input_id: int
) -> list[dict[str, Any]]:
    """按 raw_input_id 回查本批已直写入档的 facts / events / ledgers 并组装 written_items。"""
    source_types = ("screenshot", "text")
    facts = list(
        (
            await session.execute(
                select(Fact)
                .where(
                    Fact.source_id == raw_input_id,
                    Fact.source_type.in_(source_types),
                    Fact.status == "confirmed",
                )
                .order_by(Fact.id)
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
                    Event.source_id == raw_input_id,
                    Event.source_type.in_(source_types),
                    Event.status == "confirmed",
                )
                .order_by(Event.id)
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
                    Ledger.source_id == raw_input_id,
                    Ledger.source_type.in_(source_types),
                    Ledger.status == "confirmed",
                )
                .order_by(Ledger.id)
            )
        )
        .scalars()
        .all()
    )
    pids = {
        pid
        for pid in (
            *(f.person_id for f in facts),
            *(e.person_id for e in events),
            *(item.person_id for item in ledgers),
        )
        if pid is not None
    }
    person_names: dict[int, str] = {}
    if pids:
        rows = (
            await session.execute(select(Person.id, Person.nickname).where(Person.id.in_(pids)))
        ).all()
        person_names = {int(row[0]): str(row[1]) for row in rows if row[0] is not None}
    return extract_service.build_written_items(facts, events, ledgers, person_names=person_names)


def _collect_action_written_items(results: list[ActionResult]) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    for item in results:
        if not item.ok or not isinstance(item.meta, dict):
            continue
        written = item.meta.get("written_items")
        if isinstance(written, list):
            collected.extend(written)
    return collected


async def run_chat_ingest_turn(
    session: AsyncSession,
    user_id: int,
    *,
    text: str,
) -> TurnResult:
    """对话内显式投喂聊天记录文本：清洗去重后全量直写 confirmed 并支持 1 秒撤销。"""
    raw_input = await ingest_service.ingest_text(session, user_id, text=text)
    raw_input_id = int(raw_input.id or 0)
    extract_res = await extract_service.extract_from_raw_input(raw_input_id, user_id)
    session.expire_all()

    refreshed = await session.get(RawInput, raw_input_id)
    extraction_log_id = (
        extract_res.extraction_log_id
        if isinstance(extract_res, extract_service.ExtractionResult)
        else None
    )
    written_items = (
        list(extract_res.written_items)
        if isinstance(extract_res, extract_service.ExtractionResult) and extract_res.written_items
        else await _load_written_items_for_raw_input(session, raw_input_id)
    )
    denoised = refreshed is not None and refreshed.denoise_status == "skipped_noise"
    if denoised:
        reply_text = (
            "这段记录已留档进资料检索库，系统判定多为日常水话，暂未写入新档案条目。"
            "如果需要强制抽取，可以在投喂记录里点强制重抽。"
        )
        action = ActionResult(
            type="chat_ingest",
            ok=True,
            summary="已留档（过滤日常水话，0 条入档）",
            ref_id=raw_input_id,
            meta={
                "raw_input_id": raw_input_id,
                "extraction_log_id": extraction_log_id,
                "written_items": [],
                "auto_applied_count": 0,
                "pending_count": 0,
                "denoised": True,
            },
        )
    elif written_items:
        preview = "\n".join(f"1. {item['summary']}" for item in written_items[:5])
        reply_text = (
            f"已自动整理并入档 **{len(written_items)} 条记录**（可随时点击单条或整批 1 秒撤销）：\n"
            f"{preview}"
        )
        action = ActionResult(
            type="chat_ingest",
            ok=True,
            summary=f"已自动入档 {len(written_items)} 条记录",
            ref_id=extraction_log_id or raw_input_id,
            meta={
                "raw_input_id": raw_input_id,
                "extraction_log_id": extraction_log_id,
                "written_items": written_items,
                "auto_applied_count": len(written_items),
                "pending_count": 0,
            },
        )
    else:
        reply_text = "这段聊天记录已归档，暂时没有抽到需要写入档案的新信息。"
        action = ActionResult(
            type="chat_ingest",
            ok=True,
            summary="已归档聊天记录（0 条新入档）",
            ref_id=raw_input_id,
            meta={
                "raw_input_id": raw_input_id,
                "extraction_log_id": extraction_log_id,
                "written_items": [],
                "auto_applied_count": 0,
                "pending_count": 0,
                "denoised": False,
            },
        )

    user_message = ChatMessage(user_id=user_id, role="user", content=text)
    assistant_message = ChatMessage(
        user_id=user_id,
        role="assistant",
        content=reply_text,
        actions=[action.as_dict()],
    )
    session.add(user_message)
    session.add(assistant_message)
    await session.commit()
    await session.refresh(user_message)
    await session.refresh(assistant_message)
    return TurnResult(
        reply=reply_text,
        actions=[action.as_dict()],
        user_message_id=user_message.id,
        assistant_message_id=assistant_message.id,
        raw_input_id=raw_input_id,
        intent="ingest_chat_material",
        extraction_log_id=extraction_log_id,
        written_items=written_items,
    )


async def _feed_image(
    session: AsyncSession, user_id: int, image: UploadItem
) -> tuple[int | None, str, int | None, list[dict[str, Any]]]:
    """图片走投喂流水线，返回 (raw_input_id, 模型描述, extraction_log_id, written_items)。"""
    results = await ingest_service.ingest_images(session, user_id, [image])
    item = results[0]
    if item.error is not None:
        return None, f"（用户发了一张图，但没存下：{item.error}）", None, []
    if item.duplicate:
        return (
            item.raw_input_id,
            "（用户发了一张之前投过的图，系统识别为重复，未重复抽取）",
            None,
            [],
        )

    raw_input_id = item.raw_input_id
    if raw_input_id is None:
        return None, "（用户发了一张图，但没存下）", None, []

    # 抽取自己开 session，跑完再回查
    extract_res = await extract_service.extract_from_raw_input(raw_input_id, user_id)
    await session.commit()
    session.expire_all()

    raw_input = await session.get(RawInput, raw_input_id)
    if raw_input is None:
        return raw_input_id, "（用户发了一张图）", None, []

    extraction_log_id = (
        extract_res.extraction_log_id
        if isinstance(extract_res, extract_service.ExtractionResult)
        else None
    )
    written_items = (
        list(extract_res.written_items)
        if isinstance(extract_res, extract_service.ExtractionResult) and extract_res.written_items
        else await _load_written_items_for_raw_input(session, raw_input_id)
    )
    if not written_items:
        return (
            raw_input_id,
            "（用户发了一张截图，但里面没抽出能记的事）",
            extraction_log_id,
            [],
        )

    lines = [f"· {entry['summary']}" for entry in written_items]
    return (
        raw_input_id,
        "（用户发了一张截图，系统已自动整理并直写入档，支持随时撤销）\n" + "\n".join(lines),
        extraction_log_id,
        written_items,
    )


async def _retry_turn(session: AsyncSession, user_id: int, message_id: int) -> TurnResult:
    """重试上一轮：复用已落库的用户消息，只重跑"拼上下文 → 调模型 → 执行动作"。"""
    user_message = await session.get(ChatMessage, message_id)
    if user_message is None or user_message.role != "user":
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条消息，重新发一条吧", status_code=404)

    snapshot = await build_snapshot(session, focus_text=user_message.content or "")
    history = [item for item in await _history(session) if item.id != user_message.id]
    messages = build_messages(render_prompt(snapshot), history, user_message.content or "")

    try:
        reply = await vision.converse(messages)
    except AppError as exc:
        raise AppError(
            exc.code,
            exc.message,
            status_code=exc.status_code,
            detail={**exc.detail, "user_message_id": user_message.id},
        ) from exc

    data = reply.parsed
    reply_text = str(data.get("reply") or "").strip()
    if not reply_text:
        raise AppError(
            ErrorCode.AI_UPSTREAM_ERROR,
            "模型没有给出回复",
            status_code=502,
            detail={"user_message_id": user_message.id},
        )

    raw_actions = data.get("actions")
    actions = raw_actions if isinstance(raw_actions, list) else []
    if is_acknowledgement(user_message.content or ""):
        actions = []
    pending_cache: list[tuple[str, dict[str, Any]]] = []
    results, _rejected = await execute_actions(
        session,
        user_id,
        actions,
        idempotency_text=user_message.content or "",
        pending_cache=pending_cache,
    )

    assistant_message = ChatMessage(
        user_id=user_id,
        role="assistant",
        content=reply_text,
        actions=[item.as_dict() for item in results],
    )
    session.add(assistant_message)
    await session.commit()
    # D-17：提交成功之后才落幂等缓存
    for key, payload_dict in pending_cache:
        idempotency.put(key, payload_dict)

    return TurnResult(
        reply=reply_text,
        actions=[item.as_dict() for item in results],
        user_message_id=user_message.id,
        assistant_message_id=assistant_message.id,
        raw_input_id=user_message.image_raw_input_id,
        truncated=reply.truncated,
        written_items=_collect_action_written_items(results),
    )


async def run_turn(
    session: AsyncSession,
    user_id: int,
    *,
    text: str = "",
    image: UploadItem | None = None,
    attachment: SpreadsheetUpload | None = None,
    reuse_user_message_id: int | None = None,
    check_quota: bool = True,
) -> TurnResult:
    """一轮对话：意图路由 →（产品表/清单暂存 | 聊天投喂 | 调模型执行动作）→ 落库。

    `reuse_user_message_id`：前端"重试"时传回来。上一次模型挂了，但用户那句话
    已经落库了；重试再插一条就会出现两个一模一样的绿气泡。所以重试直接复用那一条。
    """
    if reuse_user_message_id is not None:
        if check_quota:
            await quota_service.check_and_consume(session, user_id=user_id, kind="chat", amount=1)
        return await _retry_turn(session, user_id, reuse_user_message_id)

    cleaned = _validate(text, image is not None or attachment is not None)

    if attachment is not None:
        return await run_product_file_turn(
            session, user_id, text=cleaned, attachment=attachment
        )

    decision = chat_intent.classify_chat_intent(
        cleaned,
        filename=image.filename if image is not None else None,
        content_type="image/png" if image is not None else None,
    )
    if image is None and decision.intent == "ingest_product_text":
        staged_turn = await run_product_text_turn(session, user_id, text=cleaned)
        if staged_turn is not None:
            return staged_turn
    if image is None and decision.intent == "ingest_chat_material":
        return await run_chat_ingest_turn(session, user_id, text=cleaned)

    if check_quota:
        await quota_service.check_and_consume(session, user_id=user_id, kind="chat", amount=1)

    raw_input_id: int | None = None
    image_note = ""
    image_log_id: int | None = None
    image_written_items: list[dict[str, Any]] = []
    if image is not None:
        raw_input_id, image_note, image_log_id, image_written_items = await _feed_image(
            session, user_id, image
        )

    # 用户消息先落库：模型挂了这条也在，前端重发不用重打
    user_text = cleaned or "（发了一张截图）"
    if image_note:
        user_text = f"{user_text}\n{image_note}".strip()

    user_message = ChatMessage(
        user_id=user_id,
        role="user",
        content=user_text,
        image_raw_input_id=raw_input_id,
    )
    session.add(user_message)
    await session.commit()

    snapshot = await build_snapshot(session, focus_text=user_text)
    if decision.intent == "general_chat" and decision.sub_intent == "general_knowledge":
        kb_hits = knowledge_service.search_knowledge(user_text, limit=3).get("items") or []
        if kb_hits:
            snapshot["通用知识参考"] = [
                {
                    "title": item["title"],
                    "summary": item["summary"],
                    "key_points": item["key_points"],
                    "avoid": item["avoid"],
                }
                for item in kb_hits
            ]
    history = await _history(session)
    # _history 已经把刚落的这条捞进来，拼 messages 时别重复加
    history = [item for item in history if item.id != user_message.id]

    messages = build_messages(render_prompt(snapshot), history, user_text)

    try:
        reply = await vision.converse(messages)
    except AppError as exc:
        logger.warning("assistant model failed user_id=%s code=%s", user_id, exc.code)
        # 把用户消息 id 带出去：前端重试时复用它，避免会话里出现两条一样的消息
        raise AppError(
            exc.code,
            exc.message,
            status_code=exc.status_code,
            detail={**exc.detail, "user_message_id": user_message.id},
        ) from exc

    if reply.parsed.get("degraded"):
        # 兜底路径：模型没给 JSON，我们只要到了一句话。动作必然为空，这里显式记一笔
        logger.info("assistant reply degraded user_id=%s", user_id)

    data = reply.parsed
    reply_text = str(data.get("reply") or "").strip()
    if not reply_text:
        raise AppError(ErrorCode.AI_UPSTREAM_ERROR, "模型没有给出回复", status_code=502)

    raw_actions = data.get("actions")
    actions = raw_actions if isinstance(raw_actions, list) else []
    if is_acknowledgement(cleaned):
        # 用户只回了"嗯"，模型却要动手 —— 这多半是顺着历史在复读，拦掉
        if actions:
            logger.warning("assistant dropped actions on acknowledgement user_id=%s", user_id)
        actions = []
    pending_cache: list[tuple[str, dict[str, Any]]] = []
    results, _rejected = await execute_actions(
        session, user_id, actions, idempotency_text=cleaned, pending_cache=pending_cache
    )

    all_actions = [item.as_dict() for item in results]
    if image_written_items:
        all_actions.insert(
            0,
            ActionResult(
                type="chat_ingest",
                ok=True,
                summary=f"截图已自动入档 {len(image_written_items)} 条记录",
                ref_id=image_log_id or raw_input_id,
                meta={
                    "raw_input_id": raw_input_id,
                    "extraction_log_id": image_log_id,
                    "written_items": image_written_items,
                    "auto_applied_count": len(image_written_items),
                    "pending_count": 0,
                },
            ).as_dict(),
        )
    all_written_items = [*image_written_items, *_collect_action_written_items(results)]

    assistant_message = ChatMessage(
        user_id=user_id,
        role="assistant",
        content=reply_text,
        actions=all_actions,
    )
    session.add(assistant_message)
    await session.commit()
    # D-17：提交成功之后才落幂等缓存
    for key, payload_dict in pending_cache:
        idempotency.put(key, payload_dict)

    return TurnResult(
        reply=reply_text,
        actions=all_actions,
        user_message_id=user_message.id,
        assistant_message_id=assistant_message.id,
        raw_input_id=raw_input_id,
        truncated=reply.truncated,
        intent=decision.intent,
        extraction_log_id=image_log_id,
        written_items=all_written_items,
    )


# ── 历史读写 ──────────────────────────────────────────────


def to_dict(message: ChatMessage) -> dict[str, Any]:
    """对外形状。前端只认这几个字段。"""
    return {
        "id": message.id,
        "role": message.role,
        "content": message.content,
        "actions": message.actions or [],
        "image_raw_input_id": message.image_raw_input_id,
        "created_at": message.created_at,
    }


async def load_history(session: AsyncSession, limit: int = 50) -> list[dict[str, Any]]:
    """最近 limit 条，按时间正序返回（前端直接渲染）。"""
    rows = list(
        (await session.execute(select(ChatMessage).order_by(ChatMessage.id.desc()).limit(limit)))
        .scalars()
        .all()
    )
    return [to_dict(item) for item in reversed(rows)]


async def clear_history(session: AsyncSession) -> int:
    """清空当前用户的对话。返回删了几条。"""
    result = await session.execute(delete(ChatMessage))
    await session.commit()
    return int(result.rowcount or 0)


# ── 给 Harness 用的：历史拼装 + 落库 ─────────────────────


async def recent_dialogue(user_id: int, turns: int = 4) -> str:
    """把最近几轮对话拼成一段文本，塞进给侧车的任务里。

    为什么不给侧车用"会话 id 续聊"：那样 dsh 自己存一份历史、我们 chat_messages 存一份，
    两份会漂移（用户清空了对话，侧车还记得）。每轮把最近几轮带上，只有一份真相。
    """
    async with scoped_session(user_id) as session:
        rows = list(
            (
                await session.execute(
                    select(ChatMessage).order_by(ChatMessage.id.desc()).limit(turns * 2)
                )
            )
            .scalars()
            .all()
        )
    if not rows:
        return ""
    lines = []
    for item in reversed(rows):
        who = "用户" if item.role == "user" else "助理"
        lines.append(f"{who}：{(item.content or '').strip()[:200]}")
    return "\n".join(lines)


async def record_exchange(
    user_id: int,
    *,
    user_text: str,
    assistant_text: str,
    steps: list[dict[str, Any]] | None = None,
) -> tuple[int | None, int | None]:
    """把一轮（用户 + 助手）落库，返回两条消息 id。

    助手消息的 `actions` 里存的是**工具步骤**（Harness 那条路径），
    和原生路径的"动作结果"共用同一个 JSONB 字段：前端按 type 区分渲染。
    """
    async with scoped_session(user_id) as session:
        user_message = ChatMessage(user_id=user_id, role="user", content=user_text)
        session.add(user_message)
        await session.commit()

        assistant_message = ChatMessage(
            user_id=user_id,
            role="assistant",
            content=assistant_text,
            actions=steps or [],
        )
        session.add(assistant_message)
        await session.commit()
        return user_message.id, assistant_message.id


async def run_turn_scoped(
    user_id: int, *, text: str, check_quota: bool = False
) -> TurnResult:
    """给 SSE 降级路径用：自己开一个带 RLS 变量的 session 跑一轮原生对话。"""
    async with scoped_session(user_id) as session:
        return await run_turn(session, user_id, text=text, check_quota=check_quota)


async def run_product_text_turn_scoped(user_id: int, *, text: str) -> TurnResult | None:
    """给 SSE 意图路由用：解析商品清单文本并落 pending 暂存。"""
    async with scoped_session(user_id) as session:
        return await run_product_text_turn(session, user_id, text=text)


async def run_chat_ingest_turn_scoped(user_id: int, *, text: str) -> TurnResult:
    """给 SSE 意图路由用：按聊天材料归档抽取并落待确认队列。"""
    async with scoped_session(user_id) as session:
        return await run_chat_ingest_turn(session, user_id, text=text)


# ── v1.1.4 复合只读档案简报（1 跳替代 4-5 跳） ──────────────────


def _dedupe_taboos(relationship_taboos: list[Any], facts: list[Fact]) -> list[str]:
    """合并关系禁忌与已确认 taboo 事实，去重保序。"""
    seen: set[str] = set()
    merged: list[str] = []
    candidates = [str(t or "").strip() for t in (relationship_taboos or [])]
    candidates.extend(
        str(f.content or "").strip()
        for f in facts
        if f.category == "taboo" and f.status == "confirmed"
    )
    for item in candidates:
        if not item:
            continue
        key = item.lower()
        if key not in seen:
            seen.add(key)
            merged.append(item)
    return merged


async def get_person_brief(
    session: AsyncSession,
    person_id: int,
    *,
    ledger_limit: int = 12,
    fact_limit: int = 30,
) -> dict[str, Any]:
    """复合只读简报：单次 RLS 查询聚齐档案、人群标签、全量禁忌、事实、近 12 月往来/互动与温度。"""
    detail = await person_service.get_person_detail(session, person_id)
    rel = detail.relationship
    today = local_today()
    since_12m = today - timedelta(days=365)
    since_12m_dt = datetime.now(UTC) - timedelta(days=365)

    all_facts = await profile_service.facts_of(session, person_id)
    taboos = _dedupe_taboos(list(rel.taboo or []), all_facts)
    dates = await assistant_service.person_dates(session, person_id, limit=5)

    ledger_rows = list(
        (
            await session.execute(
                select(Ledger)
                .where(
                    Ledger.person_id == person_id,
                    Ledger.status == "confirmed",
                    Ledger.occurred_at >= since_12m,
                )
                .order_by(Ledger.occurred_at.desc(), Ledger.id.desc())
                .limit(max(1, min(ledger_limit, 50)))
            )
        )
        .scalars()
        .all()
    )
    ledger_agg = (
        await session.execute(
            select(
                func.count().label("count_12m"),
                func.coalesce(
                    func.sum(case((Ledger.direction == "in", Ledger.amount), else_=Decimal("0"))),
                    Decimal("0"),
                ).label("total_in"),
                func.coalesce(
                    func.sum(case((Ledger.direction == "out", Ledger.amount), else_=Decimal("0"))),
                    Decimal("0"),
                ).label("total_out"),
                func.coalesce(
                    func.sum(case((Ledger.settled_at.is_(None), 1), else_=0)),
                    0,
                ).label("unsettled"),
            ).where(
                Ledger.person_id == person_id,
                Ledger.status == "confirmed",
                Ledger.occurred_at >= since_12m,
            )
        )
    ).one()
    ledger_count_12m = int(ledger_agg.count_12m or 0)
    ledger_total_in_12m = Decimal(ledger_agg.total_in or 0)
    ledger_total_out_12m = Decimal(ledger_agg.total_out or 0)
    ledger_unsettled_12m = int(ledger_agg.unsettled or 0)
    interactions_12m = int(
        (
            await session.execute(
                select(func.count())
                .select_from(RawInput)
                .where(
                    RawInput.person_id == person_id,
                    RawInput.status == "done",
                    RawInput.created_at >= since_12m_dt,
                )
            )
        ).scalar_one()
        or 0
    )
    temp_data = await temperature_service.read(session, person_id, today=today)

    last_at = rel.last_interaction_at
    days_since_last: int | None = None
    if last_at is not None:
        last_local = (
            last_at.astimezone(BUSINESS_TZ)
            if last_at.tzinfo is not None
            else last_at.replace(tzinfo=UTC).astimezone(BUSINESS_TZ)
        )
        days_since_last = max(0, (today - last_local.date()).days)

    persona_tags = [str(tag) for tag in (detail.person.persona_tags or [])]
    return {
        "person_id": detail.person.id or person_id,
        "profile": {
            "id": detail.person.id or person_id,
            "nickname": detail.person.nickname,
            "aliases": [str(item) for item in (detail.person.aliases or [])],
            "circle": rel.circle,
            "stage": rel.stage,
            "roles": [str(item) for item in (rel.roles or [])],
            "gift_budget_min": (
                str(rel.gift_budget_min) if rel.gift_budget_min is not None else None
            ),
            "gift_budget_max": (
                str(rel.gift_budget_max) if rel.gift_budget_max is not None else None
            ),
            "birthday": rel.birthday_solar.isoformat() if rel.birthday_solar else None,
            "tags": detail.tags,
            "persona_tags": persona_tags,
            "note": detail.person.note,
            "summary": detail.person.summary,
            "counts": detail.counts,
            "dates": dates,
        },
        "persona_tags": persona_tags,
        "taboos": taboos,
        "facts": [
            {
                "content": fact.content,
                "category": fact.category,
                "weight": fact.weight,
                "evidence": fact.evidence,
                "confirmed_at": (
                    fact.last_confirmed_at.isoformat() if fact.last_confirmed_at else None
                ),
            }
            for fact in all_facts[: max(1, min(fact_limit, 50))]
        ],
        "ledger_12m": {
            "total_in": str(ledger_total_in_12m),
            "total_out": str(ledger_total_out_12m),
            "count_12m": ledger_count_12m,
            "unsettled": ledger_unsettled_12m,
            "recent": [
                {
                    "direction": row.direction,
                    "kind": row.kind,
                    "amount": str(row.amount),
                    "occurred_at": row.occurred_at.isoformat(),
                    "due_date": row.due_date.isoformat() if row.due_date else None,
                    "note": row.note,
                }
                for row in ledger_rows
            ],
        },
        "interactions": {
            "last_interaction_at": last_at.isoformat() if last_at else None,
            "days_since_last": days_since_last,
            "count_12m": interactions_12m,
        },
        "temperature": {
            "score": temp_data.get("score"),
            "insufficient": bool(temp_data.get("insufficient", True)),
            "trend": temp_data.get("trend"),
            "direction": str(temp_data.get("direction") or "unknown"),
            "scenario": bool(temp_data.get("scenario", False)),
            "quadrant": str(temp_data.get("quadrant") or "unknown"),
            "quadrant_label": str(temp_data.get("quadrant_label") or ""),
            "declining_factors": int(temp_data.get("declining_factors") or 0),
            "alert_allowed": bool(temp_data.get("alert_allowed", False)),
        },
    }
