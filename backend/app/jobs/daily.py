"""每日任务：扫事件 → 生成提醒 → 推送；顺便刷新事实权重。

两种跑法：
  1. 常驻：`python -m app.jobs.daily --serve`（APScheduler，每天 08:00 跑）
  2. 手动：`python -m app.jobs.daily`（跑一次就退出，方便验证）

幂等靠数据库唯一约束 (event_id, remind_on, level)，重跑不会重复发。
"""

import argparse
import asyncio
import logging
from datetime import date, timedelta

from sqlalchemy import select

from app.core.clock import local_today
from app.db import SessionLocal, scoped_session
from app.jobs import catalog_reindex, memory_consolidation
from app.models.user import User
from app.services import data_hub as data_hub_service
from app.services import job_queue, profile, reminder
from app.services import notify as notify_service
from app.services import temperature as temperature_service
from app.services import todo as todo_service
from app.services import trash_sample as trash_sample_service

logger = logging.getLogger(__name__)


async def run_once(today: date | None = None) -> reminder.ScanResult:
    """跑一轮：按用户逐个刷新权重 → 扫事件 → 写提醒 → 发送。

    必须按用户逐个开 session：每张业务表都开了 RLS，
    一个不带 rls_user_id 的 session 查 persons 会直接抛 UndefinedObject。
    users 表没开 RLS，所以先用系统 session 取活跃用户列表。
    """
    reference = today or local_today()
    result = reminder.ScanResult()

    # ① users 表没开 RLS，用无变量的系统 session 取活跃用户
    async with SessionLocal() as probe:
        user_ids = list(
            (await probe.execute(select(User.id).where(User.is_active.is_(True)))).scalars().all()
        )

    # ② 每个用户单独一个 session，各自带自己的 RLS 变量
    for user_id in user_ids:
        # D-23：单个用户抛异常不能连累其余用户。调度器当天不会补跑，
        # 第 3 个用户炸了 = 后面 N-1 个用户当天既不刷新权重也不发提醒。
        try:
            async with scoped_session(user_id) as session:
                updated = await profile.refresh_weights(session)
                partial = await reminder.run_daily(session, reference)
                # v3.8（docs/50 E2/E3）：待办提醒按计划表推，幂等靠唯一约束
                todo_sent, todo_pending = await todo_service.send_due_reminders(
                    session, reference
                )
                # v3.9（ARCHITECTURE §23.12）：每天给每个人算一条温度快照（同日重跑是覆盖）
                await temperature_service.snapshot_all(session, user_id, reference)
                # v1.1.7：物理清理超过 30 天保留期的软删除回收站记录（带子表 CASCADE 防护）
                try:
                    await trash_sample_service.purge_expired_trash(session)
                except Exception as purge_exc:  # noqa: BLE001 - 回收站清理异常不阻断每日提醒
                    await session.rollback()
                    logger.warning(
                        "daily trash purge failed user=%s error=%s",
                        user_id,
                        type(purge_exc).__name__,
                    )
                # v1.1.8：早间任务顺带冲刷已离开勿扰窗口的暂存推送
                dnd_sent = await notify_service.flush_deferred(session, user_id)
        except Exception as exc:  # noqa: BLE001 - 定时任务必须隔离单用户故障
            # 只记异常类型：异常字符串可能带 SQL 参数（隐私红线 §14.3）
            logger.exception("daily failed for user=%s error=%s", user_id, type(exc).__name__)
            result.failed += 1
            continue
        result.created += partial.created
        result.sent += partial.sent + todo_sent + dnd_sent
        result.failed += partial.failed + todo_pending
        logger.info(
            "daily for user=%s weights_updated=%s created=%s sent=%s failed=%s "
            "todo_sent=%s todo_pending=%s",
            user_id,
            updated,
            partial.created,
            partial.sent,
            partial.failed,
            todo_sent,
            todo_pending,
        )

    logger.info(
        "daily job done date=%s users=%s created=%s sent=%s failed=%s",
        reference,
        len(user_ids),
        result.created,
        result.sent,
        result.failed,
    )
    # v1.1.0 数据中台：同时回刷昨日（覆盖前日 08:00–24:00 增量）与今日 + 30d TTL 清理（独立容错）
    try:
        await data_hub_service.rollup_daily_telemetry(reference - timedelta(days=1))
        await data_hub_service.rollup_daily_telemetry(reference)
        await data_hub_service.purge_expired_telemetry_and_bad_cases()
    except Exception as exc:  # noqa: BLE001
        logger.warning("daily telemetry rollup/purge failed error=%s", type(exc).__name__)
    return result


async def flush_dnd_deferred() -> int:
    """扫描持久化勿扰队列，按租户开 RLS 会话冲刷已离开静默窗的待发推送。"""
    user_ids = notify_service.list_deferred_user_ids()
    if not user_ids:
        return 0
    total_sent = 0
    for user_id in user_ids:
        try:
            async with scoped_session(user_id) as session:
                total_sent += await notify_service.flush_deferred(session, user_id)
        except Exception as exc:  # noqa: BLE001 - 单用户故障隔离
            logger.warning("dnd flush failed user_id=%s error=%s", user_id, type(exc).__name__)
    if total_sent:
        logger.info("dnd deferred flush sent=%s users=%s", total_sent, len(user_ids))
    return total_sent


def _serve() -> None:
    """常驻模式：每天 08:00 跑一次；每 30s 跑队列 worker；每 5 分钟冲刷勿扰待发队列。"""
    from apscheduler.schedulers.blocking import BlockingScheduler

    from app.core.clock import BUSINESS_TZ

    # 业务时区只有一个事实源：core.clock.BUSINESS_TZ（产品是单区域）
    scheduler = BlockingScheduler(timezone=BUSINESS_TZ)
    scheduler.add_job(
        lambda: asyncio.run(run_once()),
        "cron",
        hour=8,
        minute=0,
        id="keeper-daily",
    )
    scheduler.add_job(
        lambda: asyncio.run(job_queue.run_worker_tick()),
        "interval",
        seconds=30,
        id="keeper-job-queue",
        max_instances=1,
    )
    scheduler.add_job(
        lambda: asyncio.run(memory_consolidation.run_once()),
        "cron",
        hour=3,
        minute=0,
        id="keeper-memory-consolidation",
        max_instances=1,
    )
    scheduler.add_job(
        lambda: asyncio.run(catalog_reindex.run_once()),
        "cron",
        hour=3,
        minute=30,
        id="keeper-catalog-reindex",
        max_instances=1,
    )
    scheduler.add_job(
        lambda: asyncio.run(flush_dnd_deferred()),
        "interval",
        minutes=5,
        id="keeper-dnd-flush",
        max_instances=1,
    )
    logger.info(
        "daily scheduler started (03:00 memory consolidation + 03:30 catalog reindex + "
        "08:00 Asia/Shanghai daily + 30s job queue worker + 5m dnd flush)"
    )
    scheduler.start()


def main() -> None:
    parser = argparse.ArgumentParser(description="Keeper 每日任务")
    parser.add_argument("--serve", action="store_true", help="常驻，按 cron 跑")
    args = parser.parse_args()

    # 走项目统一的 JSON 日志配置，和 app 容器格式一致，grep 排查时两边对得上
    from app.core.logging import setup_logging

    setup_logging()
    if args.serve:
        _serve()
        return

    result = asyncio.run(run_once())
    logger.info(
        "daily done created=%s sent=%s failed=%s", result.created, result.sent, result.failed
    )


if __name__ == "__main__":
    main()
