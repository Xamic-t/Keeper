"""助理对话路由：读历史 / 发一条 / 清空。

对应文档：`docs/07` 5.1「助理对话」、`docs/32-助理整合计划.md`

和 `/api/chat` 的区别（两个都保留，别混）：
  · `/api/chat`         —— 投喂对话框，规则路由，两个意图，不调大模型
  · `/api/conversation` —— 助理，多轮模型对话，能执行动作
"""

import json
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.services import assistant_stream, chat_intent, harness
from app.services import conversation as conversation_service
from app.services import ingest as ingest_service
from app.services import product_import as product_import_service
from app.services import quota as quota_service

router = APIRouter(prefix="/conversation", tags=["conversation"])


async def _read_upload(
    image: UploadFile | None,
    file: UploadFile | None = None,
) -> tuple[ingest_service.UploadItem | None, conversation_service.SpreadsheetUpload | None]:
    """读附件并按类型分流：图片走投喂校验，`.xlsx`/`.csv` 走产品表暂存。"""
    upload = file or image
    if upload is None:
        return None, None
    if chat_intent.is_spreadsheet_upload(upload.filename, upload.content_type):
        raw = await upload.read(product_import_service.MAX_IMPORT_BYTES + 1)
        return None, conversation_service.SpreadsheetUpload(upload.filename, raw)
    if image is not None or chat_intent.is_image_upload(upload.filename, upload.content_type):
        limit = settings.max_upload_mb * 1024 * 1024
        item = ingest_service.build_upload_item(upload.filename, await upload.read(limit + 1))
        return item, None
    raise AppError(
        ErrorCode.VALIDATION_ERROR,
        "目前仅支持图片（png / jpg / webp）或产品表格（.xlsx / .csv）",
        status_code=400,
    )


class MessageOut(BaseModel):
    id: int | None
    role: str
    content: str
    actions: list[dict[str, Any]] = []
    image_raw_input_id: int | None = None
    created_at: datetime


class ActionResultOut(BaseModel):
    type: str
    ok: bool
    summary: str
    ref_id: int | None = None
    reason: str | None = None
    meta: dict[str, Any] | None = None


class TurnOut(BaseModel):
    reply: str
    actions: list[ActionResultOut] = []
    user_message_id: int | None = None
    assistant_message_id: int | None = None
    raw_input_id: int | None = None
    intent: str | None = None
    extraction_log_id: int | None = None
    written_items: list[dict[str, Any]] = []


class ClearOut(BaseModel):
    deleted: int = Field(description="删掉的消息条数")


@router.get(
    "/messages",
    response_model=DataResponse[list[MessageOut]],
    summary="对话历史（最近 N 条，正序）",
)
async def list_messages(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    """刷新页面/换设备后接着聊。RLS 保证只拿到自己的。"""
    # 打开助理页就等于马上要说话：顺手预热 Harness 进程（26 秒冷启动挪到这里）
    harness.schedule_prewarm(user.id)
    rows = await conversation_service.load_history(session, limit=limit)
    return ok([MessageOut(**item) for item in rows])


def _turn_out(result: conversation_service.TurnResult) -> TurnOut:
    return TurnOut(
        reply=result.reply,
        actions=[ActionResultOut(**item) for item in result.actions],
        user_message_id=result.user_message_id,
        assistant_message_id=result.assistant_message_id,
        raw_input_id=result.raw_input_id,
        intent=result.intent,
        extraction_log_id=result.extraction_log_id,
        written_items=result.written_items,
    )


@router.post(
    "/messages",
    response_model=DataResponse[TurnOut],
    summary="发一条给助理（可附图或产品表格）",
    dependencies=[Depends(require_csrf)],
)
async def send_message(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    text: Annotated[str, Form(description="用户说的话，有图/表格时可空")] = "",
    image: Annotated[UploadFile | None, File(description="jpg / png / webp，≤8MB")] = None,
    file: Annotated[UploadFile | None, File(description="图片或 .xlsx / .csv 产品表格")] = None,
    reuse_message_id: Annotated[int | None, Form(description="重试时复用这条消息")] = None,
) -> dict[str, Any]:
    """经意图路由分流：产品表暂存 pending / 聊天投喂 / 模型问答与动作。"""
    img_item, sheet_item = await _read_upload(image, file)
    result = await conversation_service.run_turn(
        session,
        user.id,
        text=text,
        image=img_item,
        attachment=sheet_item,
        reuse_user_message_id=reuse_message_id,
    )
    return ok(_turn_out(result))


@router.delete(
    "/messages",
    response_model=DataResponse[ClearOut],
    summary="清空对话历史",
    dependencies=[Depends(require_csrf)],
)
async def clear_messages(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """只删自己的（RLS 保证）。不删已建出来的待办/事件。"""
    deleted = await conversation_service.clear_history(session)
    return ok(ClearOut(deleted=deleted))


# ── SSE：Harness 编排（2026-11-03 回归）────────────────────
#
# 编排在 services/assistant_stream.py；这里只做三件事：
# 校验入参、把 dict 事件变成 SSE 文本、声明响应头。


class TurnIn(BaseModel):
    """一轮对话的入参。图片仍走上面的 `/messages`（multipart），这里只管文字。"""

    text: str = Field(min_length=1, max_length=4000)


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _to_sse(
    user_id: int, text: str, quota_warning: str | None = None
) -> AsyncIterator[str]:
    if quota_warning:
        yield _sse({"type": "notice", "text": quota_warning})
    async for event in assistant_stream.stream_events(user_id, text):
        yield _sse(event)


@router.post(
    "/turn/stream",
    summary="发一条给助理（SSE 流式，Harness 编排；不可用时自动降级）",
    dependencies=[Depends(require_csrf)],
)
async def stream_turn(
    payload: TurnIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
) -> StreamingResponse:
    """事件类型：tool_call / tool_result / final / notice / done。超配额直接 429。"""
    qres = await quota_service.consume_in_scoped_session(user.id, kind="chat", amount=1)
    return StreamingResponse(
        _to_sse(user.id, payload.text.strip(), qres.warning),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
