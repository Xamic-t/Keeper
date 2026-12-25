"""定时增量重索引任务：`catalog_chunks` 公共知识卡与用户自有产品缺失向量补齐（v1.1.5）。

安全约束：
  - `catalog_chunks` 是只读静态词典表（`keeper_app` 仅 SELECT），
    本任务仅在增量写入 `catalog_chunks` 时使用 `database_url_migrate`
    （owner 连接）并在 `finally` 释放；
  - 绝不全表清空（仅按 SHA-256 指纹检测新增/变更/缺向量的条目做增量 upsert）；
  - 用户自有产品缺失向量补齐严格按租户 `scoped_session(user_id)` 执行（RLS 安全）。

用法：
  cd backend && uv run python -m app.jobs.catalog_reindex
  cd backend && uv run python -m app.jobs.catalog_reindex --force --no-products
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.db import SessionLocal, scoped_session
from app.models.user import User
from app.services import rag

logger = logging.getLogger(__name__)


async def run_once(
    *,
    catalog_path: Path | None = None,
    force: bool = False,
    prune_removed: bool = False,
    reindex_user_products: bool = True,
) -> dict[str, Any]:
    """执行一轮 `catalog_chunks` + 用户产品增量重索引。"""
    catalog_stats: dict[str, int] = {
        "inserted": 0,
        "updated": 0,
        "backfilled": 0,
        "skipped": 0,
        "pruned": 0,
        "total": 0,
    }
    product_stats: dict[str, int] = {
        "users_scanned": 0,
        "users_failed": 0,
        "products_scanned": 0,
        "products_reindexed": 0,
    }

    db_url = settings.database_url_migrate or settings.database_url
    if db_url:
        engine = create_async_engine(db_url, pool_pre_ping=True)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        try:
            async with factory() as owner_session:
                catalog_stats = await rag.incremental_reindex_catalog_chunks(
                    owner_session,
                    catalog_path=catalog_path,
                    force=force,
                    prune_removed=prune_removed,
                )
        except Exception as exc:  # noqa: BLE001 - 权限或瞬时连接异常不拖垮调度器
            logger.warning("catalog incremental reindex failed error=%s", type(exc).__name__)
        finally:
            await engine.dispose()

    if reindex_user_products:
        async with SessionLocal() as probe:
            user_ids = list(
                (await probe.execute(select(User.id).where(User.is_active.is_(True))))
                .scalars()
                .all()
            )
        for user_id in user_ids:
            product_stats["users_scanned"] += 1
            try:
                async with scoped_session(user_id) as session:
                    partial = await rag.incremental_reindex_user_products(session)
            except Exception as exc:  # noqa: BLE001 - 单用户故障隔离
                logger.warning(
                    "user product incremental reindex failed user=%s error=%s",
                    user_id,
                    type(exc).__name__,
                )
                product_stats["users_failed"] += 1
                continue
            product_stats["products_scanned"] += partial["scanned"]
            product_stats["products_reindexed"] += partial["reindexed"]

    logger.info(
        "catalog reindex job done catalog=%s products=%s",
        catalog_stats,
        product_stats,
    )
    return {"catalog": catalog_stats, "products": product_stats}


def main() -> None:
    parser = argparse.ArgumentParser(description="Keeper catalog_chunks 与产品增量重索引任务")
    parser.add_argument("--force", action="store_true", help="强制刷新所有知识卡向量")
    parser.add_argument("--no-products", action="store_true", help="跳过用户自有产品缺失向量补齐")
    args = parser.parse_args()

    from app.core.logging import setup_logging

    setup_logging()
    summary = asyncio.run(
        run_once(force=args.force, reindex_user_products=not args.no_products)
    )
    logger.info("catalog reindex summary=%s", summary)


if __name__ == "__main__":
    main()
