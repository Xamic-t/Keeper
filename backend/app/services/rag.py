"""RAG：把「材料」切段、向量化、混合检索。

对应文档：docs/06 §5.16、ARCHITECTURE §19.7.12 / §23.13、docs/56-RAG启用与验证.md

三个刻意的取舍：

① **切片永远是先落库的**，向量是可选的一列。
   没配向量模型时 `embedding` 为 NULL，检索退化成关键词，
   但"这段文本属于谁的哪份材料"这条关系已经建好了。
   等哪天配上 key，跑一次 `scripts/reindex.py` 就幂等补齐向量，不用重切。

② **不缓存、不建第二套真相**：切片只是原文的索引，
   原文仍在 `facts` / `raw_inputs` / `persons.summary`。
   删人、删材料都级联到切片（FK ON DELETE CASCADE），不会留孤儿。

③ **检索结果带出处**：`source_type + source_id + person_id` 一起返回，
   模型回答时能说"这条来自 3 月 12 日的聊天记录"，也方便点回原文。
"""

import re
from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.fact import Fact
from app.models.input import ChatSegment, RawInput
from app.models.person import Person
from app.models.vector import VectorChunk
from app.services import embedding

# 一段多少字。400 是中文的"一屏"：再长模型抓不住重点，再短检索会碎
CHUNK_SIZE = 400
# 相邻切片重叠多少字：避免"这句话正好被切断"导致检索不到
CHUNK_OVERLAP = 60
# 一句话里超过这个长度就该切了（中文按标点断句，英文按空格）
_SENTENCE_END = re.compile(r"[。！？!?\n]")
# 内部调用也要兜住的 limit 上界（API 层已有 le=20，docs/40 L6）
_MAX_LIMIT = 20
# 混合检索权重（ARCHITECTURE §23.13）：向量相似度占 80%，关键词命中率占 20%
HYBRID_VECTOR_WEIGHT = 0.8
HYBRID_KEYWORD_WEIGHT = 0.2


def _split(text_value: str) -> list[str]:
    """按句子攒，攒到 CHUNK_SIZE 就切一段，段与段之间留 CHUNK_OVERLAP。"""
    cleaned = " ".join(text_value.split())
    if not cleaned:
        return []
    if len(cleaned) <= CHUNK_SIZE:
        return [cleaned]

    chunks: list[str] = []
    start = 0
    while start < len(cleaned):
        end = min(start + CHUNK_SIZE, len(cleaned))
        if end < len(cleaned):
            # 往回找一个句末，别把一句话从中间劈开
            window = cleaned[start:end]
            matches = list(_SENTENCE_END.finditer(window))
            if matches:
                end = start + matches[-1].end()
        piece = cleaned[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(cleaned):
            break
        start = max(end - CHUNK_OVERLAP, start + 1)
    return chunks


def _extract_terms(query: str) -> list[str]:
    terms = [term for term in re.split(r"[\s,，。;；]+", query) if len(term) >= 2]
    return terms[:4] if terms else [query]


def _keyword_score(content: str, terms: list[str]) -> float:
    if not terms:
        return 0.0
    lowered = content.lower()
    hits = sum(1 for term in terms if term.lower() in lowered)
    return hits / len(terms)


async def index_source(
    session: AsyncSession,
    *,
    user_id: int,
    source_type: str,
    source_id: int,
    content: str,
    person_id: int | None = None,
    scope: str = "memory",
) -> int:
    """幂等索引一份来源。返回有效切片数。

    幂等语义（批次 3）：
    - 已有切片的内容/归属/scope 完全一致且全部已有向量 → 直接跳过，不重调向量接口也不删旧行；
    - 内容一致但缺少向量 → 仅原位补齐 `embedding`，不删不重复写；
    - 内容为空或有变化 → 清旧切片后重写。
    RLS 已隔离用户，查询/删除一律不写 `where user_id`。
    """
    pieces = _split(content)
    existing = list(
        (
            await session.execute(
                select(VectorChunk)
                .where(
                    VectorChunk.source_type == source_type,
                    VectorChunk.source_id == source_id,
                )
                .order_by(VectorChunk.id)
            )
        )
        .scalars()
        .all()
    )

    if not pieces:
        if existing:
            await session.execute(
                delete(VectorChunk).where(
                    VectorChunk.source_type == source_type,
                    VectorChunk.source_id == source_id,
                )
            )
            await session.commit()
        return 0

    same_shape = (
        len(existing) == len(pieces)
        and [row.content for row in existing] == pieces
        and all(row.person_id == person_id and row.scope == scope for row in existing)
    )
    if same_shape:
        if all(row.embedding is not None for row in existing):
            return len(pieces)
        vectors = await embedding.embed(pieces)
        if vectors:
            for row, vec in zip(existing, vectors, strict=True):
                row.embedding = vec
                session.add(row)
            await session.commit()
        return len(pieces)

    if existing:
        await session.execute(
            delete(VectorChunk).where(
                VectorChunk.source_type == source_type,
                VectorChunk.source_id == source_id,
            )
        )

    vectors = await embedding.embed(pieces)
    for index, piece in enumerate(pieces):
        session.add(
            VectorChunk(
                user_id=user_id,
                person_id=person_id,
                scope=scope,
                content=piece,
                source_type=source_type,
                source_id=source_id,
                embedding=vectors[index] if vectors else None,
            )
        )
    await session.commit()
    return len(pieces)


async def index_fact(session: AsyncSession, fact: Fact) -> int:
    """索引一条**已确认**的事实。待确认的不进索引——那是猜测，不该被检索到。"""
    if fact.status != "confirmed" or fact.id is None or fact.user_id is None:
        return 0
    return await index_source(
        session,
        user_id=fact.user_id,
        source_type="fact",
        source_id=fact.id,
        content=fact.content,
        person_id=fact.person_id,
        scope="memory",
    )


async def raw_input_content(
    session: AsyncSession,
    raw_input: RawInput,
    segments: Sequence[Any] | None = None,
) -> str:
    """提取一条已投喂材料的可检索文本：依次取 raw_text → ocr_text → chat_segments。"""
    if (raw_input.raw_text or "").strip():
        return (raw_input.raw_text or "").strip()
    if (raw_input.ocr_text or "").strip():
        return (raw_input.ocr_text or "").strip()

    seg_items: Sequence[Any]
    if segments is not None:
        seg_items = segments
    elif raw_input.id is not None:
        seg_items = (
            (
                await session.execute(
                    select(ChatSegment)
                    .where(ChatSegment.raw_input_id == raw_input.id)
                    .order_by(ChatSegment.seq)
                )
            )
            .scalars()
            .all()
        )
    else:
        seg_items = ()

    lines = []
    for seg in seg_items:
        body = (getattr(seg, "content", None) or "").strip()
        if not body:
            continue
        speaker = getattr(seg, "speaker", "")
        prefix = "对方" if speaker == "other" else ("我" if speaker == "me" else "")
        lines.append(f"{prefix}：{body}" if prefix else body)
    return "\n".join(lines)


async def index_raw_input(
    session: AsyncSession,
    raw_input: RawInput,
    segments: Sequence[Any] | None = None,
) -> int:
    """索引一条已完成投喂的材料（一句话 raw_text 或截图拼接的对话片段）。"""
    if raw_input.status != "done" or raw_input.id is None or raw_input.user_id is None:
        return 0
    content = await raw_input_content(session, raw_input, segments)
    return await index_source(
        session,
        user_id=raw_input.user_id,
        source_type="raw_input",
        source_id=raw_input.id,
        content=content,
        person_id=raw_input.person_id,
        scope="knowledge",
    )


async def index_summary(session: AsyncSession, person: Person) -> int:
    """索引已确认人物的人物综述（`source_type='summary'`）。"""
    if person.status != "confirmed" or person.id is None or person.user_id is None:
        return 0
    summary = (person.summary or "").strip()
    content = f"{person.nickname}：{summary}" if summary else ""
    return await index_source(
        session,
        user_id=person.user_id,
        source_type="summary",
        source_id=person.id,
        content=content,
        person_id=person.id,
        scope="memory",
    )


async def search(session: AsyncSession, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
    """检索。有向量走「向量 0.8 + 关键词 0.2」混合排序，没向量降级纯关键词（score=0.0）。

    `RAG_ENABLED=False` 时整条检索关掉（切片仍照常写，重新打开不用回填）。
    """
    if not settings.rag_enabled:
        return []
    cleaned = (query or "").strip()
    if not cleaned:
        return []
    # 内部调用可能绕过 API 的 le=20，这里再兜一道（docs/40 L6）
    limit = min(max(limit, 1), _MAX_LIMIT)

    vectors = await embedding.embed([cleaned])
    if vectors:
        return await _hybrid_search(session, cleaned, vectors[0], limit)
    return await _keyword_search(session, cleaned, limit)


async def _hybrid_search(
    session: AsyncSession, query: str, vector: list[float], limit: int
) -> list[dict[str, Any]]:
    """向量 + 关键词混合排序（ARCHITECTURE §23.13）。"""
    terms = _extract_terms(query)
    candidate_limit = min(max(limit * 3, 20), 60)
    vec_hits = await _vector_search(session, vector, candidate_limit)
    kw_hits = await _keyword_search(session, query, limit)

    merged: dict[int, dict[str, Any]] = {}
    for row in vec_hits:
        vec_score = max(0.0, float(row.get("score") or 0.0))
        kw_score = _keyword_score(str(row.get("content") or ""), terms)
        merged[int(row["id"])] = {
            **row,
            "score": round(HYBRID_VECTOR_WEIGHT * vec_score + HYBRID_KEYWORD_WEIGHT * kw_score, 4),
        }

    for row in kw_hits:
        chunk_id = int(row["id"])
        if chunk_id in merged:
            continue
        kw_score = _keyword_score(str(row.get("content") or ""), terms)
        merged[chunk_id] = {
            **row,
            "score": round(HYBRID_KEYWORD_WEIGHT * kw_score, 4),
        }

    ranked = sorted(merged.values(), key=lambda item: (-float(item["score"]), int(item["id"])))
    return ranked[:limit]


async def _vector_search(
    session: AsyncSession, vector: list[float], limit: int
) -> list[dict[str, Any]]:
    """余弦距离排序。`<=>` 是 pgvector 的余弦距离算子（越小越像）。"""
    literal = "[" + ",".join(f"{value:.8f}" for value in vector) + "]"
    rows = (
        await session.execute(
            text(
                """
                SELECT id, content, source_type, source_id, person_id,
                       scope, 1 - (embedding <=> CAST(:vector AS vector)) AS score
                FROM vector_chunks
                WHERE embedding IS NOT NULL
                ORDER BY embedding <=> CAST(:vector AS vector)
                LIMIT :limit
                """
            ),
            {"vector": literal, "limit": limit},
        )
    ).mappings()
    return [dict(row) for row in rows]


async def _keyword_search(session: AsyncSession, query: str, limit: int) -> list[dict[str, Any]]:
    """没有向量时的退路：把查询按空格/标点切开，任意一个词命中就算。

    比 ILIKE 整串好一点：用户问"王姐 生日"也能命中只含"生日"的片段。
    这不是语义检索（搜"喝茶"找不到"白茶"），所以命中时 score 记 0，
    让调用方知道"这是关键词结果，别当相似度用"。
    """
    terms = _extract_terms(query)
    # 任意一个词命中即可（OR）：用户问"王姐 生日"时，只含"生日"的片段也该召回。
    conditions = [VectorChunk.content.ilike(f"%{term}%") for term in terms]
    rows = list(
        (
            await session.execute(
                select(VectorChunk)
                .where(or_(*conditions))
                .limit(min(max(limit, 1), _MAX_LIMIT))
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": row.id,
            "content": row.content,
            "source_type": row.source_type,
            "source_id": row.source_id,
            "person_id": row.person_id,
            "scope": row.scope,
            "score": 0.0,
        }
        for row in rows
    ]
