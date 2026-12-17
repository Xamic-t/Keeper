"""用户侧全局分层检索路由（GET /api/search，specs/12-rag.md）。"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import get_session
from app.services import embedding as embedding_service
from app.services import rag as rag_service

router = APIRouter(tags=["search"])


class UserSearchItemOut(BaseModel):
    content: str
    source_type: str
    source_id: int | None = None
    person_id: int | None = None
    person_nickname: str | None = None
    fact_id: int | None = None
    raw_input_id: int | None = None
    thumb_url: str | None = None
    scope: str
    layer: str | None = None
    category: str | None = None
    score: float
    fact_weight: float | None = None
    product_meta: dict[str, Any] | None = None


class UserSearchOut(BaseModel):
    query: str
    semantic: bool
    items: list[UserSearchItemOut]


@router.get("/search", response_model=DataResponse[UserSearchOut], summary="用户侧全局分层检索")
async def user_search(
    session: Annotated[AsyncSession, Depends(get_session)],
    q: Annotated[str, Query(min_length=1, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=20)] = 10,
    person_id: Annotated[int | None, Query(ge=1)] = None,
    source_types: Annotated[list[str] | None, Query()] = None,
    layers: Annotated[list[str] | None, Query()] = None,
    categories: Annotated[list[str] | None, Query()] = None,
    exclude_categories: Annotated[list[str] | None, Query()] = None,
    include_products: Annotated[bool, Query()] = True,
) -> dict[str, Any]:
    """统一检索事实、原文、综述与自有在售产品，返回人名与原图/事实溯源锚点。"""
    items = await rag_service.search_for_user(
        session,
        q,
        limit=limit,
        person_id=person_id,
        source_types=source_types,
        layers=layers,
        categories=categories,
        exclude_categories=exclude_categories,
        include_products=include_products,
    )
    return ok(
        UserSearchOut(
            query=q,
            semantic=embedding_service.available(),
            items=[UserSearchItemOut(**item) for item in items],
        )
    )
