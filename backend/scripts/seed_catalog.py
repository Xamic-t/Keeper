"""幂等写入内置礼赠/生活方式知识库 `catalog_chunks`（Phase B，docs/63 §3.2）。

重要权限说明：
  `catalog_chunks` 是不含用户隐私的公共静态词典表，运行期 `keeper_app` 只有 SELECT 权限。
  因此本脚本使用 owner 连接串（`settings.database_url_migrate`）写入，
  严禁给 `keeper_app` 放开写权限。

用法：
    cd backend && uv run python scripts/seed_catalog.py --dry-run
    cd backend && uv run python scripts/seed_catalog.py
    cd backend && uv run python scripts/seed_catalog.py --force
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402
from app.services import embedding  # noqa: E402

CATALOG_PATH = Path(__file__).resolve().parents[1] / "data" / "gift_catalog.json"


def build_catalog_content(item: dict[str, Any]) -> str:
    """将单条知识卡 JSON 拼成可检索向量化文本。"""
    scene = "、".join(str(tag) for tag in item.get("scene_tags") or [])
    clues = str(item.get("affinity_clues") or "").strip()
    budget = str(item.get("budget_band") or "").strip()
    return f"{item['label']}｜{clues}｜场景：{scene}｜预算：{budget}"


def load_catalog_items(path: Path = CATALOG_PATH) -> list[dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("gift_catalog.json 必须是数组")
    seen_codes: set[str] = set()
    items: list[dict[str, Any]] = []
    for entry in raw:
        code = str(entry["code"]).strip()
        if not code or code in seen_codes:
            raise ValueError(f"重复或空 code: {code!r}")
        seen_codes.add(code)
        items.append(entry)
    return items


async def seed_catalog_session(
    session: AsyncSession,
    items: list[dict[str, Any]],
    *,
    force: bool = False,
) -> tuple[int, int, int]:
    """向 `catalog_chunks` 幂等写入/更新知识卡。返回 (新增数, 更新数, 跳过数)。"""
    existing_rows = (
        await session.execute(
            text("SELECT code, content, embedding IS NOT NULL AS has_vec FROM catalog_chunks")
        )
    ).mappings().all()
    existing_map = {str(r["code"]): (str(r["content"]), bool(r["has_vec"])) for r in existing_rows}

    to_embed: list[tuple[dict[str, Any], str, bool]] = []
    skipped = 0
    for item in items:
        code = str(item["code"])
        content = build_catalog_content(item)
        prev = existing_map.get(code)
        if prev is not None and not force and prev[0] == content and prev[1]:
            skipped += 1
            continue
        to_embed.append((item, content, prev is None))

    if not to_embed:
        return 0, 0, skipped

    vectors = await embedding.embed([content for _, content, _ in to_embed])
    inserted = 0
    updated = 0
    for idx, (item, content, is_new) in enumerate(to_embed):
        vec = vectors[idx] if vectors else None
        vec_literal = "[" + ",".join(f"{v:.8f}" for v in vec) + "]" if vec is not None else None
        meta_json = json.dumps(
            {
                "scene_tags": item.get("scene_tags") or [],
                "affinity_clues": item.get("affinity_clues") or "",
                "budget_band": item.get("budget_band") or "",
                "avoid_taboos": item.get("avoid_taboos") or [],
            },
            ensure_ascii=False,
        )
        await session.execute(
            text(
                """
                INSERT INTO catalog_chunks (code, label, content, meta, embedding, updated_at)
                VALUES (:code, :label, :content, CAST(:meta AS jsonb), CAST(:vec AS vector), now())
                ON CONFLICT (code) DO UPDATE SET
                    label = EXCLUDED.label,
                    content = EXCLUDED.content,
                    meta = EXCLUDED.meta,
                    embedding = COALESCE(EXCLUDED.embedding, catalog_chunks.embedding),
                    updated_at = now()
                """
            ),
            {
                "code": item["code"],
                "label": item["label"],
                "content": content,
                "meta": meta_json,
                "vec": vec_literal,
            },
        )
        if is_new:
            inserted += 1
        else:
            updated += 1

    await session.commit()
    return inserted, updated, skipped


async def main() -> None:
    parser = argparse.ArgumentParser(description="幂等写入礼赠/生活方式知识库 catalog_chunks")
    parser.add_argument("--dry-run", action="store_true", help="只预览条数与配置，不写库")
    parser.add_argument("--force", action="store_true", help="强制重新向量化并更新所有条目")
    args = parser.parse_args()

    items = load_catalog_items()
    print(f"读取知识卡：{len(items)} 条（{CATALOG_PATH}）")
    print(f"embedding.available: {embedding.available()}")
    if args.dry_run:
        return

    db_url = settings.database_url_migrate or settings.database_url
    assert db_url is not None
    engine = create_async_engine(db_url, pool_pre_ping=True)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with session_factory() as session:
            inserted, updated, skipped = await seed_catalog_session(
                session, items, force=args.force
            )
            total, with_vec = (
                await session.execute(
                    text("SELECT COUNT(*), COUNT(embedding) FROM catalog_chunks")
                )
            ).one()
            print(
                f"完成：新增 {inserted} / 更新 {updated} / 跳过 {skipped}；"
                f"库内合计 {total} 条（带向量 {with_vec} 条）"
            )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
