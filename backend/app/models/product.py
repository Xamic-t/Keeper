"""products 表：轻量自有产品库（Batch M3，docs/06 §5.20）。"""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.config import settings
from app.models.vector import VectorType


class Product(SQLModel, table=True):
    """用户自有在售/限定/待确认/下架商品档案。"""

    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'active', 'seasonal', 'archived')",
            name="ck_products_status",
        ),
        CheckConstraint("price_min IS NULL OR price_min >= 0", name="ck_products_price_min"),
        CheckConstraint("price_max IS NULL OR price_max >= 0", name="ck_products_price_max"),
        CheckConstraint(
            "price_min IS NULL OR price_max IS NULL OR price_min <= price_max",
            name="ck_products_price_range",
        ),
        Index("ix_products_user_status", "user_id", "status"),
        Index(
            "ix_products_deleted_at",
            "deleted_at",
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
        Index(
            "ix_products_is_sample",
            "is_sample",
            postgresql_where=text("is_sample = true"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    )
    name: str = Field(max_length=100, nullable=False)
    category: str = Field(
        default="未分类",
        max_length=50,
        nullable=False,
        sa_column_kwargs={"server_default": text("'未分类'")},
    )
    price_min: Decimal | None = Field(default=None, sa_column=Column(Numeric(12, 2)))
    price_max: Decimal | None = Field(default=None, sa_column=Column(Numeric(12, 2)))
    status: str = Field(
        default="active",
        max_length=20,
        nullable=False,
        sa_column_kwargs={"server_default": text("'active'")},
    )
    selling_points: str | None = Field(default=None, sa_column=Column(Text))
    scene_tags: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )
    target_audience: str | None = Field(default=None, max_length=300)
    avoid_taboos: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )
    import_batch_id: str | None = Field(default=None, max_length=64)
    embedding: list[float] | None = Field(
        default=None,
        sa_column=Column(VectorType(settings.embedding_dim), nullable=True),
    )
    # v1.1.7（迁移 0036）：30 天回收站软删除与严格隔离示例工作区标记
    deleted_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    is_sample: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default=text("false")),
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(
            DateTime(timezone=True),
            server_default=func.now(),
            onupdate=func.now(),
            nullable=False,
        ),
    )
