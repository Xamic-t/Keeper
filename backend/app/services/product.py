"""Batch M3：轻量产品库 CRUD、空库自隐计数与向量索引（specs/13-products.md）。

所有查询均由 PostgreSQL RLS 自动隔离，绝不写 `where user_id`。
"""

import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.product import Product
from app.services import embedding

logger = logging.getLogger(__name__)

VALID_STATUSES = ("pending", "active", "seasonal", "archived")
LIVE_STATUSES = ("active", "seasonal")
EMBED_FIELDS = frozenset(
    {"name", "category", "selling_points", "scene_tags", "target_audience", "avoid_taboos"}
)
EDITABLE_FIELDS = frozenset(
    {
        "name",
        "category",
        "price_min",
        "price_max",
        "status",
        "selling_points",
        "scene_tags",
        "target_audience",
        "avoid_taboos",
    }
)


def _escape_like(keyword: str) -> str:
    return keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _clean_tags(values: list[str] | None) -> list[str]:
    if not values:
        return []
    out: list[str] = []
    for item in values:
        cleaned = str(item or "").strip()[:40]
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out[:20]


def _validate_prices(price_min: Decimal | None, price_max: Decimal | None) -> None:
    if price_min is not None and price_min < 0:
        raise AppError(ErrorCode.VALIDATION_ERROR, "价格不能为负数", status_code=400)
    if price_max is not None and price_max < 0:
        raise AppError(ErrorCode.VALIDATION_ERROR, "价格不能为负数", status_code=400)
    if price_min is not None and price_max is not None and price_min > price_max:
        raise AppError(ErrorCode.VALIDATION_ERROR, "最低价不能高于最高价", status_code=400)


def product_embed_text(product: Product) -> str:
    """组装产品向量检索文本（名称 + 分类 + 卖点 + 场景 + 适用人群）。"""
    parts = [
        product.name,
        product.category,
        product.selling_points or "",
        " ".join(product.scene_tags or []),
        product.target_audience or "",
    ]
    return " | ".join(part.strip() for part in parts if part and part.strip())


async def compute_product_embeddings(products: list[Product]) -> list[list[float] | None]:
    """批量计算商品检索向量；未配置 Key 或失败时降级返回 None，绝不阻断写库。"""
    if not products or not embedding.available():
        return [None] * len(products)
    texts = [product_embed_text(p) for p in products]
    try:
        vectors = await embedding.embed(texts)
    except Exception as exc:  # noqa: BLE001
        logger.warning("product embedding failed error=%s", type(exc).__name__)
        return [None] * len(products)
    if not vectors or len(vectors) != len(products):
        return [None] * len(products)
    return list(vectors)


def format_price_label(price_min: Decimal | None, price_max: Decimal | None) -> str | None:
    """格式化展示价格或价格区间，如 `¥68` / `¥1,500–3,000`。"""
    if price_min is None and price_max is None:
        return None

    def _fmt(val: Decimal) -> str:
        return f"{val:,.0f}" if val == val.to_integral_value() else f"{val:,.2f}"

    if price_min is not None and price_max is not None and price_min != price_max:
        return f"¥{_fmt(price_min)}–{_fmt(price_max)}"
    single = price_min if price_min is not None else price_max
    assert single is not None
    return f"¥{_fmt(single)}"


async def count_active_products(session: AsyncSession) -> int:
    """在售 + 季节限定商品数；为 0 时全站触发「空库自隐」。"""
    return int(
        (
            await session.execute(
                select(func.count())
                .select_from(Product)
                .where(Product.status.in_(LIVE_STATUSES), Product.deleted_at.is_(None))
            )
        ).scalar_one()
    )


async def list_products(
    session: AsyncSession,
    *,
    status: str | None = None,
    category: str | None = None,
    q: str | None = None,
    include_pending: bool = False,
) -> list[Product]:
    """按状态/分类/关键词查商品列表（默认不返回 Excel 未确认的 pending 暂存行）。"""
    stmt = select(Product).where(Product.deleted_at.is_(None))
    if status in VALID_STATUSES:
        stmt = stmt.where(Product.status == status)
    elif not include_pending:
        stmt = stmt.where(Product.status != "pending")

    if category and category.strip():
        stmt = stmt.where(Product.category == category.strip())

    keyword = (q or "").strip()
    if keyword:
        pattern = f"%{_escape_like(keyword)}%"
        stmt = stmt.where(
            or_(
                Product.name.ilike(pattern, escape="\\"),
                Product.category.ilike(pattern, escape="\\"),
                Product.selling_points.ilike(pattern, escape="\\"),
                Product.target_audience.ilike(pattern, escape="\\"),
            )
        )

    stmt = stmt.order_by(Product.updated_at.desc(), Product.id.desc())
    return list((await session.execute(stmt)).scalars().all())


async def get_product(session: AsyncSession, product_id: int) -> Product:
    product = await session.get(Product, product_id)
    if product is None or product.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个商品", status_code=404)
    return product


async def create_product(
    session: AsyncSession,
    user_id: int,
    *,
    name: str,
    category: str = "未分类",
    price_min: Decimal | None = None,
    price_max: Decimal | None = None,
    status: str = "active",
    selling_points: str | None = None,
    scene_tags: list[str] | None = None,
    target_audience: str | None = None,
    avoid_taboos: list[str] | None = None,
) -> Product:
    """手动新建单品：直接生效（active/seasonal/archived），不进 pending 队列。"""
    cleaned_name = name.strip()
    if not cleaned_name:
        raise AppError(ErrorCode.VALIDATION_ERROR, "商品名称不能为空", status_code=400)
    if status not in ("active", "seasonal", "archived"):
        raise AppError(ErrorCode.VALIDATION_ERROR, "商品状态不合法", status_code=400)
    _validate_prices(price_min, price_max)

    dup = (
        await session.execute(
            select(Product.id).where(
                Product.status != "pending",
                Product.deleted_at.is_(None),
                func.lower(Product.name) == cleaned_name.lower(),
            )
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise AppError(
            ErrorCode.CONFLICT, "已有同名商品，请修改名称或直接编辑原商品", status_code=409
        )

    product = Product(
        user_id=user_id,
        name=cleaned_name[:100],
        category=(category or "").strip()[:50] or "未分类",
        price_min=price_min,
        price_max=price_max if price_max is not None else price_min,
        status=status,
        selling_points=(selling_points or "").strip() or None,
        scene_tags=_clean_tags(scene_tags),
        target_audience=(target_audience or "").strip()[:300] or None,
        avoid_taboos=_clean_tags(avoid_taboos),
    )
    vectors = await compute_product_embeddings([product])
    product.embedding = vectors[0]

    session.add(product)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise AppError(ErrorCode.CONFLICT, "已有同名商品", status_code=409) from exc
    await session.refresh(product)
    return product


async def update_product(
    session: AsyncSession,
    product_id: int,
    changes: dict[str, Any],
) -> Product:
    """修改单品字段或一键切状态；语义字段变更时自动刷新检索向量。"""
    product = await get_product(session, product_id)
    filtered = {k: v for k, v in changes.items() if k in EDITABLE_FIELDS}
    if not filtered:
        return product

    if "name" in filtered and filtered["name"] is not None:
        cleaned_name = str(filtered["name"]).strip()[:100]
        if not cleaned_name:
            raise AppError(ErrorCode.VALIDATION_ERROR, "商品名称不能为空", status_code=400)
        if cleaned_name.lower() != product.name.lower():
            dup = (
                await session.execute(
                    select(Product.id).where(
                        Product.status != "pending",
                        Product.deleted_at.is_(None),
                        Product.id != product_id,
                        func.lower(Product.name) == cleaned_name.lower(),
                    )
                )
            ).scalar_one_or_none()
            if dup is not None:
                raise AppError(ErrorCode.CONFLICT, "已有同名商品", status_code=409)
        filtered["name"] = cleaned_name

    if "category" in filtered:
        filtered["category"] = (str(filtered["category"] or "").strip()[:50]) or "未分类"
    if "status" in filtered and filtered["status"] not in ("active", "seasonal", "archived"):
        raise AppError(ErrorCode.VALIDATION_ERROR, "商品状态不合法", status_code=400)
    if "selling_points" in filtered:
        filtered["selling_points"] = (str(filtered["selling_points"] or "").strip()) or None
    if "target_audience" in filtered:
        filtered["target_audience"] = (str(filtered["target_audience"] or "").strip()[:300]) or None
    if "scene_tags" in filtered:
        filtered["scene_tags"] = _clean_tags(filtered["scene_tags"])
    if "avoid_taboos" in filtered:
        filtered["avoid_taboos"] = _clean_tags(filtered["avoid_taboos"])

    next_min = filtered.get("price_min", product.price_min)
    next_max = filtered.get("price_max", product.price_max)
    _validate_prices(next_min, next_max)

    need_reembed = bool(set(filtered) & EMBED_FIELDS)
    for key, val in filtered.items():
        setattr(product, key, val)
    product.updated_at = datetime.now(UTC)

    if need_reembed:
        vectors = await compute_product_embeddings([product])
        product.embedding = vectors[0]

    session.add(product)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise AppError(ErrorCode.CONFLICT, "已有同名商品", status_code=409) from exc
    await session.refresh(product)
    return product


async def delete_product(session: AsyncSession, product_id: int) -> None:
    """删除单品。越权或不存在一律 404。"""
    product = await get_product(session, product_id)
    await session.delete(product)
    await session.commit()
