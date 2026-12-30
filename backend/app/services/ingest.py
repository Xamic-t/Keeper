"""投喂：接收截图 / 一句话，去重落库，排队等抽取。

对应文档：specs/03-ingest.md

三条规则：
  ① 上传**立即返回**，抽取在后台跑（用户下播后要批量传 10 张，不能等）
  ② 同一张图传两次要拦住（sha256 + UNIQUE(user_id, file_hash)）
  ③ 原图可能被删（用户关"保留原图"开关），所以抽取要能从 ocr_text 走
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.clock import BUSINESS_TZ, local_today
from app.core.errors import AppError, ErrorCode
from app.db import get_bg_semaphore
from app.models.event import Event
from app.models.fact import Fact
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.models.log import ExtractionLog
from app.models.person import Person
from app.models.vector import VectorChunk
from app.services import extract, storage
from app.services import person as person_service
from app.services import quota as quota_service

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class UploadItem:
    """一张待处理的图。api 层负责把 UploadFile 读成 bytes。"""

    filename: str
    content: bytes
    suffix: str


@dataclass(slots=True)
class IngestResult:
    """单张图的处理结果。"""

    filename: str
    raw_input_id: int | None
    status: str
    duplicate: bool = False
    existing_id: int | None = None
    error: str | None = None


def validate_image_count(count: int) -> None:
    """一次投喂的图片数量校验。"""
    if count == 0:
        raise AppError(ErrorCode.VALIDATION_ERROR, "至少要传一张图", status_code=400)
    if count > settings.max_upload_count:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"一次最多 {settings.max_upload_count} 张",
            status_code=400,
        )


def build_upload_item(filename: str | None, content: bytes) -> UploadItem:
    """校验大小与真实格式，生成上传项。"""
    limit = settings.max_upload_mb * 1024 * 1024
    if len(content) > limit:
        raise AppError(
            ErrorCode.FILE_TOO_LARGE,
            f"单张不能超过 {settings.max_upload_mb}MB",
            status_code=413,
            detail={"max_mb": settings.max_upload_mb},
        )
    suffix = storage.sniff_image_suffix(content)
    if suffix is None:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "只支持 jpg / png / webp",
            status_code=400,
            detail={"filename": filename},
        )
    return UploadItem(filename=filename or "upload", content=content, suffix=suffix)


def build_audio_item(
    filename: str | None, content: bytes, duration_s: float | None = None
) -> UploadItem:
    """校验音频大小、时长与真实魔数，生成上传项（批次 5）。"""
    if not content:
        raise AppError(ErrorCode.VALIDATION_ERROR, "音频文件不能为空", status_code=400)
    limit = settings.max_audio_mb * 1024 * 1024
    if len(content) > limit:
        raise AppError(
            ErrorCode.FILE_TOO_LARGE,
            f"单条语音不能超过 {settings.max_audio_mb}MB",
            status_code=413,
            detail={"max_mb": settings.max_audio_mb},
        )
    if duration_s is not None and duration_s > settings.max_audio_seconds:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"单条语音不能超过 {settings.max_audio_seconds} 秒",
            status_code=400,
            detail={"max_seconds": settings.max_audio_seconds},
        )
    suffix = storage.sniff_audio_suffix(content, filename)
    if suffix is None:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "只支持 mp3 / wav / m4a / webm / ogg / flac 音频",
            status_code=400,
            detail={"filename": filename},
        )
    return UploadItem(filename=filename or f"audio.{suffix}", content=content, suffix=suffix)


async def _find_duplicate(session: AsyncSession, content_hash: str) -> RawInput | None:
    """查同用户下是否已有同一张图（RLS 自动限本用户）。"""
    stmt = select(RawInput).where(RawInput.file_hash == content_hash).limit(1)
    return (await session.execute(stmt)).scalar_one_or_none()


async def ingest_images(
    session: AsyncSession,
    user_id: int,
    items: list[UploadItem],
    person_id: int | None = None,
) -> list[IngestResult]:
    """批量接收截图。全部重复也是正常结果（200），不是错误。"""
    if person_id is not None and await session.get(Person, person_id) is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    results: list[IngestResult] = []
    # 已经落盘的文件路径。commit 失败时要把它们删掉——否则磁盘上留一堆
    # 没有任何 raw_inputs 行指向的截图，既占空间，也不符合"删就删干净"的承诺。
    written_paths: list[str] = []

    for item in items:
        content_hash = storage.compute_hash(item.content)
        duplicate = await _find_duplicate(session, content_hash)
        if duplicate is not None:
            results.append(
                IngestResult(
                    filename=item.filename,
                    raw_input_id=duplicate.id,
                    status=duplicate.status,
                    duplicate=True,
                    existing_id=duplicate.id,
                )
            )
            continue

        raw_input = RawInput(
            user_id=user_id,
            person_id=person_id,
            kind="screenshot",
            file_hash=content_hash,
            # 截断到列宽，中文文件名按字符数算足够宽松
            original_filename=(item.filename or "").strip()[:255] or None,
            status="pending",
        )
        session.add(raw_input)
        await session.flush()  # 拿 id 才能命名文件

        try:
            raw_input.file_path = storage.save_upload(
                user_id, raw_input.id or 0, item.content, item.suffix
            )
            written_paths.append(raw_input.file_path)
        except OSError as exc:
            # 单张存盘失败不影响其他张
            logger.warning("save upload failed user_id=%s error=%s", user_id, type(exc).__name__)
            raw_input.status = "failed"
            raw_input.error_msg = "文件写入失败"
            results.append(
                IngestResult(
                    filename=item.filename,
                    raw_input_id=raw_input.id,
                    status="failed",
                    error="文件写入失败",
                )
            )
            continue

        results.append(
            IngestResult(
                filename=item.filename,
                raw_input_id=raw_input.id,
                status=raw_input.status,
            )
        )

    non_dup_count = sum(1 for item in results if not item.duplicate and item.status == "pending")
    try:
        if non_dup_count > 0:
            await quota_service.check_and_consume(
                session, user_id=user_id, kind="extract", amount=non_dup_count
            )
        await session.commit()
    except Exception:
        # commit 失败 = 这批 raw_inputs 一行都没进去，刚落盘的图全是孤儿。
        # 先回滚（连接可能处于失败事务里），再删文件，最后照常抛出去，
        # 让调用方看到真实错误，而不是"上传成功但库里查不到"。
        await session.rollback()
        for path in written_paths:
            storage.delete_file(path)
        logger.warning("ingest commit failed, cleaned %d orphan files", len(written_paths))
        raise
    return results


async def ingest_text(
    session: AsyncSession,
    user_id: int,
    text: str,
    person_id: int | None = None,
) -> RawInput:
    """存一句用户输入的话，等抽取。"""
    if person_id is not None and await session.get(Person, person_id) is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    await quota_service.check_and_consume(session, user_id=user_id, kind="extract", amount=1)

    raw_input = RawInput(
        user_id=user_id,
        person_id=person_id,
        kind="text",
        raw_text=text,
        status="pending",
    )
    session.add(raw_input)
    await session.commit()
    return raw_input


async def ingest_audio(
    session: AsyncSession,
    user_id: int,
    item: UploadItem,
    person_id: int | None = None,
    duration_s: float | None = None,
) -> IngestResult:
    """接收一条语音：sha256 去重、配额校验、落盘写 raw_inputs(kind='audio')，供后台转写并抽取。"""
    if person_id is not None and await session.get(Person, person_id) is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    content_hash = storage.compute_hash(item.content)
    duplicate = await _find_duplicate(session, content_hash)
    if duplicate is not None:
        return IngestResult(
            filename=item.filename,
            raw_input_id=duplicate.id,
            status=duplicate.status,
            duplicate=True,
            existing_id=duplicate.id,
        )

    await quota_service.check_and_consume(
        session,
        user_id=user_id,
        kind="asr",
        amount=1,
        audio_seconds=int(round(duration_s)) if duration_s else 30,
    )

    raw_input = RawInput(
        user_id=user_id,
        person_id=person_id,
        kind="audio",
        file_hash=content_hash,
        original_filename=(item.filename or "").strip()[:255] or None,
        status="pending",
    )
    session.add(raw_input)
    await session.flush()

    written_path: str | None = None
    try:
        written_path = storage.save_upload(user_id, raw_input.id or 0, item.content, item.suffix)
        raw_input.file_path = written_path
        await session.commit()
    except OSError as exc:
        await session.rollback()
        logger.warning("save audio failed user_id=%s error=%s", user_id, type(exc).__name__)
        raise AppError(ErrorCode.INTERNAL_ERROR, "音频写入失败", status_code=500) from exc
    except Exception:
        await session.rollback()
        if written_path:
            storage.delete_file(written_path)
        raise

    return IngestResult(
        filename=item.filename,
        raw_input_id=raw_input.id,
        status=raw_input.status,
    )


async def retry_raw_input(session: AsyncSession, raw_input_id: int) -> RawInput:
    """重试失败的材料：重置为 pending 并清空错误，供后台重新转写/抽取。"""
    raw_input = await get_raw_input(session, raw_input_id)
    if raw_input.status != "failed":
        raise AppError(
            ErrorCode.INVALID_STATE,
            "只有处理失败的材料才能重试",
            status_code=400,
        )
    raw_input.status = "pending"
    raw_input.denoise_status = "none"
    raw_input.error_msg = None
    session.add(raw_input)
    await session.commit()
    return raw_input


async def force_extract_raw_input(session: AsyncSession, raw_input_id: int) -> RawInput:
    """误判兜底（Batch M2）：重置材料状态，跳过一级降噪规则强制走 VLM 抽取。"""
    raw_input = await get_raw_input(session, raw_input_id)
    if raw_input.status == "processing":
        raise AppError(
            ErrorCode.INVALID_STATE,
            "这条材料正在处理中，请稍候",
            status_code=400,
        )
    raw_input.status = "pending"
    raw_input.denoise_status = "none"
    raw_input.error_msg = None
    session.add(raw_input)
    await session.commit()
    return raw_input


async def today_ingest_summary(session: AsyncSession) -> dict[str, int]:
    """今日投喂/降噪统计：{scanned, denoised, pending_created}（按业务时区当日）。"""
    today = local_today()
    start_utc = datetime.combine(today, time.min, tzinfo=BUSINESS_TZ).astimezone(UTC)
    end_utc = datetime.combine(
        today + timedelta(days=1), time.min, tzinfo=BUSINESS_TZ
    ).astimezone(UTC)

    rows = (
        await session.execute(
            select(RawInput.id, RawInput.denoise_status).where(
                RawInput.created_at >= start_utc,
                RawInput.created_at < end_utc,
            )
        )
    ).all()
    raw_ids = [row[0] for row in rows if row[0] is not None]
    scanned = len(raw_ids)
    denoised = sum(1 for _, ds in rows if ds in ("skipped_noise", "extracted_empty"))

    pending_created = 0
    if raw_ids:
        for model in (Fact, Event, Ledger):
            pending_created += int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(model)
                        .where(
                            model.source_type.in_(("screenshot", "text")),
                            model.source_id.in_(raw_ids),
                            model.status.in_(("pending", "confirmed")),
                        )
                    )
                ).scalar_one()
            )
    return {
        "scanned": scanned,
        "denoised": denoised,
        "pending_created": pending_created,
    }


def extraction_targets(results: list[IngestResult]) -> list[int]:
    """这批上传里，**需要排队抽取**的 raw_input_id（D-22②）。

    规则：存盘成功、不是重复、没有错误 —— 三条都满足才排队。
    原来这段判断写在 `api/ingest.py` 的循环里，属于业务规则写在路由层；
    下沉到这里之后，路由只负责把返回的 id 交给 BackgroundTasks。
    """
    return [
        item.raw_input_id
        for item in results
        if item.raw_input_id is not None and not item.duplicate and item.error is None
    ]


async def list_raw_inputs(session: AsyncSession, limit: int = 20) -> list[RawInput]:
    """最近投喂的材料，新的在前。投喂页用它显示处理状态。"""
    stmt = select(RawInput).order_by(RawInput.created_at.desc()).limit(limit)
    return list((await session.execute(stmt)).scalars().all())


async def get_raw_input(session: AsyncSession, raw_input_id: int) -> RawInput:
    """查处理状态。取不到（不存在或不是自己的）一律 404。"""
    raw_input = await session.get(RawInput, raw_input_id)
    if raw_input is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条材料", status_code=404)
    return raw_input


async def latest_extraction_meta_map(
    session: AsyncSession, raw_input_ids: list[int]
) -> dict[int, dict[str, object]]:
    """批量查最新一条 extraction_log 的自动落库回执（供前端轻量提示条与一键撤销）。"""
    ids = [rid for rid in raw_input_ids if rid]
    if not ids:
        return {}
    rows = (
        await session.execute(
            select(ExtractionLog)
            .where(ExtractionLog.raw_input_id.in_(ids))
            .order_by(ExtractionLog.raw_input_id, ExtractionLog.id.desc())
        )
    ).scalars().all()
    meta_map: dict[int, dict[str, object]] = {}
    for row in rows:
        rid = row.raw_input_id
        if rid is None or rid in meta_map:
            continue
        parsed = row.parsed_output if isinstance(row.parsed_output, dict) else {}
        applied_count = int(parsed.get("auto_applied_count") or 0)
        written_items = list(parsed.get("written_items") or [])
        summary = {
            "person_id": parsed.get("person_id"),
            "facts_count": int(parsed.get("facts_count") or 0),
            "events_count": int(parsed.get("events_count") or 0),
            "ledgers_count": int(parsed.get("ledgers_count") or 0),
            "persona_tags_count": int(parsed.get("persona_tags_count") or 0),
            "added_persona_tags": list(parsed.get("added_persona_tags") or []),
            "revoked": row.user_action == "revoke",
            "written_items": written_items,
        }
        meta_map[rid] = {
            "extraction_log_id": row.id,
            "auto_applied_count": applied_count,
            "applied_summary": summary,
            "written_items": written_items,
        }
    return meta_map


async def assign_person(
    session: AsyncSession, raw_input_id: int, user_id: int, person_id: int
) -> RawInput:
    """把归属待定的材料指给一个人：改材料 + 改它下面的对话片段。重抽由调用方触发。"""
    raw_input = await get_raw_input(session, raw_input_id)
    if await session.get(Person, person_id) is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    raw_input.person_id = person_id
    session.add(raw_input)
    await session.execute(
        update(ChatSegment)
        .where(ChatSegment.raw_input_id == raw_input_id)
        .values(person_id=person_id)
    )
    max_said_at = (
        await session.execute(
            select(func.max(ChatSegment.said_at)).where(ChatSegment.raw_input_id == raw_input_id)
        )
    ).scalar_one_or_none()
    await person_service.advance_last_interaction(
        session, person_id, max_said_at or raw_input.created_at
    )
    await session.commit()
    return raw_input


async def dismiss(session: AsyncSession, raw_input_id: int) -> RawInput:
    """把一条材料标成"忽略"。归属待定的材料以前只能干看着，没有任何处置手段。

    顺手把它下面的待确认事实一起驳回：用户的意思是"这条材料别管了"，
    留着几条没有归属的待确认事实只会一直堵在确认页。
    """
    raw_input = await get_raw_input(session, raw_input_id)
    if raw_input.status == "ignored":
        return raw_input

    raw_input.status = "ignored"
    raw_input.error_msg = None
    session.add(raw_input)

    await session.execute(
        update(Fact)
        .where(
            Fact.source_type.in_(("screenshot", "text")),
            Fact.source_id == raw_input_id,
            Fact.status == "pending",
        )
        .values(status="rejected")
    )
    # B-08：同步驳回同源 pending 事件/往来并清理该材料的检索切片，防止幽灵卡片与死索引残留
    await session.execute(
        update(Event)
        .where(
            Event.source_type.in_(("screenshot", "text")),
            Event.source_id == raw_input_id,
            Event.status == "pending",
        )
        .values(status="rejected")
    )
    await session.execute(
        update(Ledger)
        .where(
            Ledger.source_type.in_(("screenshot", "text")),
            Ledger.source_id == raw_input_id,
            Ledger.status == "pending",
        )
        .values(status="rejected")
    )
    await session.execute(
        delete(VectorChunk).where(
            VectorChunk.source_type == "raw_input",
            VectorChunk.source_id == raw_input_id,
        )
    )
    await session.commit()
    return raw_input


async def run_extraction(
    raw_input_id: int,
    user_id: int,
    forced_person_id: int | None = None,
    *,
    skip_denoise: bool = False,
) -> None:
    """后台任务入口。异常在里面全部吃掉，这里只做转调。

    `user_id` 要跟着走：后台任务自己开 session，RLS 变量得有人告诉它是谁的活。
    `forced_person_id`：归属待定被指定人后重抽，强制归属不再让模型猜。
    `skip_denoise`：强制重抽时绕过一级确定性降噪规则。
    """
    async with get_bg_semaphore():
        await extract.extract_from_raw_input(
            raw_input_id, user_id, forced_person_id, skip_denoise=skip_denoise
        )


async def run_extraction_batch(
    raw_input_ids: list[int],
    user_id: int,
    forced_person_id: int | None = None,
) -> None:
    """多图同批顺序串联抽取（v1.2）：将上一张识别出的归属与末尾 3 句传给下一张。"""
    prior: extract.PriorContext | None = None
    async with get_bg_semaphore():
        for raw_input_id in raw_input_ids:
            res = await extract.extract_from_raw_input(
                raw_input_id,
                user_id,
                forced_person_id,
                prior_context=prior,
            )
            if res.is_chat and (res.person_id is not None or res.detected_name or res.segments):
                prior = extract.PriorContext(
                    person_id=res.person_id if res.person_id is not None else (
                        prior.person_id if prior else None
                    ),
                    detected_name=res.detected_name or (prior.detected_name if prior else None),
                    last_segments=[
                        {"speaker": seg.speaker, "content": seg.content}
                        for seg in res.segments[-3:]
                    ],
                )
