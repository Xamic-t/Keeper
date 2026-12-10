"""重建检索索引（幂等）：把已确认事实、已投喂材料、人物综述切片并补齐向量。

什么时候要跑：
  · 刚配好 `DASHSCOPE_API_KEY`——把已有 `embedding IS NULL` 的切片原位补齐向量
  · 换了切片规则 / 换了向量模型
  · 怀疑索引落后于数据

用法：
    cd backend && uv run python scripts/reindex.py --dry-run        # 仅预览不写库
    cd backend && uv run python scripts/reindex.py                  # 全库幂等回填
    cd backend && uv run python scripts/reindex.py --user 10805     # 指定账号
    cd backend && uv run python scripts/reindex.py --person 42      # 指定联系人
    cd backend && uv run python scripts/reindex.py --force          # 无 key 时仅补纯文本切片

为什么要按用户逐个走 `scoped_session(user_id)`：
  RLS 按 `app.user_id` 隔离，不绕开隔离、且复用业务代码同一条入口（§15.2 / D-22）。
  `rag.index_source` 自身已幂等：内容未变且已有向量会自动跳过，绝不清空已有向量。
"""

import argparse
import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.db import SessionLocal, scoped_session  # noqa: E402
from app.models.fact import Fact  # noqa: E402
from app.models.input import RawInput  # noqa: E402
from app.models.person import Person  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services import embedding, rag  # noqa: E402


@dataclass(slots=True)
class ReindexStats:
    facts: int = 0
    raw_inputs: int = 0
    summaries: int = 0
    chunks: int = 0


async def _reindex_user(
    user_id: int, *, person_id: int | None = None, dry_run: bool = False
) -> ReindexStats:
    """幂等重建单个用户的三条入库链路索引。"""
    stats = ReindexStats()
    async with scoped_session(user_id) as session:
        fact_stmt = select(Fact).where(Fact.status == "confirmed").order_by(Fact.id)
        if person_id is not None:
            fact_stmt = fact_stmt.where(Fact.person_id == person_id)
        facts = list((await session.execute(fact_stmt)).scalars().all())

        input_stmt = select(RawInput).where(RawInput.status == "done").order_by(RawInput.id)
        if person_id is not None:
            input_stmt = input_stmt.where(RawInput.person_id == person_id)
        inputs = list((await session.execute(input_stmt)).scalars().all())

        person_stmt = (
            select(Person)
            .where(Person.status == "confirmed", Person.summary.is_not(None))
            .order_by(Person.id)
        )
        if person_id is not None:
            person_stmt = person_stmt.where(Person.id == person_id)
        persons = [
            p
            for p in (await session.execute(person_stmt)).scalars().all()
            if (p.summary or "").strip()
        ]

        stats.facts = len(facts)
        stats.raw_inputs = len(inputs)
        stats.summaries = len(persons)
        if dry_run:
            return stats

        for fact in facts:
            stats.chunks += await rag.index_fact(session, fact)
        for item in inputs:
            stats.chunks += await rag.index_raw_input(session, item)
        for person in persons:
            stats.chunks += await rag.index_summary(session, person)
    return stats


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="幂等重建 RAG 检索索引（支持 --person / --dry-run）"
    )
    parser.add_argument("--user", type=int, default=None, help="只重建某个 user_id")
    parser.add_argument("--person", type=int, default=None, help="只重建某个 person_id")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只统计待索引的事实 / 材料 / 综述数量，不写库、不调外部向量模型",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="未配向量模型时仍补齐纯文本切片（已有向量且原文未变的切片不会被清空）",
    )
    args = parser.parse_args()

    async with SessionLocal() as probe:
        statement = select(User.id, User.username).order_by(User.id)
        if args.user is not None:
            statement = statement.where(User.id == args.user)
        users = (await probe.execute(statement)).all()

    if not users:
        print("没有匹配的账号")
        return

    if not args.dry_run and not embedding.available() and not args.force:
        print("向量模型未配置（RAG_ENABLED=false 或未填 DASHSCOPE_API_KEY）。")
        print(
            "未配向量时重写变化切片可能导致已有向量不可逆丢失；"
            "请先配好 key 再跑，或加 --force / --dry-run。"
        )
        return

    if args.dry_run:
        mode = "DRY-RUN（仅预览，不写库）"
    elif embedding.available():
        mode = "已配置向量模型（幂等补齐）"
    else:
        mode = "未配置向量模型（--force 补文本切片）"
    print(f"模式：{mode}")
    total = ReindexStats()
    for user_id, username in users:
        if args.person is None and not args.dry_run:
            raw_stats = await _reindex_user(user_id)
        else:
            raw_stats = await _reindex_user(user_id, person_id=args.person, dry_run=args.dry_run)
        if isinstance(raw_stats, tuple):
            stats = ReindexStats(facts=raw_stats[0], raw_inputs=raw_stats[1])
        else:
            stats = raw_stats
        if args.person is not None and not (stats.facts or stats.raw_inputs or stats.summaries):
            continue
        total.facts += stats.facts
        total.raw_inputs += stats.raw_inputs
        total.summaries += stats.summaries
        total.chunks += stats.chunks
        suffix = "" if args.dry_run else f" → 有效切片 {stats.chunks}"
        print(
            f"  {username}(id={user_id})：{stats.facts} 条事实 / "
            f"{stats.raw_inputs} 份材料 / {stats.summaries} 份综述{suffix}"
        )
    print(
        f"合计：{total.facts} 条事实 / {total.raw_inputs} 份材料 / {total.summaries} 份综述"
        + ("" if args.dry_run else f" / 有效切片 {total.chunks}")
    )


if __name__ == "__main__":
    asyncio.run(main())
