"""事实与标签路由。

对应文档：specs/06-profile.md
"""

from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.models.fact import Fact, Tag
from app.models.input import RawInput
from app.services import confirm as confirm_service
from app.services import facts as facts_service
from app.services import profile as profile_service

router = APIRouter(tags=["facts"])


class FactOut(BaseModel):
    id: int
    person_id: int
    content: str
    category: str
    weight: float
    confidence: float
    evidence: str | None = None
    source_type: str = "manual"
    raw_input_id: int | None = None
    thumb_url: str | None = None
    raw_text: str | None = None
    status: str
    layer: str | None = None
    scene_role: str | None = None
    ends_at: date | None = None
    extraction_log_id: int | None = None
    captured_by: str | None = None
    captured_at: datetime | None = None
    last_confirmed_at: datetime | None = None
    created_at: datetime


class TagOut(BaseModel):
    id: int
    person_id: int
    key: str
    value: str
    confidence: float | None = None
    expires_at: datetime | None = None


class FactUpdateIn(BaseModel):
    content: str | None = Field(default=None, min_length=1, max_length=2000)
    category: (
        Literal["permanent", "taboo", "structure", "preference", "situation", "mood"] | None
    ) = None
    weight: float | None = Field(default=None, ge=0, le=1)
    layer: Literal["meta", "behavior", "attitude"] | None = None
    scene_role: (
        Literal["emotional_care", "busy_hold", "advice_seek", "social_opening", "none"] | None
    ) = None
    ends_at: date | None = None


class FactCreateIn(BaseModel):
    """手填一条事实（D-30 手填入口）。人填的可以直接 confirmed。"""

    content: str = Field(min_length=1, max_length=2000)
    category: Literal[
        "permanent", "taboo", "structure", "preference", "situation", "mood"
    ] = "preference"
    layer: Literal["meta", "behavior", "attitude"] | None = None


class SummaryOut(BaseModel):
    person_id: int
    summary: str
    stale: bool


def _fact_out(fact: Fact, raw_input: RawInput | None = None) -> FactOut:
    raw_id = fact.source_id if fact.source_type in ("screenshot", "text") else None
    has_image = (
        fact.source_type == "screenshot"
        and raw_id is not None
        and (raw_input is None or bool(raw_input.file_path))
    )
    raw_text: str | None = None
    if raw_input is not None and fact.source_type == "text":
        snippet = (raw_input.raw_text or raw_input.ocr_text or "").strip()
        raw_text = snippet[:400] if snippet else None
    return FactOut(
        id=fact.id or 0,
        person_id=fact.person_id,
        content=fact.content,
        category=fact.category,
        weight=fact.weight,
        confidence=fact.confidence,
        evidence=fact.evidence,
        source_type=fact.source_type,
        raw_input_id=raw_id,
        thumb_url=f"/api/raw-inputs/{raw_id}/file" if has_image else None,
        raw_text=raw_text,
        status=fact.status,
        layer=fact.layer,
        scene_role=fact.scene_role,
        ends_at=fact.ends_at,
        extraction_log_id=fact.extraction_log_id,
        captured_by=fact.captured_by,
        captured_at=fact.captured_at,
        last_confirmed_at=fact.last_confirmed_at,
        created_at=fact.created_at,
    )


def _tag_out(tag: Tag) -> TagOut:
    return TagOut(
        id=tag.id or 0,
        person_id=tag.person_id,
        key=tag.key,
        value=tag.value,
        confidence=tag.confidence,
        expires_at=tag.expires_at,
    )


@router.get(
    "/persons/{person_id}/facts",
    response_model=DataResponse[list[FactOut]],
    summary="某人的事实",
)
async def list_facts(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    include_pending: bool = False,
) -> dict[str, Any]:
    """档案页的事实列表。默认只给已确认的，并附带原图/原文溯源地址。"""
    facts = await profile_service.facts_of(session, person_id, include_pending=include_pending)
    raw_ids = {
        fact.source_id
        for fact in facts
        if fact.source_id is not None and fact.source_type in ("screenshot", "text")
    }
    raw_map = await facts_service.raw_inputs_by_id(session, raw_ids)
    return ok([_fact_out(fact, raw_map.get(fact.source_id or -1)) for fact in facts])


@router.post(
    "/persons/{person_id}/facts",
    response_model=DataResponse[FactOut],
    summary="手填一条事实",
    dependencies=[Depends(require_csrf)],
)
async def create_fact(
    person_id: int,
    payload: FactCreateIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """人自己填的：直接 confirmed，`captured_by='manual'`。

    与 AI 走的 `add_fact` 不同——那条只落 pending，人确认才生效（ARCHITECTURE 17）。
    """
    fact = await facts_service.create_manual_fact(
        session,
        user_id=user.id,
        person_id=person_id,
        content=payload.content,
        category=payload.category,
        layer=payload.layer,
    )
    return ok(_fact_out(fact))


@router.patch(
    "/facts/{fact_id}",
    response_model=DataResponse[FactOut],
    summary="改事实",
    dependencies=[Depends(require_csrf)],
)
async def update_fact(
    fact_id: int,
    payload: FactUpdateIn,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """改事实内容/类别/权重/分层/感知子角色/结束日，并写入纠偏审计。"""
    fact = await facts_service.update_fact(
        session,
        fact_id,
        content=payload.content,
        category=payload.category,
        weight=payload.weight,
        layer=payload.layer,
        scene_role=payload.scene_role,
        ends_at=payload.ends_at,
        ends_at_set="ends_at" in payload.model_fields_set,
    )
    return ok(_fact_out(fact))


@router.post(
    "/facts/{fact_id}/revoke",
    response_model=DataResponse[dict],
    summary="软撤销一条事实",
    dependencies=[Depends(require_csrf)],
)
async def revoke_fact(
    fact_id: int,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """将事实置为 revoked（默认从所有常规查询与检索排除），并记录 user_edits。"""
    res = await confirm_service.revoke_fact(session, fact_id, user.id)
    return ok({"fact_id": res.fact_id, "status": res.status, "cascaded": res.cascaded})


@router.delete(
    "/facts/{fact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删事实",
    dependencies=[Depends(require_csrf)],
)
async def delete_fact(
    fact_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    """删一条事实。确认过的事实删掉后档案会变薄。"""
    await facts_service.delete_fact(session, fact_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/tags", response_model=DataResponse[list[TagOut]], summary="全部标签")
async def list_tags(
    session: Annotated[AsyncSession, Depends(get_session)],
    key: str | None = None,
    person_id: int | None = None,
) -> dict[str, Any]:
    """标签列表，用于筛选（"谁喜欢茶"）。过期的标签不返回。"""
    tags = await facts_service.list_tags(session, key=key, person_id=person_id)
    return ok([_tag_out(tag) for tag in tags])


@router.post(
    "/persons/{person_id}/summary/rewrite",
    response_model=DataResponse[SummaryOut],
    summary="重写人物综述",
    dependencies=[Depends(require_csrf)],
)
async def rewrite_summary(
    person_id: int,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """调模型重写综述。失败时保留旧综述。"""
    summary, stale = await facts_service.rewrite_summary(session, person_id)
    return ok(SummaryOut(person_id=person_id, summary=summary, stale=stale))
