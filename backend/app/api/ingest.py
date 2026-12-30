"""投喂路由：上传截图 / 投喂一句话 / 查处理状态 / 取原图。

上传立即返回 202，抽取在 BackgroundTasks 里跑（specs/03-ingest.md 第 2 节）。
"""

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.services import chat_export_parser, job_queue
from app.services import ingest as ingest_service

router = APIRouter(tags=["ingest"])


class IngestItemOut(BaseModel):
    filename: str
    raw_input_id: int | None = None
    status: str
    duplicate: bool = False
    existing_id: int | None = None
    error: str | None = None


class IngestData(BaseModel):
    items: list[IngestItemOut]
    queued: int = Field(description="新排队等待抽取的条数")


class RawInputOut(BaseModel):
    id: int
    kind: str
    status: str
    denoise_status: str = "none"
    source_channel: str = "web"
    person_id: int | None = None
    # 上传时的原始文件名，前端优先显示它；老数据为空则显示投喂时间
    original_filename: str | None = None
    # 文本投喂或语音转写结果，供前端回看（批次 5）
    raw_text: str | None = None
    error_msg: str | None = None
    extraction_log_id: int | None = None
    auto_applied_count: int = 0
    applied_summary: dict[str, Any] | None = None
    written_items: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime
    processed_at: datetime | None = None


def _raw_input_out(row: Any, ext_meta: dict[str, Any] | None = None) -> RawInputOut:
    meta = ext_meta or {}
    return RawInputOut(
        id=row.id or 0,
        kind=row.kind,
        status=row.status,
        denoise_status=getattr(row, "denoise_status", "none") or "none",
        source_channel=getattr(row, "source_channel", "web") or "web",
        person_id=row.person_id,
        original_filename=row.original_filename,
        raw_text=row.raw_text,
        error_msg=row.error_msg,
        extraction_log_id=meta.get("extraction_log_id"),
        auto_applied_count=int(meta.get("auto_applied_count") or 0),
        applied_summary=meta.get("applied_summary"),
        written_items=list(meta.get("written_items") or []),
        created_at=row.created_at,
        processed_at=row.processed_at,
    )


class TextIngestIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    person_id: int | None = None


class AssignIn(BaseModel):
    person_id: int = Field(description="把这批材料指给这个人")


class ChatExportJsonIn(BaseModel):
    content: str = Field(min_length=1)
    person_id: int | None = Field(default=None, gt=0)
    self_names: list[str] | str | None = None
    filename: str | None = Field(default=None, max_length=255)
    source_format: str | None = Field(default=None, max_length=32)

    @field_validator("person_id", mode="before")
    @classmethod
    def _empty_person_id_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value


class ChatExportOut(BaseModel):
    raw_input_ids: list[int]
    chunk_count: int
    message_count: int
    speakers: list[str]
    extraction_ids: list[int]
    auto_written: int
    pending_confirmations: int
    status: str


class ChatExportResponse(BaseModel):
    data: ChatExportOut
    meta: dict[str, Any] = Field(default_factory=dict)


@dataclass(slots=True)
class _ParsedChatExportRequest:
    content: str | bytes
    filename: str | None
    source_format: str | None
    person_id: int | None
    self_names: list[str]


def _parse_optional_int(raw: Any, field_name: str) -> int | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        val = int(text)
    except ValueError as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"{field_name} 必须是整数",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc
    if val <= 0:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"{field_name} 必须是正整数",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    return val


_MAX_JSON_BODY_BYTES = chat_export_parser.MAX_EXPORT_BYTES + 65536


async def _read_bounded_json_body(request: Request, max_bytes: int) -> bytes:
    raw_len = request.headers.get("content-length")
    if raw_len is not None:
        try:
            if int(raw_len) > max_bytes:
                raise AppError(
                    ErrorCode.FILE_TOO_LARGE,
                    "聊天记录内容不能超过 5MB",
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail={"max_mb": 5},
                )
        except ValueError:
            pass

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise AppError(
                ErrorCode.FILE_TOO_LARGE,
                "聊天记录内容不能超过 5MB",
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail={"max_mb": 5},
            )
        chunks.append(chunk)
    return b"".join(chunks)


async def _parse_chat_export_request(request: Request) -> _ParsedChatExportRequest:
    content_type = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in content_type:
        form = await request.form()
        upload = form.get("file")
        filename: str | None = None
        content: str | bytes
        if upload is not None and hasattr(upload, "read"):
            raw_bytes = await upload.read(chat_export_parser.MAX_EXPORT_BYTES + 1)
            if len(raw_bytes) > chat_export_parser.MAX_EXPORT_BYTES:
                raise AppError(
                    ErrorCode.FILE_TOO_LARGE,
                    "聊天记录文件不能超过 5MB",
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail={"max_mb": 5},
                )
            content = raw_bytes
            filename = getattr(upload, "filename", None) or (
                str(form.get("filename")) if form.get("filename") else None
            )
        elif form.get("content") is not None:
            content = str(form.get("content"))
            filename = str(form.get("filename")) if form.get("filename") else None
        else:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "请上传聊天记录文件（file）或提供文本内容（content）",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        person_id = _parse_optional_int(form.get("person_id"), "person_id")
        self_names = chat_export_parser.parse_self_names(
            [str(v) for v in form.getlist("self_names")]
        )
        raw_fmt = form.get("source_format")
        source_format = str(raw_fmt).strip() if raw_fmt else None
        return _ParsedChatExportRequest(
            content=content,
            filename=filename,
            source_format=source_format,
            person_id=person_id,
            self_names=self_names,
        )

    raw_body = await _read_bounded_json_body(request, _MAX_JSON_BODY_BYTES)
    try:
        body = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "请求体必须是合法 JSON",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc
    if not isinstance(body, dict):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "请求体必须是 JSON 对象",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    try:
        parsed = ChatExportJsonIn.model_validate(body)
    except ValidationError as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "参数校验失败",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc
    return _ParsedChatExportRequest(
        content=parsed.content,
        filename=parsed.filename,
        source_format=parsed.source_format,
        person_id=parsed.person_id,
        self_names=chat_export_parser.parse_self_names(parsed.self_names),
    )


@router.post(
    "/ingest/image",
    response_model=DataResponse[IngestData],
    status_code=status.HTTP_202_ACCEPTED,
    summary="上传截图（1-10 张）",
    dependencies=[Depends(require_csrf)],
)
async def upload_images(
    background: BackgroundTasks,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    files: Annotated[list[UploadFile], File(description="jpg / png / webp，单张 ≤8MB")],
    person_id: Annotated[int | None, Form()] = None,
) -> dict[str, Any]:
    """存盘 + 去重 + 排队。返回每张的结果，不等抽取。"""
    ingest_service.validate_image_count(len(files))
    limit = settings.max_upload_mb * 1024 * 1024
    items = [
        ingest_service.build_upload_item(upload.filename, await upload.read(limit + 1))
        for upload in files
    ]

    results = await ingest_service.ingest_images(session, user.id, items, person_id)
    targets = ingest_service.extraction_targets(results)
    queued = await job_queue.enqueue_extraction_targets(
        session, user_id=user.id, targets=targets, forced_person_id=person_id
    )
    if queued:
        background.add_task(job_queue.drain_user_queue, user.id)

    return ok(
        IngestData(
            items=[IngestItemOut(**asdict(item)) for item in results],
            queued=queued,
        )
    )


@router.post(
    "/ingest/text",
    response_model=DataResponse[IngestData],
    status_code=status.HTTP_202_ACCEPTED,
    summary="一句话投喂",
    dependencies=[Depends(require_csrf)],
)
async def upload_text(
    payload: TextIngestIn,
    background: BackgroundTasks,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """文本投喂同样排队抽取，立刻返回。"""
    raw_input = await ingest_service.ingest_text(session, user.id, payload.text, payload.person_id)
    await job_queue.enqueue(
        session,
        user_id=user.id,
        kind="extract",
        payload={"raw_input_id": raw_input.id, "forced_person_id": payload.person_id},
        dedup_key=f"extract:{raw_input.id}",
    )
    background.add_task(job_queue.drain_user_queue, user.id)
    return ok(
        IngestData(
            items=[
                IngestItemOut(
                    filename="text",
                    raw_input_id=raw_input.id,
                    status=raw_input.status,
                )
            ],
            queued=1,
        )
    )


@router.post(
    "/ingest/audio",
    response_model=DataResponse[IngestData],
    status_code=status.HTTP_202_ACCEPTED,
    summary="语音投喂（≤3 分钟 / ≤10MB）",
    dependencies=[Depends(require_csrf)],
)
async def upload_audio(
    background: BackgroundTasks,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    file: Annotated[UploadFile, File(description="mp3 / wav / m4a / webm / ogg / flac，≤10MB")],
    person_id: Annotated[int | None, Form()] = None,
    duration_s: Annotated[float | None, Form()] = None,
) -> dict[str, Any]:
    """接收一条语音，去重存盘后异步转写并复用 text 抽取链路（批次 5）。"""
    limit = settings.max_audio_mb * 1024 * 1024
    item = ingest_service.build_audio_item(file.filename, await file.read(limit + 1), duration_s)
    result = await ingest_service.ingest_audio(session, user.id, item, person_id, duration_s)
    targets = ingest_service.extraction_targets([result])
    for raw_input_id in targets:
        await job_queue.enqueue(
            session,
            user_id=user.id,
            kind="extract",
            payload={"raw_input_id": raw_input_id, "forced_person_id": person_id},
            dedup_key=f"extract:{raw_input_id}",
        )
        background.add_task(job_queue.drain_user_queue, user.id)
    return ok(IngestData(items=[IngestItemOut(**asdict(result))], queued=len(targets)))


@router.post(
    "/ingest/chat-export",
    response_model=ChatExportResponse,
    summary="导入合法导出的聊天记录（JSON 或文件上传）",
    dependencies=[Depends(require_csrf)],
)
async def upload_chat_export(
    request: Request,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """接收 .txt/.json/.csv/.html 或微信多选复制文本，解析分块并走降噪抽取自动落库。"""
    parsed_req = await _parse_chat_export_request(request)
    res = await chat_export_parser.ingest_chat_export(
        session,
        user.id,
        content=parsed_req.content,
        filename=parsed_req.filename,
        source_format=parsed_req.source_format,
        person_id=parsed_req.person_id,
        self_names=parsed_req.self_names,
    )
    return ok(ChatExportOut(**asdict(res)), meta={})


class TodayIngestSummary(BaseModel):
    scanned: int = 0
    denoised: int = 0
    pending_created: int = 0


class RawInputsMeta(BaseModel):
    today_summary: TodayIngestSummary


class RawInputsResponse(BaseModel):
    data: list[RawInputOut]
    meta: RawInputsMeta


@router.get("/raw-inputs", response_model=RawInputsResponse, summary="最近投喂")
async def list_raw_inputs(
    session: Annotated[AsyncSession, Depends(get_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict[str, Any]:
    """投喂页用它显示每条材料的处理/降噪状态及今日统计摘要。"""
    rows = await ingest_service.list_raw_inputs(session, limit)
    meta_map = await ingest_service.latest_extraction_meta_map(
        session, [row.id for row in rows if row.id is not None]
    )
    summary = await ingest_service.today_ingest_summary(session)
    return ok(
        [_raw_input_out(row, meta_map.get(row.id or -1)) for row in rows],
        meta={"today_summary": summary},
    )


@router.get(
    "/raw-inputs/{raw_input_id}",
    response_model=DataResponse[RawInputOut],
    summary="查处理状态",
)
async def get_raw_input(
    raw_input_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """前端上传后轮询这个接口，看抽取成没成（语音含转写文本）。"""
    raw_input = await ingest_service.get_raw_input(session, raw_input_id)
    meta_map = await ingest_service.latest_extraction_meta_map(session, [raw_input_id])
    return ok(_raw_input_out(raw_input, meta_map.get(raw_input_id)))


@router.get("/raw-inputs/{raw_input_id}/file", summary="取原图")
async def get_raw_input_file(
    raw_input_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> FileResponse:
    """返回原图。用户关掉"保留原图"后文件已删，这里 404。"""
    raw_input = await ingest_service.get_raw_input(session, raw_input_id)
    if not raw_input.file_path or not Path(raw_input.file_path).exists():
        raise AppError(
            ErrorCode.NOT_FOUND, "原图已删除", status_code=status.HTTP_404_NOT_FOUND
        )
    return FileResponse(raw_input.file_path)


@router.post(
    "/raw-inputs/{raw_input_id}/dismiss",
    response_model=DataResponse[RawInputOut],
    summary="忽略这条材料",
    dependencies=[Depends(require_csrf)],
)
async def dismiss_raw_input(
    raw_input_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """标成 ignored，并把这条材料下待确认的事实一起驳回。

    用于"归属待定、我也不想管它"的材料：以前没有任何办法让它从列表里消失。
    """
    raw_input = await ingest_service.dismiss(session, raw_input_id)
    return ok(_raw_input_out(raw_input))


@router.post(
    "/raw-inputs/{raw_input_id}/retry",
    response_model=DataResponse[RawInputOut],
    status_code=status.HTTP_202_ACCEPTED,
    summary="重试失败的材料",
    dependencies=[Depends(require_csrf)],
)
async def retry_raw_input(
    raw_input_id: int,
    background: BackgroundTasks,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """失败的图片/语音/文本材料可重新排队抽取（已转写的语音不重跑 ASR）。"""
    raw_input = await ingest_service.retry_raw_input(session, raw_input_id)
    await job_queue.enqueue(
        session,
        user_id=user.id,
        kind="extract",
        payload={"raw_input_id": raw_input.id, "forced_person_id": raw_input.person_id},
        dedup_key=f"extract:{raw_input.id}",
    )
    background.add_task(job_queue.drain_user_queue, user.id)
    return ok(_raw_input_out(raw_input))


@router.post(
    "/raw-inputs/{raw_input_id}/force-extract",
    response_model=DataResponse[RawInputOut],
    status_code=status.HTTP_202_ACCEPTED,
    summary="强制重抽（跳过一级降噪）",
    dependencies=[Depends(require_csrf)],
)
async def force_extract_raw_input(
    raw_input_id: int,
    background: BackgroundTasks,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """误判兜底（Batch M2）：跳过一级降噪规则，强制走模型重新抽取。"""
    raw_input = await ingest_service.force_extract_raw_input(session, raw_input_id)
    await job_queue.enqueue(
        session,
        user_id=user.id,
        kind="extract",
        payload={
            "raw_input_id": raw_input.id,
            "forced_person_id": raw_input.person_id,
            "skip_denoise": True,
        },
        dedup_key=f"force_extract:{raw_input.id}",
    )
    background.add_task(job_queue.drain_user_queue, user.id)
    return ok(_raw_input_out(raw_input))


@router.post(
    "/raw-inputs/{raw_input_id}/assign",
    response_model=DataResponse[RawInputOut],
    status_code=status.HTTP_202_ACCEPTED,
    summary="归属待定材料指定人",
    dependencies=[Depends(require_csrf)],
)
async def assign_raw_input(
    raw_input_id: int,
    payload: AssignIn,
    background: BackgroundTasks,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """把 AI 判不出是谁的材料指给一个人，然后立刻重抽，事实才会真正落出来。"""
    raw_input = await ingest_service.assign_person(
        session, raw_input_id, user.id, payload.person_id
    )
    await job_queue.enqueue(
        session,
        user_id=user.id,
        kind="extract",
        payload={"raw_input_id": raw_input.id, "forced_person_id": payload.person_id},
        dedup_key=f"assign:{raw_input.id}:{payload.person_id}",
    )
    background.add_task(job_queue.drain_user_queue, user.id)
    return ok(_raw_input_out(raw_input))
