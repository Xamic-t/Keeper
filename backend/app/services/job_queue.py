"""PostgreSQL `SKIP LOCKED` 持久化后台任务队列（v1.0.4，specs/03-ingest.md）。

职责：
  1. 将抽取/多图串联/综述刷新/偏好推断持久化到 `background_jobs` 表（RLS 强制隔离）；
  2. 请求侧入队后通过 `drain_user_queue` 立即消费，保持本地与单进程秒级体感；
  3. 调度器 `scheduler` 每 30 秒执行 `run_worker_tick`，自动兜底重启丢失或崩溃卡死（>5 分钟）任务。
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal, scoped_session
from app.models.job import BackgroundJob
from app.models.user import User
from app.services import ingest as ingest_service
from app.services import preference_inference as pref_service
from app.services import profile as profile_service

logger = logging.getLogger(__name__)

STALE_LOCK_SECONDS = 300
RETRY_BACKOFF_BASE_SECONDS = 30
VALID_KINDS = frozenset({"extract", "extract_batch", "summary_refresh", "preference_refresh"})


async def enqueue(
    session: AsyncSession,
    *,
    user_id: int,
    kind: str,
    payload: dict[str, Any],
    dedup_key: str | None = None,
    max_attempts: int = 3,
    commit: bool = True,
) -> int | None:
    """幂等写入一条持久化后台任务；同用户下活跃 `dedup_key` 冲突时静默跳过并返回已有 ID。"""
    if kind not in VALID_KINDS:
        raise ValueError(f"unsupported job kind: {kind}")

    stmt = (
        insert(BackgroundJob)
        .values(
            user_id=user_id,
            kind=kind,
            payload=payload,
            dedup_key=dedup_key,
            status="pending",
            attempts=0,
            max_attempts=max(1, min(max_attempts, 10)),
            run_after=datetime.now(UTC),
        )
        .returning(BackgroundJob.id)
    )
    if dedup_key is not None:
        stmt = stmt.on_conflict_do_nothing(
            index_elements=["user_id", "dedup_key"],
            index_where=(
                BackgroundJob.dedup_key.is_not(None)
                & BackgroundJob.status.in_(("pending", "running"))
            ),
        )
    job_id = (await session.execute(stmt)).scalar_one_or_none()
    if commit:
        await session.commit()
    if job_id is not None:
        return int(job_id)

    if dedup_key is not None:
        existing_id = (
            await session.execute(
                select(BackgroundJob.id)
                .where(
                    BackgroundJob.dedup_key == dedup_key,
                    BackgroundJob.status.in_(("pending", "running")),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        return int(existing_id) if existing_id is not None else None
    return None


async def enqueue_extraction_targets(
    session: AsyncSession,
    *,
    user_id: int,
    targets: list[int],
    forced_person_id: int | None = None,
    commit: bool = True,
) -> int:
    """按待抽目标数量入队单条或批量抽取任务，返回入队覆盖的材料条数。"""
    if len(targets) > 1:
        await enqueue(
            session,
            user_id=user_id,
            kind="extract_batch",
            payload={"raw_input_ids": targets, "forced_person_id": forced_person_id},
            dedup_key=f"batch:{','.join(str(i) for i in targets)}",
            commit=commit,
        )
    elif len(targets) == 1:
        await enqueue(
            session,
            user_id=user_id,
            kind="extract",
            payload={"raw_input_id": targets[0], "forced_person_id": forced_person_id},
            dedup_key=f"extract:{targets[0]}",
            commit=commit,
        )
    return len(targets)


async def claim_next_for_user(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> BackgroundJob | None:
    """用 `FOR UPDATE SKIP LOCKED` 原子领取当前用户下一条到期或崩溃超时任务。"""
    ref = now or datetime.now(UTC)
    stale_before = ref - timedelta(seconds=STALE_LOCK_SECONDS)

    stmt = (
        select(BackgroundJob)
        .where(
            or_(
                and_(BackgroundJob.status == "pending", BackgroundJob.run_after <= ref),
                and_(
                    BackgroundJob.status == "running",
                    BackgroundJob.locked_at.is_not(None),
                    BackgroundJob.locked_at < stale_before,
                ),
            )
        )
        .order_by(BackgroundJob.run_after.asc(), BackgroundJob.id.asc())
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    job = (await session.execute(stmt)).scalar_one_or_none()
    if job is None:
        return None

    job.status = "running"
    job.locked_at = ref
    job.attempts = int(job.attempts or 0) + 1
    session.add(job)
    await session.commit()
    await session.refresh(job)
    return job


async def _dispatch(user_id: int, job: BackgroundJob) -> None:
    payload = job.payload if isinstance(job.payload, dict) else {}
    if job.kind == "extract":
        raw_id = int(payload["raw_input_id"])
        forced_pid = payload.get("forced_person_id")
        resolved_pid = int(forced_pid) if forced_pid is not None else None
        if payload.get("skip_denoise"):
            await ingest_service.run_extraction(
                raw_id,
                user_id,
                resolved_pid,
                skip_denoise=True,
            )
        else:
            await ingest_service.run_extraction(raw_id, user_id, resolved_pid)
        return

    if job.kind == "extract_batch":
        raw_ids = [int(x) for x in (payload.get("raw_input_ids") or [])]
        forced_pid = payload.get("forced_person_id")
        if raw_ids:
            await ingest_service.run_extraction_batch(
                raw_ids,
                user_id,
                int(forced_pid) if forced_pid is not None else None,
            )
        return

    if job.kind == "summary_refresh":
        person_id = int(payload["person_id"])
        async with scoped_session(user_id) as session:
            await profile_service.rewrite_summary(session, person_id)
        return

    if job.kind == "preference_refresh":
        person_id = int(payload["person_id"])
        async with scoped_session(user_id) as session:
            await pref_service.refresh_inferred_preferences(
                session, user_id, person_id, respect_cooldown=False
            )
        return

    raise ValueError(f"unknown job kind: {job.kind}")


async def _finish_job(
    user_id: int,
    job_id: int,
    *,
    ok: bool,
    error_name: str | None = None,
) -> None:
    now = datetime.now(UTC)
    async with scoped_session(user_id) as session:
        job = await session.get(BackgroundJob, job_id)
        if job is None:
            return
        if ok:
            job.status = "done"
            job.finished_at = now
            job.last_error = None
        elif int(job.attempts) >= int(job.max_attempts):
            job.status = "failed"
            job.finished_at = now
            job.last_error = (error_name or "Error")[:300]
        else:
            backoff = RETRY_BACKOFF_BASE_SECONDS * max(1, int(job.attempts))
            job.status = "pending"
            job.locked_at = None
            job.run_after = now + timedelta(seconds=backoff)
            job.last_error = (error_name or "Error")[:300]
        session.add(job)
        await session.commit()


async def drain_user_queue(user_id: int, *, max_jobs: int = 10) -> int:
    """连续领取并执行当前用户队列中的可执行任务，返回本轮消费条数。"""
    processed = 0
    for _ in range(max(1, max_jobs)):
        async with scoped_session(user_id) as session:
            job = await claim_next_for_user(session)
        if job is None or job.id is None:
            break
        try:
            await _dispatch(user_id, job)
        except Exception as exc:  # noqa: BLE001 — 任务失败只落库重试，不炸工作循环
            err_name = type(exc).__name__
            logger.warning(
                "background job failed job_id=%s kind=%s attempt=%s error=%s",
                job.id,
                job.kind,
                job.attempts,
                err_name,
            )
            await _finish_job(user_id, job.id, ok=False, error_name=err_name)
        else:
            await _finish_job(user_id, job.id, ok=True)
        processed += 1
    return processed


async def run_worker_tick(*, max_per_user: int = 5) -> int:
    """调度器周期巡检：按活跃用户逐个开 RLS session 消费积压或超时任务。"""
    async with SessionLocal() as probe:
        user_ids = list(
            (await probe.execute(select(User.id).where(User.is_active.is_(True)))).scalars().all()
        )

    total = 0
    for uid in user_ids:
        if uid is None:
            continue
        try:
            total += await drain_user_queue(int(uid), max_jobs=max_per_user)
        except Exception as exc:  # noqa: BLE001 — 单用户故障隔离
            logger.warning("worker tick failed user_id=%s error=%s", uid, type(exc).__name__)
    return total
