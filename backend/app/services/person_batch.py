"""联系人批量操作与无损去重合并（v1.1.8）。

三条硬规则：
  ① 严禁 import fastapi（可脱离 HTTP 单测）
  ② 严禁手写 where user_id（完全依赖 PostgreSQL RLS 隔离）
  ③ 日志只记 person_id 与计数，绝不记录人名、别名、标签或正文（隐私红线）
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.event import Event, Reminder
from app.models.fact import Fact, Tag
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.models.perception import PerceptionState
from app.models.person import Person
from app.models.person_tag import PersonTag
from app.models.preference import InferredPreference
from app.models.relationship import Relationship
from app.models.temperature import TemperatureSnapshot
from app.models.todo import Todo
from app.models.todo_template import TodoTemplate
from app.models.vector import VectorChunk
from app.services import ledger as ledger_service
from app.services.person import (
    CIRCLES,
    MAX_PERSONA_TAGS,
    merge_persona_tags,
    normalize_persona_tags,
)

logger = logging.getLogger(__name__)

MAX_BATCH_PERSONS = 200
_STAGE_RANK = {"cold": 0, "new": 1, "familiar": 2, "core": 3}
_NAME_DECORATION_RE = re.compile(r"[\s\-_·•（(【\[].*$")
_NON_WORD_RE = re.compile(r"[\s\-_·•()（）\[\]【】]+")


def _normalize_name_key(raw: str) -> str:
    return _NON_WORD_RE.sub("", (raw or "").strip().lower())


def _strip_name_suffix(raw: str) -> str:
    base = _NAME_DECORATION_RE.sub("", (raw or "").strip())
    return _normalize_name_key(base)


def _dedup_preserve_order(values: list[str], *, limit: int | None = None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        cleaned = str(item or "").strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if limit is not None and len(out) >= limit:
            break
    return out


async def batch_update_persons(
    session: AsyncSession,
    person_ids: list[int],
    *,
    add_persona_tags: list[str] | None = None,
    remove_persona_tags: list[str] | None = None,
    circle: str | None = None,
) -> dict[str, Any]:
    """批量修改已确认联系人的身份小标签（增/删）与所属圈层（core/pool）。"""
    unique_ids: list[int] = []
    seen_ids: set[int] = set()
    for raw_id in person_ids:
        pid = int(raw_id)
        if pid > 0 and pid not in seen_ids:
            seen_ids.add(pid)
            unique_ids.append(pid)

    if not unique_ids:
        raise AppError(ErrorCode.VALIDATION_ERROR, "请至少选择一位联系人", status_code=400)
    if len(unique_ids) > MAX_BATCH_PERSONS:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"单次批量操作最多支持 {MAX_BATCH_PERSONS} 位联系人",
            status_code=400,
        )
    if circle is not None and circle not in CIRCLES:
        raise AppError(ErrorCode.VALIDATION_ERROR, "圈层只能是 core 或 pool", status_code=400)

    add_tags = normalize_persona_tags(add_persona_tags)
    remove_tags = normalize_persona_tags(remove_persona_tags)
    remove_keys = {tag.lower() for tag in remove_tags}

    if circle is None and not add_tags and not remove_tags:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "请至少指定一项要批量修改的标签或圈层",
            status_code=400,
        )

    rows = (
        await session.execute(
            select(Person, Relationship)
            .join(Relationship, Relationship.person_id == Person.id)
            .where(
                Person.id.in_(unique_ids),
                Person.status == "confirmed",
                Person.deleted_at.is_(None),
            )
        )
    ).all()

    found_by_id = {int(person.id or 0): (person, rel) for person, rel in rows}
    updated_ids: list[int] = []
    skipped_ids: list[int] = []

    for pid in unique_ids:
        pair = found_by_id.get(pid)
        if pair is None:
            skipped_ids.append(pid)
            continue
        person, rel = pair

        if remove_keys or add_tags:
            current = normalize_persona_tags(person.persona_tags)
            if remove_keys:
                current = [tag for tag in current if tag.lower() not in remove_keys]
            if add_tags:
                current, _ = merge_persona_tags(current, add_tags, max_tags=MAX_PERSONA_TAGS)
            person.persona_tags = current
            session.add(person)

        if circle is not None and rel.circle != circle:
            rel.circle = circle
            if circle == "core":
                rel.promote_dismissed_at = None
                rel.promote_dismissed_max_amount = None
            session.add(rel)

        updated_ids.append(pid)

    await session.commit()
    logger.info(
        "batch_update_persons updated=%s skipped=%s circle=%s",
        len(updated_ids),
        len(skipped_ids),
        circle or "-",
    )
    return {
        "updated_count": len(updated_ids),
        "updated_ids": updated_ids,
        "skipped_ids": skipped_ids,
        "circle": circle,
        "added_tags": add_tags,
        "removed_tags": remove_tags,
    }


async def _record_counts_by_person(
    session: AsyncSession, person_ids: list[int]
) -> dict[int, int]:
    """统计每个联系人名下的核心资产条数，用于推荐合并时的主档案。"""
    if not person_ids:
        return {}
    totals: dict[int, int] = defaultdict(int)
    for model in (Fact, Event, Ledger, Todo):
        rows = (
            await session.execute(
                select(model.person_id, func.count())
                .where(model.person_id.in_(person_ids))
                .group_by(model.person_id)
            )
        ).all()
        for pid, cnt in rows:
            if pid is not None:
                totals[int(pid)] += int(cnt)
    return dict(totals)


def _extract_non_empty_values(mapping: dict[str, Any] | None) -> set[str]:
    if not isinstance(mapping, dict):
        return set()
    values: set[str] = set()
    for val in mapping.values():
        cleaned = str(val or "").strip().lower()
        if len(cleaned) >= 4:
            values.add(cleaned)
    return values


async def find_duplicate_persons(session: AsyncSession) -> list[dict[str, Any]]:
    """扫描当前账号下疑似重复的已确认联系人对，按匹配度倒序返回。"""
    rows = (
        await session.execute(
            select(Person, Relationship)
            .join(Relationship, Relationship.person_id == Person.id)
            .where(Person.status == "confirmed", Person.deleted_at.is_(None))
            .order_by(Person.id.asc())
        )
    ).all()
    if len(rows) < 2:
        return []

    person_ids = [int(person.id or 0) for person, _ in rows]
    counts = await _record_counts_by_person(session, person_ids)

    prepared: list[dict[str, Any]] = []
    for person, rel in rows:
        pid = int(person.id or 0)
        nick_key = _normalize_name_key(person.nickname)
        base_key = _strip_name_suffix(person.nickname)
        alias_keys = {
            _normalize_name_key(alias)
            for alias in (person.aliases or [])
            if _normalize_name_key(alias)
        }
        prepared.append(
            {
                "person": person,
                "rel": rel,
                "id": pid,
                "nick_key": nick_key,
                "base_key": base_key,
                "all_names": ({nick_key} if nick_key else set()) | alias_keys,
                "platform_vals": _extract_non_empty_values(person.platform_ids),
                "contact_vals": _extract_non_empty_values(person.contact),
                "record_count": counts.get(pid, 0),
            }
        )

    candidates: list[dict[str, Any]] = []
    total = len(prepared)
    for i in range(total):
        left = prepared[i]
        for j in range(i + 1, total):
            right = prepared[j]
            reasons: list[str] = []
            score = 0.0

            if left["nick_key"] and left["nick_key"] == right["nick_key"]:
                reasons.append("exact_nickname")
                score = max(score, 0.98)
            elif left["all_names"] & right["all_names"]:
                reasons.append("alias_overlap")
                score = max(score, 0.90)

            if left["platform_vals"] & right["platform_vals"]:
                reasons.append("shared_platform_id")
                score = max(score, 0.99)

            if left["contact_vals"] & right["contact_vals"]:
                reasons.append("shared_contact")
                score = max(score, 0.95)

            if (
                not reasons
                and left["base_key"]
                and len(left["base_key"]) >= 2
                and left["base_key"] == right["base_key"]
            ):
                reasons.append("similar_name")
                score = max(score, 0.78)

            if not reasons:
                continue

            # 推荐资产更多、或同资产时圈层为核心/创建时间更早的作为主档案
            left_rank = (
                1 if left["rel"].circle == "core" else 0,
                left["record_count"],
                -left["id"],
            )
            right_rank = (
                1 if right["rel"].circle == "core" else 0,
                right["record_count"],
                -right["id"],
            )
            primary_item, dup_item = (
                (left, right) if left_rank >= right_rank else (right, left)
            )
            candidates.append(
                {
                    "primary": _serialize_candidate(primary_item),
                    "duplicate": _serialize_candidate(dup_item),
                    "reasons": reasons,
                    "score": round(score, 2),
                }
            )

    candidates.sort(
        key=lambda item: (-item["score"], item["primary"]["id"], item["duplicate"]["id"])
    )
    return candidates


def _serialize_candidate(entry: dict[str, Any]) -> dict[str, Any]:
    person: Person = entry["person"]
    rel: Relationship = entry["rel"]
    return {
        "id": entry["id"],
        "nickname": person.nickname,
        "aliases": list(person.aliases or []),
        "circle": rel.circle,
        "stage": rel.stage,
        "persona_tags": list(person.persona_tags or []),
        "record_count": entry["record_count"],
    }


def _latest_dt(a: datetime | None, b: datetime | None) -> datetime | None:
    if a is None:
        return b
    if b is None:
        return a
    return a if a >= b else b


async def _merge_unique_tags(
    session: AsyncSession, primary_id: int, duplicate_id: int
) -> int:
    existing_keys = set(
        (
            await session.execute(
                select(Tag.key, Tag.value).where(Tag.person_id == primary_id)
            )
        ).all()
    )
    dup_tags = (
        (await session.execute(select(Tag).where(Tag.person_id == duplicate_id)))
        .scalars()
        .all()
    )
    moved = 0
    for tag in dup_tags:
        if (tag.key, tag.value) in existing_keys:
            await session.delete(tag)
        else:
            existing_keys.add((tag.key, tag.value))
            tag.person_id = primary_id
            session.add(tag)
            moved += 1
    await session.flush()
    return moved


async def _merge_unique_person_tags(
    session: AsyncSession, primary_id: int, duplicate_id: int
) -> tuple[int, list[str]]:
    primary_rows = (
        (await session.execute(select(PersonTag).where(PersonTag.person_id == primary_id)))
        .scalars()
        .all()
    )
    primary_by_label = {row.label: row for row in primary_rows}
    dup_rows = (
        (await session.execute(select(PersonTag).where(PersonTag.person_id == duplicate_id)))
        .scalars()
        .all()
    )
    moved = 0
    all_labels = [row.label for row in primary_rows]
    for row in dup_rows:
        existing = primary_by_label.get(row.label)
        if existing is not None:
            if row.is_pinned and not existing.is_pinned:
                existing.is_pinned = True
                session.add(existing)
            await session.delete(row)
        else:
            row.person_id = primary_id
            session.add(row)
            primary_by_label[row.label] = row
            all_labels.append(row.label)
            moved += 1
    await session.flush()
    return moved, all_labels


async def _merge_unique_preferences(
    session: AsyncSession, primary_id: int, duplicate_id: int
) -> int:
    existing_labels = {
        str(lbl).lower()
        for lbl in (
            await session.execute(
                select(InferredPreference.label).where(
                    InferredPreference.person_id == primary_id
                )
            )
        )
        .scalars()
        .all()
    }
    dup_rows = (
        (
            await session.execute(
                select(InferredPreference).where(
                    InferredPreference.person_id == duplicate_id
                )
            )
        )
        .scalars()
        .all()
    )
    moved = 0
    for pref in dup_rows:
        key = pref.label.lower()
        if key in existing_labels:
            await session.delete(pref)
        else:
            existing_labels.add(key)
            pref.person_id = primary_id
            session.add(pref)
            moved += 1
    await session.flush()
    return moved


async def _merge_unique_temperatures(
    session: AsyncSession, primary_id: int, duplicate_id: int
) -> int:
    existing_days = set(
        (
            await session.execute(
                select(TemperatureSnapshot.day).where(
                    TemperatureSnapshot.person_id == primary_id
                )
            )
        )
        .scalars()
        .all()
    )
    dup_rows = (
        (
            await session.execute(
                select(TemperatureSnapshot).where(
                    TemperatureSnapshot.person_id == duplicate_id
                )
            )
        )
        .scalars()
        .all()
    )
    moved = 0
    for snap in dup_rows:
        if snap.day in existing_days:
            await session.delete(snap)
        else:
            existing_days.add(snap.day)
            snap.person_id = primary_id
            session.add(snap)
            moved += 1
    await session.flush()
    return moved


async def _merge_perception_state(
    session: AsyncSession, primary_id: int, duplicate_id: int
) -> int:
    primary_state = (
        await session.execute(
            select(PerceptionState).where(PerceptionState.person_id == primary_id)
        )
    ).scalar_one_or_none()
    dup_state = (
        await session.execute(
            select(PerceptionState).where(PerceptionState.person_id == duplicate_id)
        )
    ).scalar_one_or_none()

    if dup_state is None:
        return 0
    if primary_state is None:
        dup_state.person_id = primary_id
        session.add(dup_state)
        await session.flush()
        return 1

    # 两者都有状态时，保留更活跃态、最近响应时间与更低的忽略连击数
    if dup_state.state == "active" and primary_state.state != "active":
        primary_state.state = "active"
        primary_state.source_fact_id = dup_state.source_fact_id or primary_state.source_fact_id
        primary_state.reason_code = dup_state.reason_code or primary_state.reason_code
    primary_state.last_notified_at = _latest_dt(
        primary_state.last_notified_at, dup_state.last_notified_at
    )
    primary_state.last_responded_at = _latest_dt(
        primary_state.last_responded_at, dup_state.last_responded_at
    )
    primary_state.ignore_streak = min(primary_state.ignore_streak, dup_state.ignore_streak)
    if primary_state.recheck_on is None:
        primary_state.recheck_on = dup_state.recheck_on
    elif dup_state.recheck_on is not None:
        primary_state.recheck_on = min(primary_state.recheck_on, dup_state.recheck_on)
    session.add(primary_state)
    await session.delete(dup_state)
    await session.flush()
    return 1


def _merge_relationships(primary_rel: Relationship, dup_rel: Relationship) -> None:
    primary_rel.roles = _dedup_preserve_order(
        [*(primary_rel.roles or []), *(dup_rel.roles or [])], limit=5
    ) or ["customer"]
    if primary_rel.circle != "core" and dup_rel.circle == "core":
        primary_rel.circle = "core"
        primary_rel.promote_dismissed_at = None
        primary_rel.promote_dismissed_max_amount = None

    if primary_rel.stage_source != "manual":
        if _STAGE_RANK.get(dup_rel.stage, 0) > _STAGE_RANK.get(primary_rel.stage, 0):
            primary_rel.stage = dup_rel.stage
            if dup_rel.stage_source == "manual":
                primary_rel.stage_source = "manual"
                primary_rel.stage_updated_at = dup_rel.stage_updated_at

    if primary_rel.birthday_type is None and dup_rel.birthday_type is not None:
        primary_rel.birthday_type = dup_rel.birthday_type
    if primary_rel.birthday_solar is None and dup_rel.birthday_solar is not None:
        primary_rel.birthday_solar = dup_rel.birthday_solar
    if primary_rel.birthday_lunar is None and dup_rel.birthday_lunar is not None:
        primary_rel.birthday_lunar = dup_rel.birthday_lunar
    if primary_rel.gift_budget_min is None and dup_rel.gift_budget_min is not None:
        primary_rel.gift_budget_min = dup_rel.gift_budget_min
    if primary_rel.gift_budget_max is None and dup_rel.gift_budget_max is not None:
        primary_rel.gift_budget_max = dup_rel.gift_budget_max

    primary_rel.taboo = _dedup_preserve_order(
        [*(primary_rel.taboo or []), *(dup_rel.taboo or [])]
    )
    primary_rel.last_interaction_at = _latest_dt(
        primary_rel.last_interaction_at, dup_rel.last_interaction_at
    )
    primary_rel.is_active = bool(primary_rel.is_active or dup_rel.is_active)


async def merge_persons(
    session: AsyncSession, primary_id: int, duplicate_id: int
) -> dict[str, Any]:
    """单事务无损合并重复联系人：迁移全部事实/事件/待办/往来/关系/标签/偏好/感知态并删除重复壳。"""
    if primary_id == duplicate_id:
        raise AppError(
            ErrorCode.VALIDATION_ERROR, "不能把同一个人合并给自己", status_code=400
        )

    # 按主键升序加 FOR UPDATE 行锁，消除并发互换主次/重复合并时的死锁与竞态
    first_id, second_id = (
        (primary_id, duplicate_id) if primary_id < duplicate_id else (duplicate_id, primary_id)
    )
    locked_rows = (
        (
            await session.execute(
                select(Person)
                .where(Person.id.in_((first_id, second_id)), Person.deleted_at.is_(None))
                .order_by(Person.id.asc())
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    locked_by_id = {int(row.id or 0): row for row in locked_rows}
    primary = locked_by_id.get(primary_id)
    duplicate = locked_by_id.get(duplicate_id)
    if (
        primary is None
        or duplicate is None
        or primary.status != "confirmed"
        or duplicate.status != "confirmed"
        or primary.deleted_at is not None
        or duplicate.deleted_at is not None
    ):
        raise AppError(ErrorCode.NOT_FOUND, "找不到要合并的联系人", status_code=404)

    primary_rel = (
        await session.execute(
            select(Relationship).where(Relationship.person_id == primary_id)
        )
    ).scalar_one_or_none()
    dup_rel = (
        await session.execute(
            select(Relationship).where(Relationship.person_id == duplicate_id)
        )
    ).scalar_one_or_none()
    if primary_rel is None:
        raise AppError(ErrorCode.INTERNAL_ERROR, "主档案关系数据缺失", status_code=500)

    # 1) 无唯一键冲突的表直接批量改挂 person_id
    moved_facts = (
        await session.execute(
            update(Fact).where(Fact.person_id == duplicate_id).values(person_id=primary_id)
        )
    ).rowcount or 0
    moved_events = (
        await session.execute(
            update(Event).where(Event.person_id == duplicate_id).values(person_id=primary_id)
        )
    ).rowcount or 0
    moved_reminders = (
        await session.execute(
            update(Reminder)
            .where(Reminder.person_id == duplicate_id)
            .values(person_id=primary_id)
        )
    ).rowcount or 0
    moved_todos = (
        await session.execute(
            update(Todo).where(Todo.person_id == duplicate_id).values(person_id=primary_id)
        )
    ).rowcount or 0
    moved_todo_templates = (
        await session.execute(
            update(TodoTemplate)
            .where(TodoTemplate.person_id == duplicate_id)
            .values(person_id=primary_id)
        )
    ).rowcount or 0
    moved_ledger = (
        await session.execute(
            update(Ledger).where(Ledger.person_id == duplicate_id).values(person_id=primary_id)
        )
    ).rowcount or 0
    moved_raw_inputs = (
        await session.execute(
            update(RawInput)
            .where(RawInput.person_id == duplicate_id)
            .values(person_id=primary_id)
        )
    ).rowcount or 0
    moved_segments = (
        await session.execute(
            update(ChatSegment)
            .where(ChatSegment.person_id == duplicate_id)
            .values(person_id=primary_id)
        )
    ).rowcount or 0
    moved_vectors = (
        await session.execute(
            update(VectorChunk)
            .where(VectorChunk.person_id == duplicate_id)
            .values(person_id=primary_id)
        )
    ).rowcount or 0

    # 2) 带唯一约束的子表去重迁移
    moved_tags = await _merge_unique_tags(session, primary_id, duplicate_id)
    moved_person_tags, merged_pt_labels = await _merge_unique_person_tags(
        session, primary_id, duplicate_id
    )
    moved_prefs = await _merge_unique_preferences(session, primary_id, duplicate_id)
    moved_temps = await _merge_unique_temperatures(session, primary_id, duplicate_id)
    moved_perception = await _merge_perception_state(session, primary_id, duplicate_id)

    # 3) 合并关系与基础身份字段，并重算 persona_tags
    if dup_rel is not None:
        _merge_relationships(primary_rel, dup_rel)
        session.add(primary_rel)

    merged_aliases = _dedup_preserve_order(
        [
            *(primary.aliases or []),
            duplicate.nickname,
            *(duplicate.aliases or []),
        ]
    )
    primary.aliases = [
        alias for alias in merged_aliases if alias.lower() != primary.nickname.strip().lower()
    ]
    primary.platform_ids = {**(duplicate.platform_ids or {}), **(primary.platform_ids or {})}
    primary.contact = {**(duplicate.contact or {}), **(primary.contact or {})}
    primary.profile = {**(duplicate.profile or {}), **(primary.profile or {})}

    p_note = (primary.note or "").strip()
    d_note = (duplicate.note or "").strip()
    note_truncated = False
    if p_note and d_note and d_note not in p_note:
        combined_note = f"{p_note}\n---\n{d_note}"
        if len(combined_note) > 2000:
            note_truncated = True
        primary.note = combined_note[:2000]
    elif not p_note and d_note:
        if len(d_note) > 2000:
            note_truncated = True
        primary.note = d_note[:2000]

    # 对齐 persona_tags 上限：保留 MAX_PERSONA_TAGS 条，并显式返回溢出标签列表供前端提示
    all_persona_candidates = normalize_persona_tags(
        [*(primary.persona_tags or []), *(duplicate.persona_tags or []), *merged_pt_labels],
        max_tags=1000,
    )
    recalculated_persona_tags = all_persona_candidates[:MAX_PERSONA_TAGS]
    dropped_persona_tags = all_persona_candidates[MAX_PERSONA_TAGS:]
    primary.persona_tags = recalculated_persona_tags
    primary.summary_stale = True
    session.add(primary)
    await session.flush()

    # 4) 删除重复联系人壳（子记录均已迁走，relationships 由外键级联清理）
    await session.execute(delete(Person).where(Person.id == duplicate_id))
    await session.flush()

    # 5) 重算往来累计金额，保证与合并后 ledger 严格一致
    await ledger_service.recalc_totals(session, primary_id)
    await session.commit()

    logger.info(
        "merge_persons primary_id=%s merged_from_id=%s moved_facts=%s moved_ledger=%s "
        "dropped_persona_tags=%s note_truncated=%s",
        primary_id,
        duplicate_id,
        moved_facts,
        moved_ledger,
        len(dropped_persona_tags),
        note_truncated,
    )
    return {
        "primary_id": primary_id,
        "merged_from_id": duplicate_id,
        "nickname": primary.nickname,
        "aliases": list(primary.aliases),
        "persona_tags": list(primary.persona_tags),
        "dropped_persona_tags": dropped_persona_tags,
        "note_truncated": note_truncated,
        "circle": primary_rel.circle,
        "moved": {
            "facts": int(moved_facts),
            "events": int(moved_events),
            "reminders": int(moved_reminders),
            "todos": int(moved_todos),
            "todo_templates": int(moved_todo_templates),
            "ledger": int(moved_ledger),
            "raw_inputs": int(moved_raw_inputs),
            "chat_segments": int(moved_segments),
            "tags": int(moved_tags),
            "person_tags": int(moved_person_tags),
            "preferences": int(moved_prefs),
            "perception_states": int(moved_perception),
            "temperature_snapshots": int(moved_temps),
            "vector_chunks": int(moved_vectors),
        },
    }
