"""定时记忆清洗与归并任务（v1.1.5）。

按用户逐个通过 `scoped_session(user_id)` 开启 RLS 会话，隔离单用户故障（D-23）：
  - 语义与词面去重冗余事实
  - 半衰期衰减归并过期低价值短期记忆
  - 永不衰减/删除活跃禁忌、永久属性、手工录入及高风险已确认事实

用法：
  cd backend && uv run python -m app.jobs.memory_consolidation
  cd backend && uv run python -m app.jobs.memory_consolidation --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import date

from sqlalchemy import select

from app.core.clock import local_today
from app.db import SessionLocal, scoped_session
from app.models.user import User
from app.services import memory_cleanup

logger = logging.getLogger(__name__)


async def run_once(
    *,
    today: date | None = None,
    dry_run: bool = False,
) -> dict[str, int]:
    """逐租户执行一轮记忆去重与半衰期衰减归并。"""
    reference = today or local_today()
    totals: dict[str, int] = {
        "users_scanned": 0,
        "users_failed": 0,
        "persons_scanned": 0,
        "duplicates_merged": 0,
        "weights_decayed": 0,
        "stale_archived": 0,
        "protected_skipped": 0,
        "chunks_cleaned": 0,
    }

    async with SessionLocal() as probe:
        user_ids = list(
            (await probe.execute(select(User.id).where(User.is_active.is_(True)))).scalars().all()
        )

    for user_id in user_ids:
        totals["users_scanned"] += 1
        try:
            async with scoped_session(user_id) as session:
                report = await memory_cleanup.consolidate_user_memory(
                    session, today=reference, dry_run=dry_run
                )
        except Exception as exc:  # noqa: BLE001 - 单用户故障绝不连累其他用户
            logger.warning(
                "memory consolidation failed user=%s error=%s",
                user_id,
                type(exc).__name__,
            )
            totals["users_failed"] += 1
            continue

        totals["persons_scanned"] += report.persons_scanned
        totals["duplicates_merged"] += report.duplicates_merged
        totals["weights_decayed"] += report.weights_decayed
        totals["stale_archived"] += report.stale_archived
        totals["protected_skipped"] += report.protected_skipped
        totals["chunks_cleaned"] += report.chunks_cleaned

    logger.info(
        "memory consolidation job done date=%s users=%s merged=%s decayed=%s archived=%s failed=%s",
        reference,
        totals["users_scanned"],
        totals["duplicates_merged"],
        totals["weights_decayed"],
        totals["stale_archived"],
        totals["users_failed"],
    )
    return totals


def main() -> None:
    parser = argparse.ArgumentParser(description="Keeper 定时记忆清洗与归并任务")
    parser.add_argument("--dry-run", action="store_true", help="仅模拟统计，不写库")
    args = parser.parse_args()

    from app.core.logging import setup_logging

    setup_logging()
    summary = asyncio.run(run_once(dry_run=args.dry_run))
    logger.info("memory consolidation summary=%s", summary)


if __name__ == "__main__":
    main()
