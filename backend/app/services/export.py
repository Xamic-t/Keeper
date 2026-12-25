"""全量导出：把每个人的 JSON 和清单打成 ZIP。"""

import csv
import io
import json
import re
import tempfile
import zipfile
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.sanitize import neutralize_formula_cell
from app.models.event import Event
from app.models.person import Person
from app.models.product import Product
from app.models.profile_field import ProfileField
from app.models.todo import Todo
from app.services import person as person_service

# ZIP 条目名里只允许：文字、数字、下划线、连字符、汉字。其它一律换成下划线。
# 不这么干，昵称里写 `../../etc/x` 就能在解压时跳出导出目录（Zip Slip，评审 P2-12）。
_UNSAFE_NAME = re.compile(r"[^\w\u4e00-\u9fff-]")


def safe_name(text: str, fallback: str = "person") -> str:
    """把人名清洗成可以放进 ZIP 路径的片段。纯符号的名字退化成 fallback。"""
    cleaned = _UNSAFE_NAME.sub("_", text or "").strip("_")
    return cleaned[:80] or fallback


async def build_archive(session: AsyncSession) -> tempfile.SpooledTemporaryFile[bytes]:
    """打包全部人的档案。超过 1MB 自动落临时磁盘，不把整个 ZIP 堆在内存里。"""
    persons = list(
        (
            await session.execute(
                select(Person).where(Person.deleted_at.is_(None)).order_by(Person.id)
            )
        )
        .scalars()
        .all()
    )
    buffer: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(
        max_size=1024 * 1024, mode="w+b"
    )
    try:
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            index: list[dict[str, Any]] = []
            for person in persons:
                if person.id is None:
                    continue
                data = await person_service.export_person(session, person.id)
                archive.writestr(
                    f"persons/{person.id}-{safe_name(person.nickname)}.json",
                    json.dumps(data, ensure_ascii=False, indent=2),
                )
                index.append(
                    {
                        "id": person.id,
                        "nickname": person.nickname,
                        "facts": len(data["facts"]),
                        "ledger": len(data["ledger"]),
                        "events": len(data["events"]),
                        "tags": len(data["tags"]),
                    }
                )

            # B-09：把待办、自定义字段、产品库与全局事件一并打进 ZIP，确保数据完整可迁移
            todos = list(
                (
                    await session.execute(
                        select(Todo).where(Todo.deleted_at.is_(None)).order_by(Todo.id)
                    )
                )
                .scalars()
                .all()
            )
            archive.writestr(
                "todos.json",
                json.dumps(
                    [
                        {
                            "id": t.id,
                            "person_id": t.person_id,
                            "title": t.title,
                            "detail": t.detail,
                            "status": t.status,
                            "due_date": t.due_date.isoformat() if t.due_date else None,
                            "remind_policy": t.remind_policy,
                            "remind_offsets": t.remind_offsets,
                        }
                        for t in todos
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
            )
            fields = list(
                (await session.execute(select(ProfileField).order_by(ProfileField.id)))
                .scalars()
                .all()
            )
            archive.writestr(
                "profile_fields.json",
                json.dumps(
                    [
                        {
                            "key": pf.key,
                            "label": pf.label,
                            "type": pf.type,
                            "layer": pf.layer,
                            "options": pf.options,
                            "is_active": pf.is_active,
                        }
                        for pf in fields
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
            )
            products = list(
                (
                    await session.execute(
                        select(Product)
                        .where(Product.status != "pending", Product.deleted_at.is_(None))
                        .order_by(Product.id)
                    )
                )
                .scalars()
                .all()
            )
            archive.writestr(
                "products.json",
                json.dumps(
                    [
                        {
                            "id": p.id,
                            "name": p.name,
                            "category": p.category,
                            "price_min": str(p.price_min) if p.price_min is not None else None,
                            "price_max": str(p.price_max) if p.price_max is not None else None,
                            "status": p.status,
                            "selling_points": p.selling_points,
                            "scene_tags": p.scene_tags,
                            "target_audience": p.target_audience,
                            "avoid_taboos": p.avoid_taboos,
                        }
                        for p in products
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
            )
            global_events = list(
                (
                    await session.execute(
                        select(Event)
                        .where(
                            Event.person_id.is_(None),
                            Event.status == "confirmed",
                            Event.deleted_at.is_(None),
                        )
                        .order_by(Event.occurs_on)
                    )
                )
                .scalars()
                .all()
            )
            archive.writestr(
                "events.json",
                json.dumps(
                    [
                        {
                            "id": e.id,
                            "type": e.type,
                            "title": e.title,
                            "occurs_on": e.occurs_on.isoformat(),
                            "rrule": e.rrule,
                        }
                        for e in global_events
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
            )

            csv_buffer = io.StringIO()
            writer = csv.DictWriter(
                csv_buffer, fieldnames=["id", "nickname", "facts", "ledger", "events", "tags"]
            )
            writer.writeheader()
            writer.writerows(
                [
                    {k: neutralize_formula_cell(v) for k, v in row.items()}
                    for row in index
                ]
            )
            archive.writestr("index.csv", csv_buffer.getvalue())
            archive.writestr(
                "README.txt",
                "Keeper 全量导出。index.csv 是名单，persons/ 下是每个人的完整档案 JSON，"
                "另含 todos.json / profile_fields.json / products.json / events.json。\n",
            )

        buffer.seek(0)
        return buffer
    except Exception:
        buffer.close()
        raise
