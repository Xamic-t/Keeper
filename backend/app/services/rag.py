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

import asyncio
import logging
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.errors import AppError, ErrorCode
from app.db import get_bg_semaphore, scoped_session
from app.models.fact import Fact
from app.models.input import ChatSegment, RawInput
from app.models.person import Person
from app.models.product import Product
from app.models.vector import VectorChunk
from app.services import embedding, product_guard, rerank
from app.services import product as product_service
from app.services import profile as profile_service

logger = logging.getLogger(__name__)

# 后台批量向量化任务引用集合，防止运行中被 GC 回收
_INDEX_BATCH_TASKS: set[asyncio.Task[None]] = set()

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
RRF_K = 60

# 高频口语虚词：切词时剔除，避免在连续中文短句里污染 2-gram 召回
_QUERY_STOPWORDS = frozenset(
    {
        "推荐",
        "一下",
        "请问",
        "什么",
        "哪些",
        "有没有",
        "适合",
        "可以",
        "帮我",
        "查一下",
        "最近",
        "上次",
        "一款",
        "一个",
        "这个",
        "那个",
        "怎么",
        "比较",
        "喜欢",
        "需要",
    }
)

# 私域关系与选礼/零售高频同义词簇（无向量与弱语义长尾兜底）
_SYNONYM_CLUSTERS: tuple[tuple[str, ...], ...] = (
    ("控糖", "戒糖", "低糖", "无糖", "0蔗糖", "零蔗糖", "减糖", "代糖", "血糖高"),
    ("伴手礼", "礼盒", "送礼", "礼品", "手信", "礼物"),
    ("白茶", "普洱", "乌龙", "龙井", "绿茶", "花茶", "茶叶", "茶饮", "喝茶"),
    ("咖啡", "美式", "拿铁", "冷萃", "手冲", "黑咖"),
    ("坚果", "核桃", "杏仁", "花生", "腰果", "夏威夷果"),
    ("乳制品", "牛奶", "奶油", "芝士", "乳糖", "酸奶"),
    ("助眠", "晚睡", "失眠", "放松", "香薰", "香氛"),
    ("团建", "茶歇", "下午茶", "会议", "企业采购", "公司活动"),
    ("烘焙", "欧包", "面包", "蛋糕", "甜点", "慕斯", "司康", "曲奇"),
    ("预算", "价位", "价格", "多少钱", "预算紧"),
    ("过敏", "忌口", "禁忌", "不能吃", "不吃"),
    ("养猫", "猫咪", "宠物", "英短", "蓝猫"),
    ("长辈", "父母", "爸妈", "老人", "婆婆", "丈母娘"),
    ("孕妇", "怀孕", "备孕", "哺乳", "宝妈"),
    ("中秋", "月饼", "团圆", "节礼"),
)

_CHINESE_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_ALNUM_RUN_RE = re.compile(r"[A-Za-z0-9]{2,}")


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


def expand_query_terms(query: str) -> tuple[list[str], list[str]]:
    """将中英文查询拆分为 (核心词片, 私域同义词扩展)，强化连续中文与长尾词召回。"""
    cleaned = (query or "").strip()
    if not cleaned:
        return [], []

    raw_segments = [
        seg.strip() for seg in re.split(r"[\s,，。;；、！？?!|/]+", cleaned) if seg.strip()
    ]
    core: list[str] = []

    def _add(target: list[str], token: str, limit: int) -> None:
        tok = token.strip()
        if not tok or tok in _QUERY_STOPWORDS or tok in target or len(target) >= limit:
            return
        target.append(tok)

    for seg in raw_segments:
        if 2 <= len(seg) <= 8:
            _add(core, seg, 12)
        for token in _ALNUM_RUN_RE.findall(seg):
            _add(core, token, 12)
        # 对较长连续中文短语剥除停用词并补齐 2-gram，避免「低糖无坚果礼盒」整句 miss
        for run in _CHINESE_RUN_RE.findall(seg):
            stripped = run
            for sw in _QUERY_STOPWORDS:
                if sw in stripped and len(stripped) > len(sw):
                    stripped = stripped.replace(sw, " ")
            for sub in stripped.split():
                if 2 <= len(sub) <= 4:
                    _add(core, sub, 12)
                elif len(sub) > 4:
                    for i in range(0, len(sub) - 1):
                        _add(core, sub[i : i + 2], 12)

    if not core:
        core = [cleaned[:16]]

    # 匹配私域同义词簇，补充等价检索词（上限 8 个，防止 SQL OR 条件过长）
    lowered_q = cleaned.lower()
    synonyms: list[str] = []
    # 特殊口语短句补触发（如「平时喝什么茶」含「喝…茶」）
    if re.search(r"喝.{0,3}茶", lowered_q):
        for word in ("白茶", "茶叶", "茶饮", "花茶", "普洱", "绿茶"):
            _add(synonyms, word, 8)
    for cluster in _SYNONYM_CLUSTERS:
        if any(word.lower() in lowered_q for word in cluster):
            for word in cluster:
                if word.lower() not in lowered_q and word not in core:
                    _add(synonyms, word, 8)
    return core, synonyms


def _extract_terms(query: str) -> list[str]:
    core, synonyms = expand_query_terms(query)
    merged = core + [s for s in synonyms if s not in core]
    return merged[:14] if merged else ([query] if query else [])


def _keyword_score(content: str, terms: list[str], synonyms: list[str] | None = None) -> float:
    """计算核心词 + 同义词加权命中分（∈ [0, 1]）；直接命中核心词显著高于远距同义词。"""
    if not terms and not synonyms:
        return 0.0
    lowered = content.lower()
    core_hits = sum(1 for term in terms if term.lower() in lowered) if terms else 0
    core_ratio = (core_hits / len(terms)) if terms else 0.0
    syn_list = synonyms or []
    syn_hits = sum(1 for s in syn_list if s.lower() in lowered) if syn_list else 0
    syn_ratio = min(syn_hits / max(len(syn_list), 2), 1.0) if syn_list else 0.0
    if core_hits > 0:
        return min(0.85 * core_ratio + 0.15 * (1.0 if syn_hits else 0.0), 1.0)
    # 仅同义词命中时给予 0.20~0.35 兜底分，既能长尾召回又不压过精确核心词命中
    return (0.20 + 0.15 * syn_ratio) if syn_hits > 0 else 0.0


async def _load_fact_weights(session: AsyncSession, rows: list[dict[str, Any]]) -> dict[int, float]:
    """批量回查 fact 类切片的当前衰减权重 `facts.weight`（一次 SQL，零 N+1）。"""
    fact_ids = sorted(
        {
            int(row["source_id"])
            for row in rows
            if row.get("source_type") == "fact" and row.get("source_id") is not None
        }
    )
    if not fact_ids:
        return {}
    result = (
        await session.execute(select(Fact.id, Fact.weight).where(Fact.id.in_(fact_ids)))
    ).all()
    return {int(fid): max(0.0, min(float(w), 1.0)) for fid, w in result if fid is not None}


def _apply_fact_weight(base_score: float, fact_weight: float | None) -> float:
    """对 fact 结果施加平滑衰减权重调制（权重 1.0 保持原分，衰减至 0.1 降权 ~13.5%）。"""
    if fact_weight is None:
        return base_score
    clamped = max(0.0, min(fact_weight, 1.0))
    return base_score * (0.85 + 0.15 * clamped)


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


async def index_facts_batch(session: AsyncSession, facts: Sequence[Fact]) -> int:
    """批量幂等索引多条已确认事实：单次查旧切片 + 每批 20 条调用 embedding + 单事务写库。"""
    valid_facts = [
        f for f in facts if f.status == "confirmed" and f.id is not None and f.user_id is not None
    ]
    if not valid_facts:
        return 0

    fact_ids = [int(f.id) for f in valid_facts if f.id is not None]
    existing_rows = list(
        (
            await session.execute(
                select(VectorChunk)
                .where(
                    VectorChunk.source_type == "fact",
                    VectorChunk.source_id.in_(fact_ids),
                )
                .order_by(VectorChunk.id)
            )
        )
        .scalars()
        .all()
    )
    existing_by_fact: dict[int, list[VectorChunk]] = {}
    for row in existing_rows:
        existing_by_fact.setdefault(int(row.source_id), []).append(row)

    delete_fact_ids: list[int] = []
    backfill_targets: list[tuple[list[VectorChunk], list[str]]] = []
    rewrite_targets: list[tuple[Fact, list[str]]] = []
    texts_to_embed: list[str] = []
    dirty = False
    total_chunks = 0

    for fact in valid_facts:
        assert fact.id is not None
        pieces = _split(fact.content)
        existing = existing_by_fact.get(fact.id, [])
        if not pieces:
            if existing:
                delete_fact_ids.append(fact.id)
                dirty = True
            continue

        total_chunks += len(pieces)
        same_shape = (
            len(existing) == len(pieces)
            and [row.content for row in existing] == pieces
            and all(row.person_id == fact.person_id and row.scope == "memory" for row in existing)
        )
        if same_shape:
            for row in existing:
                if row.layer != fact.layer or row.category != fact.category:
                    row.layer = fact.layer
                    row.category = fact.category
                    session.add(row)
                    dirty = True
            if not all(row.embedding is not None for row in existing):
                backfill_targets.append((existing, pieces))
                texts_to_embed.extend(pieces)
            continue

        if existing:
            delete_fact_ids.append(fact.id)
        rewrite_targets.append((fact, pieces))
        texts_to_embed.extend(pieces)
        dirty = True

    # 先批量调外部向量服务（内部按 20 条/批切分），避免持数据库锁跨网络 I/O
    vectors = await embedding.embed(texts_to_embed) if texts_to_embed else None
    cursor = 0

    for existing, pieces in backfill_targets:
        if vectors is not None:
            chunk_vecs = vectors[cursor : cursor + len(pieces)]
            for row, vec in zip(existing, chunk_vecs, strict=True):
                row.embedding = vec
                session.add(row)
            dirty = True
        cursor += len(pieces)

    if delete_fact_ids:
        await session.execute(
            delete(VectorChunk).where(
                VectorChunk.source_type == "fact",
                VectorChunk.source_id.in_(delete_fact_ids),
            )
        )

    for fact, pieces in rewrite_targets:
        chunk_vecs = vectors[cursor : cursor + len(pieces)] if vectors is not None else None
        cursor += len(pieces)
        assert fact.id is not None and fact.user_id is not None
        for idx, piece in enumerate(pieces):
            session.add(
                VectorChunk(
                    user_id=fact.user_id,
                    person_id=fact.person_id,
                    scope="memory",
                    content=piece,
                    source_type="fact",
                    source_id=fact.id,
                    layer=fact.layer,
                    category=fact.category,
                    embedding=chunk_vecs[idx] if chunk_vecs is not None else None,
                )
            )

    if dirty:
        await session.commit()
    return total_chunks


async def schedule_index_facts_batch(
    user_id: int, fact_ids: Sequence[int]
) -> asyncio.Task[None] | None:
    """后台受并发护栏保护地批量向量化已确认事实（供 batch_confirm 调用，零阻塞主接口）。"""
    unique_ids = list(dict.fromkeys(int(fid) for fid in fact_ids if fid))
    if not unique_ids:
        return None

    async def _run() -> None:
        try:
            async with get_bg_semaphore():
                async with scoped_session(user_id) as session:
                    facts = list(
                        (
                            await session.execute(
                                select(Fact).where(
                                    Fact.id.in_(unique_ids),
                                    Fact.status == "confirmed",
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                    if facts:
                        await index_facts_batch(session, facts)
        except Exception as exc:  # noqa: BLE001 — 后台索引失败绝不影响确认结果
            logger.warning(
                "batch index facts failed count=%s error=%s",
                len(unique_ids),
                type(exc).__name__,
            )

    try:
        task = asyncio.create_task(_run())
    except RuntimeError:
        return None
    _INDEX_BATCH_TASKS.add(task)
    task.add_done_callback(_INDEX_BATCH_TASKS.discard)
    return task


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
    include_products: bool = False,
) -> list[dict[str, Any]]:
    """全链路分层过滤检索（支持 facts/raw_inputs/summary/products 多源联合）。

    - `RAG_ENABLED=False` 时整条检索关掉（切片仍照常写，重新打开不用回填）。
    - `query_vector` 可选：偏好推断等内部场景已有簇质心向量时可直接传入，免二次调 Embedding。
    - 向量与关键词降级两路强制共享同一套过滤条件（含 `exclude_categories` NULL 安全处理）。
    - `include_products=True` 或 `source_types` 含 `"product"` 时联合检索 `products` 在售/限定品；
      若同时指定了 `person_id`，产品路强制实时执行 M4 四道硬拦截闸门。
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

    want_products = include_products or (
        source_types is not None and "product" in source_types
    )
    chunk_source_types: Sequence[str] | None = (
        [st for st in source_types if st != "product"]
        if source_types is not None
        else None
    )
    want_chunks = chunk_source_types is None or len(chunk_source_types) > 0

    resolved_vec: list[float] | None = None
    if query_vector is not None:
        resolved_vec = [float(v) for v in query_vector]
    elif cleaned:
        vectors = await embedding.embed([cleaned])
        if vectors:
            resolved_vec = vectors[0]

    chunk_results: list[dict[str, Any]] = []
    if want_chunks:
        filter_kwargs: dict[str, Any] = {
            "person_id": person_id,
            "source_types": chunk_source_types,
            "layers": layers,
            "categories": categories,
            "exclude_categories": exclude_categories,
            "scopes": scopes,
        }
        if resolved_vec is not None:
            if cleaned:
                chunk_results = await _hybrid_search(
                    session, cleaned, resolved_vec, limit, **filter_kwargs
                )
            else:
                chunk_results = await _vector_search(
                    session, resolved_vec, limit, **filter_kwargs
                )
        else:
            chunk_results = await _keyword_search(session, cleaned, limit, **filter_kwargs)

    if not want_products:
        if cleaned and len(chunk_results) > 1 and rerank.available():
            chunk_results = await _apply_optional_rerank(cleaned, chunk_results, limit)
        return chunk_results[:limit]

    product_results = await search_products(
        session,
        cleaned,
        limit=limit,
        query_vector=resolved_vec,
        person_id=person_id,
    )
    if not want_chunks:
        if cleaned and len(product_results) > 1 and rerank.available():
            product_results = await _apply_optional_rerank(cleaned, product_results, limit)
        return product_results[:limit]

    combined = _fuse_multisource(chunk_results, product_results, limit=max(limit * 2, 10))
    if cleaned and len(combined) > 1 and rerank.available():
        combined = await _apply_optional_rerank(cleaned, combined, limit)
    return combined[:limit]


def _fuse_multisource(
    chunk_results: list[dict[str, Any]],
    product_results: list[dict[str, Any]],
    *,
    limit: int,
) -> list[dict[str, Any]]:
    """多源融合（facts/raw_inputs/summary + products）：结合基础分与 RRF 排名校准。"""
    scored: list[tuple[float, dict[str, Any]]] = []
    for rank, item in enumerate(chunk_results):
        base = float(item.get("_rank_score", item.get("score") or 0.0))
        rrf = 1.0 / (RRF_K + rank + 1)
        clean_item = {k: v for k, v in item.items() if k != "_rank_score"}
        scored.append((base + 0.15 * rrf, clean_item))
    for rank, item in enumerate(product_results):
        base = float(item.get("score") or 0.0)
        rrf = 1.0 / (RRF_K + rank + 1)
        scored.append((base + 0.15 * rrf, item))
    scored.sort(key=lambda pair: (-pair[0], int(pair[1].get("id") or 0)))
    return [item for _, item in scored[:limit]]


async def _apply_optional_rerank(
    query: str,
    candidates: list[dict[str, Any]],
    limit: int,
) -> list[dict[str, Any]]:
    """可选 Cross-Encoder 二阶段精排：超时/失败返回原序，绝不阻断检索。"""
    window = candidates[: min(len(candidates), max(limit * 2, 10))]
    docs = [str(item.get("content") or "") for item in window]
    rr_scores = await rerank.rerank_documents(query, docs, top_n=len(docs))
    if not rr_scores or len(rr_scores) != len(window):
        return candidates[:limit]

    rescored: list[tuple[float, dict[str, Any]]] = []
    for item, rr in zip(window, rr_scores, strict=True):
        prev = float(item.get("score") or 0.0)
        blended = round(0.65 * rr + 0.35 * prev, 4) if prev > 0 else round(rr, 4)
        updated = {**item, "score": blended}
        rescored.append((blended, updated))
    rescored.sort(key=lambda pair: (-pair[0], int(pair[1].get("id") or 0)))
    return [item for _, item in rescored[:limit]]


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
    """向量 + 中文 2-gram/同义词关键词 + RRF + 事实衰减权重混合排序（ARCHITECTURE §23.13）。"""
    core_terms, syn_terms = expand_query_terms(query)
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
    kw_hits = await _keyword_search(session, query, max(limit * 2, 10), **filter_kwargs)

    fact_weights = await _load_fact_weights(session, vec_hits + kw_hits)
    vec_rank = {int(row["id"]): idx for idx, row in enumerate(vec_hits)}
    kw_rank = {int(row["id"]): idx for idx, row in enumerate(kw_hits)}

    merged: dict[int, dict[str, Any]] = {}
    for row in vec_hits:
        cid = int(row["id"])
        vec_score = max(0.0, float(row.get("score") or 0.0))
        kw_score = _keyword_score(str(row.get("content") or ""), core_terms, syn_terms)
        base = HYBRID_VECTOR_WEIGHT * vec_score + HYBRID_KEYWORD_WEIGHT * kw_score
        # 双路同时命中给予轻量 RRF 加成，提升精确召回置信度
        if cid in kw_rank:
            base = min(base + 0.03 * (1.0 / (1 + kw_rank[cid] * 0.2)), 1.0)
        fw = (
            fact_weights.get(int(row["source_id"]))
            if row.get("source_type") == "fact" and row.get("source_id") is not None
            else None
        )
        final_score = round(_apply_fact_weight(base, fw), 4)
        merged[cid] = {**row, "score": final_score, "fact_weight": fw}

    for row in kw_hits:
        cid = int(row["id"])
        if cid in merged:
            continue
        kw_score = _keyword_score(str(row.get("content") or ""), core_terms, syn_terms)
        # 纯关键词补漏（如尚未补齐向量的切片）：加 RRF 信号避免被完全压死
        rrf_bonus = 1.0 / (RRF_K + kw_rank[cid] + 1)
        base = HYBRID_KEYWORD_WEIGHT * kw_score + 0.5 * rrf_bonus
        fw = (
            fact_weights.get(int(row["source_id"]))
            if row.get("source_type") == "fact" and row.get("source_id") is not None
            else None
        )
        final_score = round(_apply_fact_weight(base, fw), 4)
        merged[cid] = {**row, "score": final_score, "fact_weight": fw}

    ranked = sorted(
        merged.values(),
        key=lambda item: (
            -float(item["score"]),
            vec_rank.get(int(item["id"]), 9999),
            int(item["id"]),
        ),
    )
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

    core_terms, syn_terms = expand_query_terms(query)
    all_terms = _extract_terms(query)
    conditions = [VectorChunk.content.ilike(f"%{term}%") for term in all_terms]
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

    capped = min(max(limit, 1), _MAX_LIMIT)
    fetch_limit = min(max(capped * 4, 30), 100)
    rows = list((await session.execute(stmt.limit(fetch_limit))).scalars().all())
    if not rows:
        return []

    raw_dicts = [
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
    fact_weights = await _load_fact_weights(session, raw_dicts)

    # 按 2-gram + 同义词命中率 + 事实衰减权重排内部序；对外 score 保持 0.0（不伪造向量相似度）
    ranked_pairs: list[tuple[float, dict[str, Any]]] = []
    for item in raw_dicts:
        kw = _keyword_score(str(item["content"] or ""), core_terms, syn_terms)
        fw = (
            fact_weights.get(int(item["source_id"]))
            if item["source_type"] == "fact" and item["source_id"] is not None
            else None
        )
        rank_score = _apply_fact_weight(kw, fw)
        item["fact_weight"] = fw
        ranked_pairs.append((rank_score, item))

    ranked_pairs.sort(key=lambda pair: (-pair[0], int(pair[1]["id"] or 0)))
    return [item for _, item in ranked_pairs[:capped]]


# ── 自有产品统一 RAG 检索与单客实时推品（Unified RAG → Product Push）──────


def _product_text_overlap_score(prod: Product, query_text: str) -> float:
    """计算查询与产品文本的中文 2-gram + 私域同义词重叠分，作为关键词路与降级排序依据。"""
    q_low = (query_text or "").strip().lower()
    if not q_low:
        return 0.0
    prod_blob = product_service.product_embed_text(prod).lower()
    if not prod_blob:
        return 0.0

    core_terms, syn_terms = expand_query_terms(q_low)
    kw = _keyword_score(prod_blob, core_terms, syn_terms)
    bigrams = {
        q_low[i : i + 2]
        for i in range(len(q_low) - 1)
        if re.match(r"^[\u4e00-\u9fffA-Za-z0-9]{2}$", q_low[i : i + 2])
    }
    bg_hits = sum(1 for bg in bigrams if bg in prod_blob)
    bg_ratio = min(bg_hits / max(len(bigrams), 3), 1.0) if bigrams else 0.0
    return round(min(max(kw, 0.65 * kw + 0.35 * bg_ratio), 1.0), 4)


async def _score_live_products(
    session: AsyncSession,
    *,
    query: str,
    query_vector: Sequence[float] | None,
    profile_text: str = "",
    category: str | None = None,
    fetch_limit: int = 40,
) -> list[tuple[Product, float]]:
    """直接对 `products` 表在售/限定商品执行向量 + 关键词混合打分（不建第二套真相）。"""
    vec_scores: dict[int, float] = {}
    if query_vector:
        literal = "[" + ",".join(f"{float(v):.8f}" for v in query_vector) + "]"
        clauses = ["status IN ('active', 'seasonal')", "embedding IS NOT NULL"]
        params: dict[str, Any] = {"vector": literal, "limit": fetch_limit}
        if category and category.strip():
            clauses.append("category = :category")
            params["category"] = category.strip()
        where_sql = " AND ".join(clauses)
        vec_rows = (
            await session.execute(
                text(
                    f"""
                    SELECT id, 1 - (embedding <=> CAST(:vector AS vector)) AS score
                    FROM products
                    WHERE {where_sql}
                    ORDER BY embedding <=> CAST(:vector AS vector)
                    LIMIT :limit
                    """
                ),
                params,
            )
        ).mappings().all()
        for row in vec_rows:
            vec_scores[int(row["id"])] = max(0.0, float(row["score"] or 0.0))

    stmt = select(Product).where(Product.status.in_(product_service.LIVE_STATUSES))
    if category and category.strip():
        stmt = stmt.where(Product.category == category.strip())
    all_live = list(
        (await session.execute(stmt.order_by(Product.updated_at.desc()).limit(100)))
        .scalars()
        .all()
    )
    if not all_live:
        return []

    scored: list[tuple[Product, float]] = []
    for prod in all_live:
        if prod.id is None:
            continue
        q_kw = _product_text_overlap_score(prod, query) if query else 0.0
        p_kw = _product_text_overlap_score(prod, profile_text) if profile_text else 0.0
        if query and profile_text:
            kw = 0.65 * q_kw + 0.35 * p_kw
        else:
            kw = q_kw or p_kw
        if prod.id in vec_scores:
            base = HYBRID_VECTOR_WEIGHT * vec_scores[prod.id] + HYBRID_KEYWORD_WEIGHT * kw
        else:
            base = kw
        # 季节限定商品在语义/关键词有命中时给予轻量曝光倾斜（不压倒高相关常驻品）
        if prod.status == "seasonal" and base > 0:
            base = min(base + 0.02, 1.0)
        scored.append((prod, round(base, 4)))

    scored.sort(key=lambda pair: (-pair[1], pair[0].id or 0))
    return scored


def _product_to_rag_item(prod_dict: dict[str, Any]) -> dict[str, Any]:
    price_part = f" · {prod_dict['price_label']}" if prod_dict.get("price_label") else ""
    seasonal_part = " [季节限定]" if prod_dict.get("is_seasonal") else ""
    points_part = f"：{prod_dict['selling_points']}" if prod_dict.get("selling_points") else ""
    content = (
        f"【自有产品】{prod_dict['name']}{seasonal_part}"
        f"（{prod_dict['category']}{price_part}）{points_part}"
    )
    return {
        "id": int(prod_dict["id"]),
        "content": content,
        "source_type": "product",
        "source_id": int(prod_dict["id"]),
        "person_id": None,
        "scope": "knowledge",
        "layer": None,
        "category": prod_dict["category"],
        "score": float(prod_dict.get("score") or 0.0),
        "product_meta": {
            "product_id": int(prod_dict["id"]),
            "name": prod_dict["name"],
            "category": prod_dict["category"],
            "price_label": prod_dict.get("price_label"),
            "is_seasonal": bool(prod_dict.get("is_seasonal")),
            "selling_points": prod_dict.get("selling_points") or "",
            "scene_tags": list(prod_dict.get("scene_tags") or []),
            "target_audience": prod_dict.get("target_audience") or "",
            "avoid_taboos": list(prod_dict.get("avoid_taboos") or []),
        },
    }


async def search_products(
    session: AsyncSession,
    query: str,
    *,
    limit: int = 5,
    category: str | None = None,
    query_vector: Sequence[float] | None = None,
    person_id: int | None = None,
) -> list[dict[str, Any]]:
    """直接检索当前用户在售/限定自有产品；指定 `person_id` 时强制过 M4 四道硬闸门。"""
    if not settings.rag_enabled:
        return []
    cleaned = (query or "").strip()
    if not cleaned and query_vector is None:
        return []
    limit = min(max(limit, 1), _MAX_LIMIT)

    vec: list[float] | None = None
    if query_vector is not None:
        vec = [float(v) for v in query_vector]
    elif cleaned:
        vectors = await embedding.embed([cleaned])
        if vectors:
            vec = vectors[0]

    scored = await _score_live_products(
        session,
        query=cleaned,
        query_vector=vec,
        category=category,
        fetch_limit=max(limit * 4, 20),
    )
    if not scored:
        return []

    # 无向量时过滤完全零相关的商品（避免无关品混入语义搜索）
    if vec is None and cleaned:
        scored = [(p, s) for p, s in scored if s > 0]
        if not scored:
            return []

    if person_id is not None:
        ctx = await product_guard.load_person_guard_context(session, person_id)
        passed, _stats = product_guard.filter_products_by_guards(
            scored,
            taboos=ctx.taboos,
            confirmed_contents=ctx.confirmed_contents,
            budget_max=ctx.budget_max,
            recent_ledger_notes=ctx.recent_ledger_notes,
            dismissed_labels=ctx.dismissed_labels,
            limit=limit,
        )
        passed = await product_guard.filter_semantic_dismissed(
            passed, ctx.dismissed_labels, label_key="name"
        )
        return [_product_to_rag_item(item) for item in passed[:limit]]

    out: list[dict[str, Any]] = []
    for prod, score in scored[:limit]:
        if prod.id is None:
            continue
        out.append(
            _product_to_rag_item(
                {
                    "id": prod.id,
                    "name": prod.name,
                    "category": prod.category,
                    "price_label": product_guard.format_price_label(
                        prod.price_min, prod.price_max
                    ),
                    "is_seasonal": prod.status == "seasonal",
                    "selling_points": prod.selling_points or "",
                    "scene_tags": list(prod.scene_tags or []),
                    "target_audience": prod.target_audience or "",
                    "avoid_taboos": list(prod.avoid_taboos or []),
                    "score": score,
                }
            )
        )
    return out


def _fact_effective_weight(fact: Fact, now: datetime) -> float:
    anchor = fact.last_confirmed_at or fact.created_at
    if anchor is not None:
        anchor = anchor.replace(tzinfo=UTC) if anchor.tzinfo is None else anchor.astimezone(UTC)
    now_utc = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    half_life = (
        fact.half_life_days
        if (fact.half_life_days is not None and fact.half_life_days > 0)
        else profile_service.HALF_LIFE.get(fact.category, 180)
    )
    decayed = profile_service.compute_weight(half_life, anchor, today=now_utc.date())
    return min(max(float(fact.weight), 0.0), decayed)


def _match_evidence_facts(
    prod: Product,
    evidence_facts: list[tuple[Fact, list[float] | None, float]],
    *,
    limit: int = 3,
) -> list[Fact]:
    """为通过四道硬闸门的商品匹配最相关的真实已确认事实作为可追溯依据。"""
    scored: list[tuple[float, Fact]] = []
    for fact, fvec, weight in evidence_facts:
        content = (fact.content or "").strip()
        if not content:
            continue
        sim = 0.0
        if fvec and prod.embedding:
            sim = max(0.0, product_guard.cosine_similarity(fvec, prod.embedding))
        kw = _product_text_overlap_score(prod, content)
        cat_bonus = 0.12 if fact.category == "preference" else (
            0.08 if fact.category == "situation" else 0.02
        )
        total = 0.65 * sim + 0.35 * kw + cat_bonus + 0.08 * weight
        scored.append((total, fact))
    scored.sort(key=lambda pair: (-pair[0], pair[1].id or 0))
    # 优先取有直接语义或词面重叠的事实；若均较低仍回落最高权重偏好/画像事实，确保依据真实可追溯
    chosen = [f for s, f in scored if s > 0.18][:limit]
    if not chosen and scored:
        chosen = [scored[0][1]]
    return chosen


def _build_realtime_reason(
    prod_dict: dict[str, Any],
    evidence_facts: list[Fact],
    scene_query: str | None,
) -> str:
    fact_bits = "；".join(f.content.strip()[:40] for f in evidence_facts[:2] if f.content)
    parts: list[str] = []
    if scene_query:
        parts.append(f"贴合「{scene_query[:30]}」场景")
    if fact_bits:
        parts.append(f"结合档案记录（{fact_bits}）")
    if prod_dict.get("selling_points"):
        parts.append(f"卖点：{str(prod_dict['selling_points'])[:50]}")
    return "，".join(parts) or "结合客户已确认档案匹配"


async def recommend_products_for_person(
    session: AsyncSession,
    person_id: int,
    *,
    query: str | None = None,
    limit: int = 3,
    persona_tags: Sequence[str] | None = None,
    fusion_config: Any | None = None,
) -> dict[str, Any]:
    """统一 RAG 单客实时推品：Facts + persona_tags + Embedding + Rerank 融合，严滤 revoked。"""
    from app.services import preference_inference as pref_service

    cfg = fusion_config or pref_service.PreferenceFusionConfig()
    person = await session.get(Person, person_id)
    if person is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    resolved_persona_tags = list(
        persona_tags if persona_tags is not None else (getattr(person, "persona_tags", None) or [])
    )
    limit = min(max(limit, 1), 5)
    active_count = await product_service.count_active_products(session)
    if not settings.rag_enabled or active_count == 0:
        return {
            "person_id": person_id,
            "active_product_count": active_count,
            "items": [],
            "guard_stats": {
                "blocked_status": 0,
                "blocked_taboo": 0,
                "blocked_budget": 0,
                "blocked_recent": 0,
                "blocked_dismissed": 0,
            },
        }

    ctx = await product_guard.load_person_guard_context(session, person_id)
    now = datetime.now(UTC)

    # 只允许使用已生效且未撤销（status == 'confirmed'，明确排除 revoked）且非禁忌的事实作为正向依据
    positive_facts = [
        f
        for f in ctx.all_confirmed_facts
        if getattr(f, "status", None) == "confirmed"
        and f.category != "taboo"
        and (f.content or "").strip()
        and f.id is not None
    ]
    if not positive_facts and not (cfg.use_persona_tags and resolved_persona_tags):
        return {
            "person_id": person_id,
            "active_product_count": active_count,
            "items": [],
            "guard_stats": {
                "blocked_status": 0,
                "blocked_taboo": 0,
                "blocked_budget": 0,
                "blocked_recent": 0,
                "blocked_dismissed": 0,
            },
        }

    # 批量读取这些事实已有的向量切片（免重复调 Embedding）
    fact_ids = [int(f.id) for f in positive_facts if f.id is not None]
    vec_by_fact: dict[int, list[float]] = {}
    if cfg.use_embedding and fact_ids:
        vec_rows = (
            await session.execute(
                select(VectorChunk.source_id, VectorChunk.embedding).where(
                    VectorChunk.source_type == "fact",
                    VectorChunk.source_id.in_(fact_ids),
                    VectorChunk.embedding.is_not(None),
                )
            )
        ).all()
        for sid, vec in vec_rows:
            if sid is not None and vec and int(sid) not in vec_by_fact:
                vec_by_fact[int(sid)] = [float(v) for v in vec]

    weighted_facts: list[tuple[Fact, list[float] | None, float]] = []
    for fact in positive_facts:
        eff = _fact_effective_weight(fact, now)
        weighted_facts.append((fact, vec_by_fact.get(int(fact.id or 0)), eff))

    def _cat_rank(category: str) -> int:
        if category == "preference":
            return 0
        if category == "situation":
            return 1
        return 2

    weighted_facts.sort(key=lambda item: (_cat_rank(item[0].category), -item[2], item[0].id or 0))

    cleaned_query = (query or "").strip()
    top_profile_texts = [item[0].content.strip() for item in weighted_facts[:6]]
    persona_hint = " ".join(resolved_persona_tags) if cfg.use_persona_tags else ""
    combined_query = " ".join(
        part for part in [cleaned_query, persona_hint, *top_profile_texts] if part
    ).strip()

    # 构造查询向量（受 fusion_config.use_embedding 控制，供 Phase 2 多组件横评切换）
    query_vec: list[float] | None = None
    if cfg.use_embedding and embedding.available() and combined_query:
        embed_inputs = [cleaned_query] if cleaned_query else [combined_query]
        vecs = await embedding.embed(embed_inputs)
        if vecs:
            query_vec = vecs[0]

    pref_vecs = (
        [
            (vec, max(w, 0.1))
            for f, vec, w in weighted_facts
            if vec is not None and f.category in ("preference", "situation")
        ]
        if cfg.use_embedding
        else []
    )
    if pref_vecs:
        dim = len(pref_vecs[0][0])
        acc = [0.0] * dim
        for vec, w in pref_vecs:
            for idx in range(dim):
                acc[idx] += w * vec[idx]
        norm = sum(v * v for v in acc) ** 0.5
        if norm > 0:
            profile_vec = [v / norm for v in acc]
            if query_vec is None:
                query_vec = profile_vec
            elif cleaned_query:
                fused = [
                    0.6 * qv + 0.4 * pv for qv, pv in zip(query_vec, profile_vec, strict=True)
                ]
                fnorm = sum(v * v for v in fused) ** 0.5
                if fnorm > 0:
                    query_vec = [v / fnorm for v in fused]

    profile_text = " ".join(part for part in [persona_hint, *top_profile_texts] if part).strip()
    scored_products = await _score_live_products(
        session,
        query=cleaned_query,
        profile_text=profile_text,
        query_vector=query_vec,
        fetch_limit=max(limit * 6, 30),
    )
    prod_model_map = {p.id: p for p, _ in scored_products if p.id is not None}

    passed, guard_stats = product_guard.filter_products_by_guards(
        scored_products,
        taboos=ctx.taboos,
        confirmed_contents=ctx.confirmed_contents,
        budget_max=ctx.budget_max,
        recent_ledger_notes=ctx.recent_ledger_notes,
        dismissed_labels=ctx.dismissed_labels,
        limit=max(limit * 3, 12),
    )
    passed = await product_guard.filter_semantic_dismissed(
        passed, ctx.dismissed_labels, label_key="name"
    )

    # 可选 Cross-Encoder Rerank 二阶段打分（受 fusion_config.use_rerank 控制）
    rerank_scores: dict[int, float] = {}
    if cfg.use_rerank and rerank.available() and len(passed) > 1 and combined_query:
        docs = [
            f"{it.get('name', '')} {it.get('category', '')} {it.get('selling_points', '')}"
            for it in passed
        ]
        rr_list = await rerank.rerank_documents(combined_query[:400], docs, top_n=len(docs))
        if rr_list and len(rr_list) == len(passed):
            for it, rr_val in zip(passed, rr_list, strict=True):
                rerank_scores[int(it["id"])] = float(rr_val)

    _season_name, active_kws, _boost = pref_service.active_seasonal_context()
    items: list[dict[str, Any]] = []
    for cand in passed:
        pid = int(cand["id"])
        model = prod_model_map.get(pid)
        if model is None:
            continue
        ev_facts = _match_evidence_facts(model, weighted_facts, limit=3) if weighted_facts else []
        ev_ids = [int(f.id) for f in ev_facts if f.id is not None]
        ev_snippets = [f.content.strip()[:80] for f in ev_facts if (f.content or "").strip()]
        personal_fact_evidences = [
            {
                "fact_id": int(f.id),
                "category": f.category,
                "content": f.content.strip()[:80],
            }
            for f in ev_facts
            if f.id is not None and (f.content or "").strip()
        ]
        scene_tags_str = " ".join(str(t) for t in (cand.get("scene_tags") or []))
        prod_blob = (
            f"{cand.get('name', '')} {cand.get('selling_points', '')} "
            f"{scene_tags_str} {cand.get('target_audience', '')}"
        )
        if cfg.use_persona_tags and resolved_persona_tags:
            persona_prior_score, persona_tag_evidences = pref_service.compute_persona_prior_score(
                resolved_persona_tags, prod_blob, category=str(cand.get("category") or "")
            )
        else:
            persona_prior_score, persona_tag_evidences = 0.0, []

        # 无个人事实依据且无人群标签先验依据 → 绝不编造推荐理由
        if not personal_fact_evidences and not persona_tag_evidences:
            continue

        fact_score = (
            min(1.0, max(_product_text_overlap_score(model, f.content) for f in ev_facts))
            if ev_facts
            else 0.0
        )
        semantic_score = float(cand.get("score") or 0.0) if cfg.use_embedding else 0.0
        rr_score = rerank_scores.get(pid) if rerank_scores else None
        is_seasonal_hit = bool(active_kws) and (
            bool(cand.get("is_seasonal")) or any(kw in prod_blob for kw in active_kws)
        )
        neg_penalty = pref_service._compute_negative_feedback_penalty(
            prod_blob,
            ctx.dismissed_labels,
            step1=cfg.negative_feedback_step1,
            step2=cfg.negative_feedback_step2,
        )
        fused_res = pref_service.fuse_preference_scores(
            personal_fact_score=fact_score,
            persona_prior_score=persona_prior_score,
            semantic_score=semantic_score,
            rerank_score=rr_score,
            seasonal_bonus=cfg.seasonal_boost if is_seasonal_hit else 0.0,
            negative_feedback_penalty=neg_penalty,
            personal_fact_evidences=personal_fact_evidences,
            persona_tag_evidences=persona_tag_evidences,
            config=cfg,
        )
        reason_parts = [_build_realtime_reason(cand, ev_facts, cleaned_query or None)]
        if persona_tag_evidences:
            reason_parts.append(persona_tag_evidences[0]["reason"])

        items.append(
            {
                "id": pid,
                "kind": "product",
                "product_id": pid,
                "label": cand["name"],
                "category": cand["category"],
                "price_label": cand.get("price_label"),
                "is_seasonal": bool(cand.get("is_seasonal")),
                "reason": "；".join(p for p in reason_parts if p),
                "evidence_fact_ids": ev_ids,
                "evidence_snippets": ev_snippets,
                "personal_fact_evidences": fused_res["personal_fact_evidences"],
                "persona_tag_evidences": fused_res["persona_tag_evidences"],
                "score_breakdown": fused_res["score_breakdown"],
                "confidence": fused_res["final_score"],
                "source": "realtime_rag",
            }
        )

    items.sort(key=lambda x: (-float(x["confidence"]), int(x["product_id"])))
    return {
        "person_id": person_id,
        "active_product_count": active_count,
        "items": items[:limit],
        "guard_stats": guard_stats,
    }


async def search_for_user(
    session: AsyncSession,
    query: str,
    *,
    limit: int = 10,
    person_id: int | None = None,
    source_types: Sequence[str] | None = None,
    layers: Sequence[str] | None = None,
    categories: Sequence[str] | None = None,
    exclude_categories: Sequence[str] | None = None,
    include_products: bool = True,
) -> list[dict[str, Any]]:
    """用户侧全局分层检索：在 `rag.search` 基础上批量补全人物昵称与原图/事实溯源锚点（零 N+1）。"""
    hits = await search(
        session,
        query,
        limit=limit,
        person_id=person_id,
        source_types=source_types,
        layers=layers,
        categories=categories,
        exclude_categories=exclude_categories,
        include_products=include_products,
    )
    if not hits:
        return []

    person_ids = {int(h["person_id"]) for h in hits if h.get("person_id") is not None}
    fact_ids = {
        int(h["source_id"])
        for h in hits
        if h.get("source_type") == "fact" and h.get("source_id") is not None
    }
    direct_raw_ids = {
        int(h["source_id"])
        for h in hits
        if h.get("source_type") == "raw_input" and h.get("source_id") is not None
    }

    nick_map: dict[int, str] = {}
    if person_ids:
        rows = (
            await session.execute(
                select(Person.id, Person.nickname).where(Person.id.in_(person_ids))
            )
        ).all()
        nick_map = {int(pid): str(nick) for pid, nick in rows if pid is not None}

    fact_source_map: dict[int, tuple[str, int | None]] = {}
    if fact_ids:
        frows = (
            await session.execute(
                select(Fact.id, Fact.source_type, Fact.source_id).where(Fact.id.in_(fact_ids))
            )
        ).all()
        for fid, fst, fsid in frows:
            if fid is not None:
                fact_source_map[int(fid)] = (str(fst), int(fsid) if fsid is not None else None)
                if fst == "screenshot" and fsid is not None:
                    direct_raw_ids.add(int(fsid))

    raw_has_image: set[int] = set()
    if direct_raw_ids:
        rrows = (
            await session.execute(
                select(RawInput.id, RawInput.kind, RawInput.file_path).where(
                    RawInput.id.in_(direct_raw_ids)
                )
            )
        ).all()
        raw_has_image = {
            int(rid)
            for rid, rkind, rpath in rrows
            if rid is not None and rkind == "screenshot" and bool(rpath)
        }

    enriched: list[dict[str, Any]] = []
    for item in hits:
        out = dict(item)
        pid = out.get("person_id")
        stype = out.get("source_type")
        sid = out.get("source_id")
        out["person_nickname"] = nick_map.get(int(pid)) if pid is not None else None
        out["fact_id"] = int(sid) if stype == "fact" and sid is not None else None
        raw_id: int | None = None
        if stype == "raw_input" and sid is not None:
            raw_id = int(sid)
        elif stype == "fact" and sid is not None:
            fst, fsid = fact_source_map.get(int(sid), ("manual", None))
            if fst in ("screenshot", "text") and fsid is not None:
                raw_id = fsid
        out["raw_input_id"] = raw_id
        out["thumb_url"] = (
            f"/api/raw-inputs/{raw_id}/file"
            if (raw_id is not None and raw_id in raw_has_image)
            else None
        )
        enriched.append(out)
    return enriched
