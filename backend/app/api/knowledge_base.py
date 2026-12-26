"""Knowledge Base 2.0 路由：私有知识库文档管理与双路混合检索。

每个路由函数严格 <= 30 行，不直接碰数据库，写操作强制 CSRF。
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, UploadFile, status
from fastapi.responses import Response
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.models.knowledge_base import KnowledgeDoc
from app.services import knowledge_base as kb_service

router = APIRouter(tags=["knowledge-base"])

_VALID_DOC_TYPES: tuple[str, ...] = ("markdown", "txt", "csv", "pdf")
_MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MiB single file guard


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
    doc_type: Literal["markdown", "txt", "csv", "pdf"] | None = None
    person_id: int | None = Field(default=None, ge=1)
    max_snippet_chars: int = Field(default=220, ge=60, le=1000)


def _infer_doc_type(filename: str | None) -> str:
    lower = (filename or "").lower()
    if lower.endswith((".md", ".markdown")):
        return "markdown"
    if lower.endswith(".csv"):
        return "csv"
    if lower.endswith(".pdf"):
        return "pdf"
    if lower.endswith(".txt"):
        return "txt"
    return "markdown"


async def _parse_doc_create_request(request: Request) -> dict[str, Any]:
    """统一解析 JSON 正文或 multipart/form-data 文件上传。"""
    content_type = (request.headers.get("content-type") or "").lower()
    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        raw_file = form.get("file")
        raw_title = str(form.get("title") or "").strip()
        raw_type = str(form.get("doc_type") or "").strip().lower()
        raw_content = form.get("content")
        raw_bytes: bytes | None = None
        filename: str | None = str(form.get("source_filename") or "").strip() or None

        if isinstance(raw_file, UploadFile):
            filename = filename or raw_file.filename
            data = await raw_file.read(_MAX_UPLOAD_BYTES + 1)
            if len(data) > _MAX_UPLOAD_BYTES:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "单个知识库文件不能超过 20 MB",
                    status_code=400,
                )
            raw_bytes = data
        if not raw_title and filename:
            raw_title = filename.rsplit(".", 1)[0]
        if not raw_title:
            raise AppError(ErrorCode.VALIDATION_ERROR, "文档标题不能为空", status_code=400)
        doc_type = raw_type or _infer_doc_type(filename)
        if doc_type not in _VALID_DOC_TYPES:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"不支持的知识库文档类型：{doc_type}",
                status_code=400,
            )
        content_str = str(raw_content) if isinstance(raw_content, str) and raw_content else None
        if raw_bytes is None and not content_str:
            raise AppError(ErrorCode.VALIDATION_ERROR, "请上传文件或填写正文内容", status_code=400)
        return {
            "title": raw_title[:200],
            "content": content_str,
            "raw_bytes": raw_bytes,
            "doc_type": doc_type,
            "source_filename": filename,
        }

    try:
        body = await request.json()
        payload = KnowledgeDocCreateIn.model_validate(body)
    except (ValueError, ValidationError) as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "知识库文档参数格式不正确",
            status_code=400,
        ) from exc
    return {
        "title": payload.title,
        "content": payload.content,
        "raw_bytes": None,
        "doc_type": payload.doc_type,
        "source_filename": payload.source_filename,
    }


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
    request: Request,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    parsed = await _parse_doc_create_request(request)
    doc = await kb_service.create_knowledge_doc(session, user_id=user.id, **parsed)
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
        doc_type=payload.doc_type,
        person_id=payload.person_id,
        max_snippet_chars=payload.max_snippet_chars,
    )
    return ok(result)
