"""RAG 健康自检脚本（只读，不打印任何密钥）。

对应文档：docs/53 批次 3 / docs/56-RAG启用与验证.md

用法：
    cd backend && uv run python scripts/check_rag.py
    cd backend && uv run python scripts/check_rag.py --user 10805
"""

import argparse
import asyncio
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.config import settings  # noqa: E402
from app.db import SessionLocal, scoped_session  # noqa: E402
from app.models.user import User  # noqa: E402
from app.models.vector import VectorChunk  # noqa: E402
from app.services import embedding  # noqa: E402


async def _inspect(user_filter: int | None) -> None:
    key_filled = settings.embedding_api_key is not None
    vec_ready = embedding.available()

    print("=== RAG 自检报告（只读）===")
    print(f"RAG_ENABLED        : {settings.rag_enabled}")
    print(f"EMBEDDING_BASE_URL : {settings.embedding_base_url}")
    print(f"EMBEDDING_MODEL    : {settings.embedding_model} ({settings.embedding_dim} 维)")
    print(f"EMBEDDING_API_KEY  : {'已填' if key_filled else '未填'}")
    print(f"embedding.available: {vec_ready}")

    async with SessionLocal() as probe:
        stmt = select(User.id, User.username).order_by(User.id)
        if user_filter is not None:
            stmt = stmt.where(User.id == user_filter)
        users = (await probe.execute(stmt)).all()

    total_chunks = 0
    embedded_chunks = 0
    by_source: Counter[str] = Counter()

    for user_id, _username in users:
        async with scoped_session(user_id) as session:
            rows = (
                await session.execute(
                    select(VectorChunk.source_type, VectorChunk.embedding.is_not(None))
                )
            ).all()
            for source_type, has_embedding in rows:
                total_chunks += 1
                by_source[str(source_type)] += 1
                if has_embedding:
                    embedded_chunks += 1

    null_chunks = total_chunks - embedded_chunks
    if not settings.rag_enabled:
        status = "已关闭（RAG_ENABLED=false）"
    elif vec_ready and embedded_chunks > 0:
        status = (
            "已启用：向量 + 关键词混合检索"
            if null_chunks == 0
            else f"混合检索中（仍有 {null_chunks} 条切片待补向量）"
        )
    elif vec_ready:
        status = "向量 Key 已配，但切片尚未回填（带向量数 = 0）"
    else:
        status = "降级中（纯关键词检索，embedding 全为 NULL 或未配 Key）"

    print(f"当前检索模式       : {status}")
    print(f"切片总数           : {total_chunks}（带向量 {embedded_chunks} / 缺向量 {null_chunks}）")
    if by_source:
        detail = ", ".join(f"{k}={v}" for k, v in sorted(by_source.items()))
        print(f"来源分布           : {detail}")

    cmd = "cd backend && uv run python scripts/reindex.py && uv run python scripts/check_rag.py"
    if not key_filled:
        print("\n下一步（填完 .env 的 EMBEDDING_API_KEY 后一键启用）：")
        print(f"  {cmd}")
    elif null_chunks > 0 or (total_chunks == 0 and vec_ready):
        print("\n下一步（幂等回填向量）：")
        print(f"  {cmd}")


async def main() -> None:
    parser = argparse.ArgumentParser(description="RAG 只读自检")
    parser.add_argument("--user", type=int, default=None, help="只检查指定 user_id")
    args = parser.parse_args()
    await _inspect(args.user)


if __name__ == "__main__":
    asyncio.run(main())
