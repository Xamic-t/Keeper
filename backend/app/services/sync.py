"""Batch M5 服务：PC 同步设备配对、最小权限认证、白名单与单聊幂等同步网关。

对应文档：docs/67 §6.2–§6.3 / §6.5、specs/14-pc-sync.md

铁律：
  ① 绝不 import fastapi
  ② 业务查询绝不写 where user_id（RLS 自动隔离）
  ③ 绝不在日志中打印明文同步令牌、联系人姓名或聊天原文
"""

import hashlib
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.event import Event
from app.models.fact import Fact
from app.models.input import RawInput
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.relationship import Relationship
from app.models.sync_device import SyncDevice
from app.services import auth as auth_service
from app.services import chat_export_parser, job_queue, storage
from app.services import denoise as denoise_service
from app.services import extract as extract_service
from app.services import person as person_service
from app.services import quota as quota_service

logger = logging.getLogger(__name__)

ALLOWED_SCOPES = {"core_only", "all"}
ALLOWED_PLATFORMS = {"wechat", "wecom"}
MAX_BATCH_MESSAGES = 200
MAX_QUICK_FILE_BYTES = 10 * 1024 * 1024  # 10 MB
_SYNC_TOKEN_RE = re.compile(r"^ks_([1-9]\d{0,9})_([0-9a-f]{32,64})$")


@dataclass(slots=True)
class WhitelistItem:
    person_id: int
    nickname: str
    aliases: list[str]
    platform_ids: dict[str, str]
    circle: str


@dataclass(slots=True)
class WhitelistPayload:
    sync_scope: str
    auto_discover_new: bool
    items: list[WhitelistItem]


@dataclass(slots=True)
class SyncIngestResult:
    scanned: int
    duplicated: int
    denoised: int
    pending_created: int
    skipped: int
    raw_input_id: int | None = None


@dataclass(slots=True)
class QuickIngestResult:
    raw_input_id: int | None
    raw_input_ids: list[int]
    status: str
    message_count: int
    queued_targets: list[int]


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def parse_sync_token_user_id(raw_token: str | None) -> int | None:
    """从 `ks_<user_id>_<hex>` 令牌中解析目标 user_id；格式非法返回 None。"""
    if not raw_token:
        return None
    match = _SYNC_TOKEN_RE.match(raw_token.strip())
    if not match:
        return None
    return int(match.group(1))


async def authenticate_device(
    session: AsyncSession, user_id: int, raw_token: str
) -> SyncDevice:
    """在 RLS session 下校验账号活跃状态 + 令牌 SHA-256 哈希 + 未吊销。"""
    await auth_service.ensure_active(session, user_id)
    token_hash = _hash_token(raw_token.strip())
    device = (
        await session.execute(
            select(SyncDevice).where(
                SyncDevice.token_hash == token_hash,
                SyncDevice.revoked_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if device is None:
        raise AppError(
            ErrorCode.UNAUTHENTICATED,
            "同步令牌无效或已吊销",
            status_code=401,
        )
    return device


async def list_devices(session: AsyncSession) -> list[SyncDevice]:
    """列出当前用户全部同步设备（含已吊销记录供审计）。"""
    rows = (
        await session.execute(
            select(SyncDevice).order_by(SyncDevice.created_at.desc(), SyncDevice.id.desc())
        )
    ).scalars().all()
    return list(rows)


async def create_device(
    session: AsyncSession,
    user_id: int,
    *,
    name: str,
    sync_scope: str = "core_only",
    auto_discover_new: bool = False,
) -> tuple[SyncDevice, str]:
    """创建同步设备并返回 (SyncDevice, plaintext_token)；明文令牌仅返回一次不落库。"""
    cleaned_name = (name or "").strip()[:60]
    if not cleaned_name:
        raise AppError(ErrorCode.VALIDATION_ERROR, "设备名称不能为空", status_code=400)
    if sync_scope not in ALLOWED_SCOPES:
        raise AppError(
            ErrorCode.VALIDATION_ERROR, "同步范围只能是 core_only 或 all", status_code=400
        )

    plaintext = f"ks_{user_id}_{secrets.token_hex(24)}"
    device = SyncDevice(
        user_id=user_id,
        name=cleaned_name,
        token_prefix=plaintext[:16],
        token_hash=_hash_token(plaintext),
        sync_scope=sync_scope,
        auto_discover_new=bool(auto_discover_new),
    )
    session.add(device)
    await session.commit()
    await session.refresh(device)
    logger.info("sync device created device_id=%s scope=%s", device.id, device.sync_scope)
    return device, plaintext


async def revoke_device(session: AsyncSession, device_id: int) -> SyncDevice:
    """远程吊销同步设备（置 revoked_at=now()，幂等；越权返回 404）。"""
    device = await session.get(SyncDevice, device_id)
    if device is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这台同步设备", status_code=404)
    if device.revoked_at is None:
        device.revoked_at = datetime.now(UTC)
        session.add(device)
        await session.commit()
        await session.refresh(device)
        logger.info("sync device revoked device_id=%s", device.id)
    return device


async def get_whitelist(session: AsyncSession, device: SyncDevice) -> WhitelistPayload:
    """返回最小字段联系人同步白名单（零事实、零往来、零隐私详情）。"""
    stmt = (
        select(Person, Relationship.circle)
        .join(Relationship, Relationship.person_id == Person.id)
        .where(Person.status == "confirmed")
        .order_by(Person.id.asc())
    )
    if device.sync_scope == "core_only":
        stmt = stmt.where(Relationship.circle == "core")

    rows = (await session.execute(stmt)).all()
    items = [
        WhitelistItem(
            person_id=person.id or 0,
            nickname=person.nickname,
            aliases=[str(a) for a in (person.aliases or []) if str(a).strip()],
            platform_ids={
                str(k): str(v)
                for k, v in (person.platform_ids or {}).items()
                if str(k).strip() and str(v).strip()
            },
            circle=circle or "core",
        )
        for person, circle in rows
        if person.id is not None
    ]
    return WhitelistPayload(
        sync_scope=device.sync_scope,
        auto_discover_new=device.auto_discover_new,
        items=items,
    )


async def _match_person_and_circle(
    session: AsyncSession,
    *,
    platform: str,
    external_id: str | None,
    display_name: str | None,
) -> tuple[int | None, str | None]:
    """按 platform_ids[platform] → nickname → aliases 精确匹配已确认联系人，绝不乱猜。"""
    rows = (
        await session.execute(
            select(Person, Relationship.circle)
            .join(Relationship, Relationship.person_id == Person.id)
            .where(Person.status == "confirmed")
        )
    ).all()

    ext = (external_id or "").strip()
    if ext:
        for person, circle in rows:
            pids = person.platform_ids or {}
            if str(pids.get(platform) or "").strip() == ext and person.id is not None:
                return person.id, circle

    name = (display_name or "").strip().lower()
    if name:
        name_hits: list[tuple[int, str]] = []
        for person, circle in rows:
            if person.id is None:
                continue
            candidates = [person.nickname.strip().lower()] + [
                str(a).strip().lower() for a in (person.aliases or []) if str(a).strip()
            ]
            if name in candidates:
                name_hits.append((person.id, circle))
        if len(name_hits) == 1:
            return name_hits[0]
    return None, None


def _render_messages_text(messages: list[dict[str, Any]]) -> tuple[str, datetime | None]:
    """把标准化单聊消息拼成纯文本，并提取最晚有效发言时间。"""
    lines: list[str] = []
    latest_ts: datetime | None = None
    for msg in messages:
        content = str(msg.get("content") or "").strip()
        if not content:
            continue
        speaker = str(msg.get("speaker") or "").strip() or "对方"
        raw_ts = msg.get("said_at")
        parsed_ts: datetime | None = None
        if isinstance(raw_ts, datetime):
            parsed_ts = raw_ts.replace(tzinfo=UTC) if raw_ts.tzinfo is None else raw_ts
        elif isinstance(raw_ts, str) and raw_ts.strip():
            try:
                dt = datetime.fromisoformat(raw_ts.strip().replace("Z", "+00:00"))
                parsed_ts = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt
            except ValueError:
                parsed_ts = None
        if parsed_ts is not None and (latest_ts is None or parsed_ts > latest_ts):
            latest_ts = parsed_ts
        ts_prefix = f"[{parsed_ts.strftime('%H:%M')}] " if parsed_ts else ""
        lines.append(f"{ts_prefix}{speaker}: {content}")
    return "\n".join(lines), latest_ts


async def _update_device_stats(
    session: AsyncSession, device: SyncDevice, result: SyncIngestResult
) -> None:
    prev = dict(device.last_stats or {})
    device.last_sync_at = datetime.now(UTC)
    device.last_stats = {
        "scanned": int(prev.get("scanned", 0)) + result.scanned,
        "duplicated": int(prev.get("duplicated", 0)) + result.duplicated,
        "denoised": int(prev.get("denoised", 0)) + result.denoised,
        "pending_created": int(prev.get("pending_created", 0)) + result.pending_created,
        "skipped": int(prev.get("skipped", 0)) + result.skipped,
    }
    session.add(device)
    await session.commit()


async def ingest_sync_messages(
    session: AsyncSession,
    user_id: int,
    device: SyncDevice,
    *,
    platform: str,
    external_id: str | None,
    display_name: str | None,
    fingerprint: str,
    messages: list[dict[str, Any]],
) -> SyncIngestResult:
    """指纹幂等接收 PC 单聊批次 → 圈层过滤 → 推进互动时间 → 走 M2 两级降噪抽取。"""
    if platform not in ALLOWED_PLATFORMS:
        raise AppError(ErrorCode.VALIDATION_ERROR, "不支持的聊天平台", status_code=400)
    fp = (fingerprint or "").strip()[:64]
    if not fp:
        raise AppError(ErrorCode.VALIDATION_ERROR, "批次指纹 fingerprint 不能为空", status_code=400)
    if not messages or len(messages) > MAX_BATCH_MESSAGES:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"单批消息数量须在 1–{MAX_BATCH_MESSAGES} 条之间",
            status_code=400,
        )

    # 1. 指纹幂等防重（严格防重复记录与重复待确认卡片）
    existing = (
        await session.execute(
            select(RawInput.id).where(RawInput.sync_fingerprint == fp)
        )
    ).scalar_one_or_none()
    if existing is not None:
        res = SyncIngestResult(
            scanned=1, duplicated=1, denoised=0, pending_created=0, skipped=0, raw_input_id=existing
        )
        await _update_device_stats(session, device, res)
        return res

    rendered_text, latest_ts = _render_messages_text(messages)
    if not rendered_text:
        res = SyncIngestResult(scanned=1, duplicated=0, denoised=1, pending_created=0, skipped=0)
        await _update_device_stats(session, device, res)
        return res

    # 2. 联系人匹配与同步范围过滤（core_only / all + auto_discover_new）
    matched_pid, matched_circle = await _match_person_and_circle(
        session,
        platform=platform,
        external_id=external_id,
        display_name=display_name,
    )
    if device.sync_scope == "core_only":
        if matched_pid is None or matched_circle != "core":
            res = SyncIngestResult(
                scanned=1, duplicated=0, denoised=0, pending_created=0, skipped=1
            )
            await _update_device_stats(session, device, res)
            return res
    else:
        if matched_pid is None:
            if not device.auto_discover_new:
                res = SyncIngestResult(
                    scanned=1, duplicated=0, denoised=0, pending_created=0, skipped=1
                )
                await _update_device_stats(session, device, res)
                return res
            # 陌生人开启自动发现时，纯水话直接过滤不建档
            if denoise_service.should_skip_noise(rendered_text)[0]:
                res = SyncIngestResult(
                    scanned=1, duplicated=0, denoised=1, pending_created=0, skipped=0
                )
                await _update_device_stats(session, device, res)
                return res

    # 3. 落库 raw_inputs（并发撞指纹唯一约束视作幂等重复）
    raw_input = RawInput(
        user_id=user_id,
        person_id=matched_pid,
        kind="text",
        source_channel="pc_sync",
        raw_text=rendered_text[:8000],
        sync_fingerprint=fp,
        status="pending",
    )
    session.add(raw_input)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        res = SyncIngestResult(scanned=1, duplicated=1, denoised=0, pending_created=0, skipped=0)
        await _update_device_stats(session, device, res)
        return res
    await session.refresh(raw_input)
    assert raw_input.id is not None

    # 若已归属联系人，立即推进 last_interaction_at
    if matched_pid is not None:
        await person_service.advance_last_interaction(
            session, matched_pid, latest_ts or raw_input.created_at
        )
        await session.commit()

    # 4. 走 M2 两级降噪与抽取（内部独立事务提交，需 refresh 读最新 denoise_status）
    await extract_service.extract_from_raw_input(
        raw_input.id, user_id, forced_person_id=matched_pid
    )
    await session.refresh(raw_input)
    is_denoised = raw_input.denoise_status == "skipped_noise"
    pending_created = 0
    for model in (Fact, Event, Ledger):
        pending_created += int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(model)
                    .where(
                        model.source_type == "text",
                        model.source_id == raw_input.id,
                        model.status.in_(("pending", "confirmed")),
                    )
                )
            ).scalar_one()
        )

    res = SyncIngestResult(
        scanned=1,
        duplicated=0,
        denoised=1 if is_denoised else 0,
        pending_created=pending_created,
        skipped=0,
        raw_input_id=raw_input.id,
    )
    await _update_device_stats(session, device, res)
    logger.info(
        "sync batch ingested device_id=%s raw_input_id=%s person_id=%s denoised=%s pending=%s",
        device.id,
        raw_input.id,
        matched_pid,
        res.denoised,
        res.pending_created,
    )
    return res


async def ingest_quick(
    session: AsyncSession,
    user_id: int,
    device: SyncDevice,
    *,
    text: str | None = None,
    file_bytes: bytes | None = None,
    filename: str | None = None,
    person_id: int | None = None,
    self_names: list[str] | None = None,
    source: str | None = None,
) -> QuickIngestResult:
    """快捷同步投喂：支持桌面热键/剪贴板与 iOS 快捷指令发来的文本、聊记文件或截图（≤10MB）。"""
    if person_id is not None and await session.get(Person, person_id) is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    cleaned_text = (text or "").strip()
    has_text = bool(cleaned_text)
    has_file = file_bytes is not None and len(file_bytes) > 0
    if not has_text and not has_file:
        raise AppError(ErrorCode.VALIDATION_ERROR, "请提供文本内容或上传文件/截图", status_code=400)

    if file_bytes is not None and len(file_bytes) > MAX_QUICK_FILE_BYTES:
        raise AppError(
            ErrorCode.FILE_TOO_LARGE,
            "单次上传文件不能超过 10MB",
            status_code=413,
            detail={"max_mb": 10},
        )

    source_tag = re.sub(r"[^a-zA-Z0-9_-]", "", (source or "quick").strip())[:32] or "quick"
    image_suffix: str | None = None
    image_bytes: bytes | None = None
    text_chunks: list[chat_export_parser.ChatChunk] = []
    message_count = 0
    latest_ts: datetime | None = None

    if has_file and file_bytes is not None:
        sniffed = storage.sniff_image_suffix(file_bytes)
        if sniffed is not None:
            image_suffix = sniffed
            image_bytes = file_bytes
        else:
            parsed_file = chat_export_parser.parse_chat_export(
                file_bytes,
                filename=filename,
                self_names=self_names,
            )
            file_chunks = chat_export_parser.chunk_messages(parsed_file.messages)
            text_chunks.extend(file_chunks)
            message_count += len(parsed_file.messages)

    if has_text:
        parsed_text = chat_export_parser.parse_chat_export(
            cleaned_text,
            self_names=self_names,
        )
        t_chunks = chat_export_parser.chunk_messages(parsed_text.messages)
        text_chunks.extend(t_chunks)
        message_count += len(parsed_text.messages)

    for chunk in text_chunks:
        if chunk.latest_said_at is not None and (
            latest_ts is None or chunk.latest_said_at > latest_ts
        ):
            latest_ts = chunk.latest_said_at

    # 检查截图去重（RLS 自动限当前用户）
    duplicate_img: RawInput | None = None
    img_hash: str | None = None
    if image_bytes is not None:
        img_hash = storage.compute_hash(image_bytes)
        duplicate_img = (
            await session.execute(
                select(RawInput).where(RawInput.file_hash == img_hash).limit(1)
            )
        ).scalar_one_or_none()

    device_id = device.id
    prev_stats = dict(device.last_stats or {})
    text_base_name = (
        (filename if image_bytes is None else None) or f"quick-{source_tag}.txt"
    ).strip()[:220]

    raw_input_ids: list[int] = []
    queued_targets: list[int] = []
    overall_status = "pending"

    for attempt in range(2):
        raw_input_ids = []
        queued_targets = []
        written_paths: list[str] = []
        overall_status = "pending"
        new_item_count = len(text_chunks) + (
            1 if (image_bytes is not None and duplicate_img is None) else 0
        )

        try:
            if new_item_count > 0:
                await quota_service.check_and_consume(
                    session, user_id=user_id, kind="extract", amount=new_item_count
                )

            if image_bytes is not None and image_suffix is not None:
                if duplicate_img is not None and duplicate_img.id is not None:
                    raw_input_ids.append(duplicate_img.id)
                    if not text_chunks:
                        overall_status = duplicate_img.status
                else:
                    img_row = RawInput(
                        user_id=user_id,
                        person_id=person_id,
                        kind="screenshot",
                        source_channel="pc_sync",
                        file_hash=img_hash,
                        original_filename=(filename or f"{source_tag}.{image_suffix}").strip()[
                            :255
                        ]
                        or None,
                        status="pending",
                    )
                    session.add(img_row)
                    await session.flush()
                    assert img_row.id is not None
                    saved_path = storage.save_upload(user_id, img_row.id, image_bytes, image_suffix)
                    img_row.file_path = saved_path
                    written_paths.append(saved_path)
                    raw_input_ids.append(img_row.id)
                    queued_targets.append(img_row.id)

            for idx, chunk in enumerate(text_chunks, start=1):
                display_name = (
                    f"{text_base_name} ({idx}/{len(text_chunks)})"[:255]
                    if len(text_chunks) > 1
                    else text_base_name[:255]
                )
                txt_row = RawInput(
                    user_id=user_id,
                    person_id=person_id,
                    kind="text",
                    source_channel="pc_sync",
                    original_filename=display_name or None,
                    raw_text=chunk.text,
                    status="pending",
                )
                session.add(txt_row)
                await session.flush()
                assert txt_row.id is not None
                raw_input_ids.append(txt_row.id)
                queued_targets.append(txt_row.id)

            if person_id is not None and (latest_ts is not None or queued_targets):
                await person_service.advance_last_interaction(
                    session, person_id, latest_ts or datetime.now(UTC)
                )

            target_device = (
                await session.get(SyncDevice, device_id)
                if attempt > 0 and device_id is not None
                else device
            ) or device
            target_device.last_sync_at = datetime.now(UTC)
            target_device.last_stats = {
                "scanned": int(prev_stats.get("scanned", 0)) + max(1, len(raw_input_ids)),
                "duplicated": int(prev_stats.get("duplicated", 0))
                + (1 if duplicate_img is not None else 0),
                "denoised": int(prev_stats.get("denoised", 0)),
                "pending_created": int(prev_stats.get("pending_created", 0)),
                "skipped": int(prev_stats.get("skipped", 0)),
            }
            session.add(target_device)

            if queued_targets:
                await job_queue.enqueue_extraction_targets(
                    session,
                    user_id=user_id,
                    targets=queued_targets,
                    forced_person_id=person_id,
                    commit=False,
                )

            await session.commit()
            break
        except IntegrityError:
            await session.rollback()
            for path in written_paths:
                storage.delete_file(path)
            if attempt == 0 and img_hash is not None and duplicate_img is None:
                existing_img = (
                    await session.execute(
                        select(RawInput).where(RawInput.file_hash == img_hash).limit(1)
                    )
                ).scalar_one_or_none()
                if existing_img is not None:
                    duplicate_img = existing_img
                    continue
            raise
        except OSError as exc:
            await session.rollback()
            for path in written_paths:
                storage.delete_file(path)
            logger.warning(
                "sync quick save failed device_id=%s error=%s", device_id, type(exc).__name__
            )
            raise AppError(ErrorCode.INTERNAL_ERROR, "文件写入失败", status_code=500) from exc
        except Exception:
            await session.rollback()
            for path in written_paths:
                storage.delete_file(path)
            raise

    logger.info(
        "sync quick ingested device_id=%s person_id=%s raw_count=%d messages=%d queued=%d",
        device_id,
        person_id,
        len(raw_input_ids),
        message_count,
        len(queued_targets),
    )
    return QuickIngestResult(
        raw_input_id=raw_input_ids[0] if raw_input_ids else None,
        raw_input_ids=raw_input_ids,
        status=overall_status,
        message_count=message_count,
        queued_targets=queued_targets,
    )
