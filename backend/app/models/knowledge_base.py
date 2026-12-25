"""Knowledge Base 2.0 表定义：私有知识库文档与标题路径语义切片。

对应迁移：0037_v120_ai_engine_v2_metering.py
两张表均按 user_id 开启 ENABLE + FORCE RLS。
"""

from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlmodel import Field, SQLModel

from app.config import settings
from app.models.vector import VectorType


class KnowledgeDoc(SQLModel, table=True):
    """租户私有知识库文档元信息。"""

    __tablename__ = "knowledge_docs"
    __table_args__ = (
        CheckConstraint(
            "doc_type IN ('markdown', 'txt', 'csv', 'pdf')",
            name="ck_knowledge_docs_type",
        ),
        CheckConstraint(
            "status IN ('processing', 'ready', 'failed')",
            name="ck_knowledge_docs_status",
        ),
        CheckConstraint("chunk_count >= 0", name="ck_knowledge_docs_chunk_count"),
        CheckConstraint("byte_size >= 0", name="ck_knowledge_docs_byte_size"),
        Index("ix_knowledge_docs_user_created", "user_id", "created_at"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", nullable=False)
    title: str = Field(max_length=200, nullable=False)
    doc_type: str = Field(
        default="markdown",
        max_length=24,
        nullable=False,
        sa_column_kwargs={"server_default": text("'markdown'")},
    )
    source_filename: str | None = Field(default=None, max_length=255)
    chunk_count: int = Field(
        default=0,
        sa_column=Column(Integer, nullable=False, server_default=text("0")),
    )
    byte_size: int = Field(
        default=0,
        sa_column=Column(BigInteger, nullable=False, server_default=text("0")),
    )
    status: str = Field(
        default="ready",
        max_length=20,
        nullable=False,
        sa_column_kwargs={"server_default": text("'ready'")},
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


class KnowledgeChunk(SQLModel, table=True):
    """带完整标题路径（heading_path）与 1024 维向量的私有知识库语义切片。"""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        UniqueConstraint("doc_id", "chunk_index", name="uq_knowledge_chunks_doc_idx"),
        CheckConstraint("chunk_index >= 0", name="ck_knowledge_chunks_index"),
        Index("ix_knowledge_chunks_user_doc", "user_id", "doc_id"),
        Index("ix_knowledge_chunks_user_hash", "user_id", "content_hash"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", nullable=False)
    doc_id: int = Field(foreign_key="knowledge_docs.id", ondelete="CASCADE", nullable=False)
    chunk_index: int = Field(sa_column=Column(Integer, nullable=False))
    heading_path: str = Field(
        default="",
        sa_column=Column(String(500), nullable=False, server_default=text("''")),
    )
    content: str = Field(sa_column=Column(Text, nullable=False))
    content_hash: str = Field(max_length=64, nullable=False)
    embedding: list[float] | None = Field(
        default=None,
        sa_column=Column(VectorType(settings.embedding_dim), nullable=True),
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
