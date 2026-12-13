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
    layer: str | None = None,
    category: str | None = None,
) -> int:
    """幂等索引一份来源。返回有效切片数。

    幂等语义（批次 3 + Phase A 分层元数据）：
    - 已有切片的内容/归属/scope/layer/category 完全一致且全部已有向量 → 直接跳过；
    - 内容/归属/scope 一致但仅 layer/category 变化 → 原位 UPDATE 元数据，不重调向量接口；
    - 内容一致但缺少向量 → 仅原位补齐 `embedding`（顺带同步元数据），不删不重复写；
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

    same_content_shape = (
        len(existing) == len(pieces)
        and [row.content for row in existing] == pieces
        and all(row.person_id == person_id and row.scope == scope for row in existing)
    )
    if same_content_shape:
        meta_dirty = any(row.layer != layer or row.category != category for row in existing)
        if meta_dirty:
            for row in existing:
                row.layer = layer
                row.category = category
                session.add(row)
        if all(row.embedding is not None for row in existing):
            if meta_dirty:
                await session.commit()
            return len(pieces)
        vectors = await embedding.embed(pieces)
        if vectors:
            for row, vec in zip(existing, vectors, strict=True):
                row.embedding = vec
                session.add(row)
        if vectors or meta_dirty:
            await session.commit()
        return len(pieces)

    # 先调外部向量接口，再执行 DELETE + INSERT，避免跨网络 I/O 持有数据库写锁
    vectors = await embedding.embed(pieces)

    if existing:
        await session.execute(
            delete(VectorChunk).where(
                VectorChunk.source_type == source_type,
                VectorChunk.source_id == source_id,
            )
        )
    for index, piece in enumerate(pieces):
        session.add(
            VectorChunk(
                user_id=user_id,
                person_id=person_id,
                scope=scope,
                content=piece,
                source_type=source_type,
                source_id=source_id,
                layer=layer,
                category=category,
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
        layer=fact.layer,
        category=fact.category,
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


def _has_empty_whitelist(
    *,
    source_types: Sequence[str] | None = None,
    layers: Sequence[str] | None = None,
    categories: Sequence[str] | None = None,
    scopes: Sequence[str] | None = None,
) -> bool:
    """白名单过滤显式传空列表时，语义上应命中 0 条而非放行全部。"""
    for values in (source_types, layers, categories, scopes):
        if values is not None and len(values) == 0:
            return True
    return False


async def search(
    session: AsyncSession,
    query: str,
    *,
    limit: int = 5,
    person_id: int | None = None,
    source_types: Sequence[str] | None = None,
    layers: Sequence[str] | None = None,
    categories: Sequence[str] | None = None,
    exclude_categories: Sequence[str] | None = None,
    scopes: Sequence[str] | None = None,
    query_vector: Sequence[float] | None = None,
) -> list[dict[str, Any]]:
    """全链路分层过滤检索。有向量走「向量 0.8 + 关键词 0.2」混合排序，没向量降级纯关键词。

    - `RAG_ENABLED=False` 时整条检索关掉（切片仍照常写，重新打开不用回填）。
    - `query_vector` 可选：偏好推断等内部场景已有簇质心向量时可直接传入，免二次调 Embedding。
    - 向量与关键词降级两路强制共享同一套过滤条件（含 `exclude_categories` NULL 安全处理）。
    """
    if not settings.rag_enabled:
        return []
    if _has_empty_whitelist(
        source_types=source_types, layers=layers, categories=categories, scopes=scopes
    ):
        return []
    cleaned = (query or "").strip()
    if not cleaned and query_vector is None:
        return []
    # 内部调用可能绕过 API 的 le=20，这里再兜一道（docs/40 L6）
    limit = min(max(limit, 1), _MAX_LIMIT)

    filter_kwargs: dict[str, Any] = {
        "person_id": person_id,
        "source_types": source_types,
        "layers": layers,
        "categories": categories,
        "exclude_categories": exclude_categories,
        "scopes": scopes,
    }
    if query_vector is not None:
        vec = [float(v) for v in query_vector]
        if cleaned:
            return await _hybrid_search(session, cleaned, vec, limit, **filter_kwargs)
        return await _vector_search(session, vec, limit, **filter_kwargs)

    vectors = await embedding.embed([cleaned])
    if vectors:
        return await _hybrid_search(session, cleaned, vectors[0], limit, **filter_kwargs)
    return await _keyword_search(session, cleaned, limit, **filter_kwargs)


async def _hybrid_search(
    session: AsyncSession,
    query: str,
    vector: list[float],
    limit: int,
    *,
    person_id: int | None = None,
    source_types: Sequence[str] | None = None,
    layers: Sequence[str] | None = None,
    categories: Sequence[str] | None = None,
    exclude_categories: Sequence[str] | None = None,
    scopes: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """向量 + 关键词混合排序（ARCHITECTURE §23.13）。"""
    terms = _extract_terms(query)
    candidate_limit = min(max(limit * 3, 20), 60)
    filter_kwargs: dict[str, Any] = {
        "person_id": person_id,
        "source_types": source_types,
        "layers": layers,
        "categories": categories,
        "exclude_categories": exclude_categories,
        "scopes": scopes,
    }
    vec_hits = await _vector_search(session, vector, candidate_limit, **filter_kwargs)
    kw_hits = await _keyword_search(session, query, limit, **filter_kwargs)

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
    session: AsyncSession,
    vector: list[float],
    limit: int,
    *,
    person_id: int | None = None,
    source_types: Sequence[str] | None = None,
    layers: Sequence[str] | None = None,
    categories: Sequence[str] | None = None,
    exclude_categories: Sequence[str] | None = None,
    scopes: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """余弦距离排序。`<=>` 是 pgvector 的余弦距离算子（越小越像）。

    RLS 自动按 user_id 隔离，SQL 禁止出现 `where user_id`。
    `exclude_categories` 必须显式保留 `category IS NULL` 的行（raw_input / summary）。
    """
    if _has_empty_whitelist(
        source_types=source_types, layers=layers, categories=categories, scopes=scopes
    ):
        return []

    literal = "[" + ",".join(f"{value:.8f}" for value in vector) + "]"
    clauses = ["embedding IS NOT NULL"]
    params: dict[str, Any] = {"vector": literal, "limit": limit}

    if person_id is not None:
        clauses.append("person_id = :person_id")
        params["person_id"] = person_id
    if source_types is not None:
        clauses.append("source_type = ANY(:source_types)")
        params["source_types"] = list(source_types)
    if layers is not None:
        clauses.append("layer = ANY(:layers)")
        params["layers"] = list(layers)
    if categories is not None:
        clauses.append("category = ANY(:categories)")
        params["categories"] = list(categories)
    if exclude_categories:
        clauses.append("(category IS NULL OR NOT (category = ANY(:exclude_categories)))")
        params["exclude_categories"] = list(exclude_categories)
    if scopes is not None:
        clauses.append("scope = ANY(:scopes)")
        params["scopes"] = list(scopes)

    where_sql = " AND ".join(clauses)
    rows = (
        await session.execute(
            text(
                f"""
                SELECT id, content, source_type, source_id, person_id,
                       scope, layer, category,
                       1 - (embedding <=> CAST(:vector AS vector)) AS score
                FROM vector_chunks
                WHERE {where_sql}
                ORDER BY embedding <=> CAST(:vector AS vector)
                LIMIT :limit
                """
            ),
            params,
        )
    ).mappings()
    return [dict(row) for row in rows]


async def _keyword_search(
    session: AsyncSession,
    query: str,
    limit: int,
    *,
    person_id: int | None = None,
    source_types: Sequence[str] | None = None,
    layers: Sequence[str] | None = None,
    categories: Sequence[str] | None = None,
    exclude_categories: Sequence[str] | None = None,
    scopes: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """没有向量时的退路：把查询按空格/标点切开，任意一个词命中就算。

    与 `_vector_search` 严格共享同一套结构化过滤口径，防止降级时 `taboo` 或 `raw_input` 泄漏。
    """
    if _has_empty_whitelist(
        source_types=source_types, layers=layers, categories=categories, scopes=scopes
    ):
        return []

    terms = _extract_terms(query)
    conditions = [VectorChunk.content.ilike(f"%{term}%") for term in terms]
    stmt = select(VectorChunk).where(or_(*conditions))

    if person_id is not None:
        stmt = stmt.where(VectorChunk.person_id == person_id)
    if source_types is not None:
        stmt = stmt.where(VectorChunk.source_type.in_(list(source_types)))
    if layers is not None:
        stmt = stmt.where(VectorChunk.layer.in_(list(layers)))
    if categories is not None:
        stmt = stmt.where(VectorChunk.category.in_(list(categories)))
    if exclude_categories:
        stmt = stmt.where(
            or_(
                VectorChunk.category.is_(None),
                VectorChunk.category.not_in(list(exclude_categories)),
            )
        )
    if scopes is not None:
        stmt = stmt.where(VectorChunk.scope.in_(list(scopes)))

    rows = list(
        (await session.execute(stmt.limit(min(max(limit, 1), _MAX_LIMIT)))).scalars().all()
    )
    return [
        {
            "id": row.id,
            "content": row.content,
            "source_type": row.source_type,
            "source_id": row.source_id,
            "person_id": row.person_id,
            "scope": row.scope,
            "layer": row.layer,
            "category": row.category,
            "score": 0.0,
        }
        for row in rows
    ]
