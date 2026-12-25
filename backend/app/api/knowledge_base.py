"""Knowledge Base 2.0 路由：私有知识库文档管理与双路混合检索。

每个路由函数严格 <= 30 行，不直接碰数据库，写操作强制 CSRF。
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.models.knowledge_base import KnowledgeDoc
from app.services import knowledge_base as kb_service

router = APIRouter(tags=["knowledge-base"])


class KnowledgeDocOut(BaseModel):
    id: int
    title: str
    doc_type: str
    source_filename: str | None = None
    chunk_count: int
    byte_size: int
    status: str
    created_at: datetime
    updated_at: datetime


class KnowledgeDocCreateIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=500_000)
    doc_type: Literal["markdown", "txt", "csv", "pdf"] = "markdown"
    source_filename: str | None = Field(default=None, max_length=255)


class KnowledgeSearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=6, ge=1, le=20)
    doc_ids: list[int] | None = None
    person_id: int | None = Field(default=None, ge=1)
    max_snippet_chars: int = Field(default=220, ge=60, le=1000)


def _doc_out(doc: KnowledgeDoc) -> KnowledgeDocOut:
    return KnowledgeDocOut(
        id=doc.id or 0,
        title=doc.title,
        doc_type=doc.doc_type,
        source_filename=doc.source_filename,
        chunk_count=doc.chunk_count,
        byte_size=doc.byte_size,
        status=doc.status,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


@router.get(
    "/knowledge/docs",
    response_model=DataResponse[list[KnowledgeDocOut]],
    summary="列出私有知识库文档",
)
async def list_docs(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    docs = await kb_service.list_knowledge_docs(session)
    return ok([_doc_out(d) for d in docs])


@router.post(
    "/knowledge/docs",
    response_model=DataResponse[KnowledgeDocOut],
    status_code=status.HTTP_201_CREATED,
    summary="上传并切分私有知识库文档",
    dependencies=[Depends(require_csrf)],
)
async def create_doc(
    payload: KnowledgeDocCreateIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    doc = await kb_service.create_knowledge_doc(
        session,
        user_id=user.id,
        title=payload.title,
        content=payload.content,
        doc_type=payload.doc_type,
        source_filename=payload.source_filename,
    )
    return ok(_doc_out(doc))


@router.delete(
    "/knowledge/docs/{doc_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除私有知识库文档及切片",
    dependencies=[Depends(require_csrf)],
)
async def delete_doc(
    doc_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    await kb_service.delete_knowledge_doc(session, doc_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/knowledge/search",
    response_model=DataResponse[dict[str, Any]],
    summary="检索私有知识库（双路 RRF + 四道安全闸门）",
    dependencies=[Depends(require_csrf)],
)
async def search_docs(
    payload: KnowledgeSearchIn,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    result = await kb_service.search_knowledge(
        session,
        query=payload.query,
        limit=payload.limit,
        doc_ids=payload.doc_ids,
        person_id=payload.person_id,
        max_snippet_chars=payload.max_snippet_chars,
    )
    return ok(result)
