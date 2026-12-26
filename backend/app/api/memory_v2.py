"""Memory 2.0 路由：三层记忆装配、轻量关系图谱与夜间记忆巩固。

每个路由函数严格 <= 30 行，不直接碰数据库，写操作强制 CSRF。
"""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.services import memory_v2 as memory_service

router = APIRouter(tags=["memory-v2"])


class PersonRelationCreateIn(BaseModel):
    target_person_id: int = Field(ge=1)
    relation_type: str = Field(min_length=1, max_length=40)
    note: str = Field(default="", max_length=500)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class MemoryConsolidateIn(BaseModel):
    person_id: int | None = Field(default=None, ge=1)
    window_days: int = Field(default=30, ge=1, le=365)
    as_of: date | None = None


@router.get(
    "/persons/{person_id}/memory-layers",
    response_model=DataResponse[dict[str, Any]],
    summary="获取联系人三层记忆（Core / Semantic / Episodic）",
)
async def get_person_memory_layers(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    include_superseded: bool = False,
) -> dict[str, Any]:
    data = await memory_service.build_person_memory_layers(
        session,
        person_id,
        include_superseded=include_superseded,
    )
    return ok(data)


@router.get(
    "/persons/{person_id}/relations",
    response_model=DataResponse[list[dict[str, Any]]],
    summary="查询联系人的轻量人际关系边及对端上下文",
)
async def list_person_relations(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    items = await memory_service.list_person_relations_with_context(session, person_id)
    return ok(items)


@router.post(
    "/persons/{person_id}/relations",
    response_model=DataResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
    summary="新增联系人之间的人际关系边",
    dependencies=[Depends(require_csrf)],
)
async def create_person_relation(
    person_id: int,
    payload: PersonRelationCreateIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    edge = await memory_service.add_person_relation(
        session,
        user_id=user.id,
        source_person_id=person_id,
        target_person_id=payload.target_person_id,
        relation_type=payload.relation_type,
        note=payload.note,
        confidence=payload.confidence,
    )
    return ok(
        {
            "id": edge.id or 0,
            "source_person_id": edge.source_person_id,
            "target_person_id": edge.target_person_id,
            "relation_type": edge.relation_type,
            "note": edge.note,
            "confidence": edge.confidence,
            "created_at": edge.created_at.isoformat() if edge.created_at else None,
        }
    )


@router.delete(
    "/persons/{person_id}/relations/{relation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除联系人关系边",
    dependencies=[Depends(require_csrf)],
)
async def remove_person_relation(
    person_id: int,
    relation_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    await memory_service.delete_person_relation(
        session,
        person_id=person_id,
        relation_id=relation_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/memory/consolidate",
    response_model=DataResponse[dict[str, Any]],
    summary="触发情景记忆巩固（Sleep Consolidation）",
    dependencies=[Depends(require_csrf)],
)
async def trigger_memory_consolidation(
    payload: MemoryConsolidateIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    episodes = await memory_service.consolidate_person_memories(
        session,
        user_id=user.id,
        person_id=payload.person_id,
        window_days=payload.window_days,
        as_of=payload.as_of,
    )
    return ok(
        {
            "consolidated_count": len(episodes),
            "episodes": [
                {
                    "id": ep.id or 0,
                    "person_id": ep.person_id,
                    "period_start": ep.period_start.isoformat(),
                    "period_end": ep.period_end.isoformat(),
                    "summary": ep.summary,
                    "key_topics": list(ep.key_topics or []),
                    "source_count": ep.source_count,
                }
                for ep in episodes
            ],
        }
    )
