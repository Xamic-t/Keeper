"""Phase B 模型：公共礼赠/生活方式知识库 `catalog_chunks` 与独立偏好软建议 `inferred_preferences`。

对应文档：docs/06 §5.18–5.19、docs/63-RAG分层检索与偏好推断交接方案.md
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.config import settings
from app.models.vector import VectorType


class CatalogChunk(SQLModel, table=True):
    """公共静态礼赠/生活方式知识库（无用户数据、无 RLS，keeper_app 只读）。"""

    __tablename__ = "catalog_chunks"

    id: int | None = Field(default=None, primary_key=True)
    code: str = Field(
        sa_column=Column(String(64), nullable=False, unique=True),
    )
    label: str = Field(max_length=80, nullable=False)
    content: str = Field(sa_column=Column(Text, nullable=False))
    meta: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )
    embedding: list[float] | None = Field(
        default=None,
        sa_column=Column(VectorType(settings.embedding_dim), nullable=True),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=text("now()")),
    )


class InferredPreference(SQLModel, table=True):
    """独立偏好软建议表。严禁将本表记录直接写入 `facts` 或 `vector_chunks`。"""

    __tablename__ = "inferred_preferences"
    __table_args__ = (
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_inferred_pref_conf"),
        CheckConstraint(
            "status IN ('active', 'dismissed')",
            name="ck_inferred_pref_status",
        ),
        CheckConstraint(
            "kind IN ('gift', 'product')",
            name="ck_inferred_pref_kind",
        ),
        Index("ix_inferred_pref_person_status", "person_id", "status"),
        Index("ix_inferred_pref_product_id", "product_id"),
        Index(
            "uq_inferred_pref_person_label",
            "person_id",
            func.lower(text("label")),
            unique=True,
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    )
    person_id: int = Field(
        sa_column=Column(Integer, ForeignKey("persons.id", ondelete="CASCADE"), nullable=False)
    )
    kind: str = Field(
        default="gift",
        sa_column=Column(String(20), nullable=False, server_default=text("'gift'")),
    )
    product_id: int | None = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("products.id", ondelete="CASCADE"), nullable=True),
    )
    label: str = Field(max_length=80, nullable=False)
    price_label: str | None = Field(default=None, max_length=64)
    is_seasonal: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default=text("false")),
    )
    reason: str = Field(sa_column=Column(Text, nullable=False))
    cluster_summary: str | None = Field(default=None, max_length=120)
    evidence_fact_ids: list[int] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )
    catalog_code: str | None = Field(default=None, max_length=64)
    confidence: float = Field(sa_column=Column(Float, nullable=False))
    status: str = Field(
        default="active",
        sa_column=Column(String(20), nullable=False, server_default=text("'active'")),
    )
    dismissed_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=text("now()")),
    )
