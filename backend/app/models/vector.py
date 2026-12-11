"""`vector_chunks` 表定义（RAG 切片）。

为什么自己写一个 `Vector` 类型，而不是装 pgvector 的 Python 包：
只为了一个字段引一个依赖不划算。pgvector 的 wire format 就是
`'[0.1,0.2,...]'` 这段文本，一个 bind_processor 就能对上；
而真正的排序（`embedding <=> :vec`）本来就走原生 SQL。

这张表只有检索用，没有业务读写，所以字段严格照 docs/06 §5.16，
多加一个字段都要先改那份文档（§22 变更纪律）。
"""

import math
from datetime import UTC, datetime

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    text,
)
from sqlalchemy.types import UserDefinedType
from sqlmodel import Field, SQLModel

from app.config import settings


class VectorType(UserDefinedType):
    """pgvector 的 `vector(n)`。写入时把 list[float] 变成 `'[..]'` 文本。

    2026-11-06 补校验（docs/40 M7）：不再让任意字符串原样送库，
    也不让维度不对 / NaN / inf 的向量变成 pgvector 里难查的报错。
    读出来经 `result_processor` 转回 `list[float]`，和字段声明一致。
    """

    cache_ok = True

    def __init__(self, dim: int) -> None:
        self.dim = dim

    def get_col_spec(self, **kwargs: object) -> str:
        return f"vector({self.dim})"

    def _encode(self, value: object) -> str | None:
        """把任意输入规范成 `'[n1,n2,...]'`，顺带验维度与有限性。"""
        if value is None:
            return None
        if isinstance(value, str):
            text = value.strip()
            if not (text.startswith("[") and text.endswith("]")):
                raise ValueError("vector 必须是 '[0.1,0.2,...]' 或 list[float]")
            parts = [part for part in text[1:-1].split(",") if part.strip()]
        else:
            try:
                parts = list(value)  # type: ignore[arg-type]
            except TypeError as exc:
                raise ValueError("vector 必须是 list[float] 或 '[0.1,0.2,...]'") from exc

        if len(parts) != self.dim:
            raise ValueError(f"vector 维度必须是 {self.dim}，拿到 {len(parts)}")
        numbers: list[float] = []
        for part in parts:
            try:
                number = float(part)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"vector 里有不是数字的值：{part!r}") from exc
            if not math.isfinite(number):
                raise ValueError("vector 里不能有 NaN / inf")
            numbers.append(number)
        return "[" + ",".join(f"{number:.8f}" for number in numbers) + "]"

    def bind_processor(self, dialect: object) -> object:
        def process(value: object) -> str | None:
            return self._encode(value)

        return process

    def result_processor(self, dialect: object, coltype: object) -> object:
        def process(value: object) -> list[float] | None:
            if value is None:
                return None
            if isinstance(value, (list, tuple)):
                return [float(item) for item in value]
            text = str(value).strip()
            if text.startswith("[") and text.endswith("]"):
                return [float(item) for item in text[1:-1].split(",") if item.strip()]
            return None

        return process


class VectorChunk(SQLModel, table=True):
    """一段可检索的文本 + 它的向量。

    一条来源（一个事实、一份材料）可以切出多段，所以没有唯一约束——
    `source_type + source_id` 只用来"重新索引前先删旧的"。
    """

    __tablename__ = "vector_chunks"

    # 约束与索引照迁移 0008 声明全（2026-12-07，R3-02）：模型少声明的话，下一次
    # `alembic revision --autogenerate` 会生成「去掉 ON DELETE CASCADE、去掉 ck_vector_scope、
    # 删两个复合索引」的迁移，静默削弱数据完整性。docs/06 §10 要求删人全删不留痕。
    __table_args__ = (
        Index("ix_vector_person_scope", "person_id", "scope"),
        Index("ix_vector_source", "user_id", "source_type", "source_id"),
        Index(
            "ix_vector_chunks_person_filter",
            "user_id",
            "person_id",
            "source_type",
            "category",
            "layer",
        ),
        CheckConstraint("scope IN ('memory', 'knowledge')", name="ck_vector_scope"),
    )

    id: int | None = Field(default=None, primary_key=True)
    # 迁移 0008 只建了复合索引，没有单列索引；这里去掉 index=True 保持声明一致（docs/40 L3）
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    )
    # 可空：知识库里"没有归属人"的资料也要能检索
    person_id: int | None = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("persons.id", ondelete="CASCADE"), nullable=True),
    )
    # memory（关于某个人的记忆）/ knowledge（资料笔记）
    scope: str = Field(max_length=16)
    content: str = Field(sa_column=Column(Text, nullable=False))
    source_type: str = Field(max_length=32)
    source_id: int | None = None
    # 迁移 0021：仅 fact 切片透传 facts.layer / facts.category；raw_input / summary 为 NULL
    layer: str | None = Field(default=None, max_length=32)
    category: str | None = Field(default=None, max_length=32)
    embedding: list[float] | None = Field(
        default=None,
        sa_column=Column(VectorType(settings.embedding_dim), nullable=True),
    )
    # 迁移 0008 用 server_default now()；ORM 也声明一份，避免 autogenerate 误判（docs/40 L3）
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=text("now()")),
    )
