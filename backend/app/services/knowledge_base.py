"""Knowledge Base 2.0：租户私有知识库解析、标题路径语义切片、双路 BM25+pgvector RRF 检索、
重排挂钩、上下文压缩与四道硬禁忌/安全闸门。

硬规则遵守：
  - 绝不 import fastapi（可完全脱离 HTTP 单测）
  - 所有数据库查询走 PostgreSQL RLS，绝不写 `where user_id`
  - 日志绝不打印文档正文或人名，仅记录 `doc_id` / `chunk_count` / `person_id`
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import math
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.knowledge_base import KnowledgeChunk, KnowledgeDoc
from app.models.person import Person
from app.services import embedding, metering, product_guard, rag, rerank

logger = logging.getLogger(__name__)

ALLOWED_DOC_TYPES: frozenset[str] = frozenset({"markdown", "txt", "csv", "pdf"})
KB_CHUNK_SIZE = 420
KB_CHUNK_OVERLAP = 60
KB_RRF_K = 60
KB_BM25_K1 = 1.5
KB_BM25_B = 0.75
KB_MAX_LIMIT = 20

_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_TXT_HEADING_RE = re.compile(
    r"^(?:第[一二三四五六七八九十百0-9]+[章节部分篇]\s*.*|[一二三四五六七八九十]+、.+|【[^】]{2,30}】)$"
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?\n])")
_PRICE_RE = re.compile(r"(?:¥|￥|售价|价格|定价)\s*(\d+(?:\.\d{1,2})?)|(\d+(?:\.\d{1,2})?)\s*元")
_DISCONTINUED_RE = re.compile(
    r"(已下架|停止供应|已停产|已停售|已作废|已废弃|暂不对外推荐|下架商品)"
)
_TOKEN_BIGRAM_RE = re.compile(r"^[\u4e00-\u9fffA-Za-z0-9]{2}$")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_PDF_LITERAL_RE = re.compile(r"\(([^()]{2,500})\)")
# 仅剥离正向「适合/专为/面向 控糖/戒糖/减糖/低糖」说明语；
# 严禁跨越「不适合/但」或剥离「过敏/乳糖不耐」
_SAFE_SUITABILITY_RE = re.compile(
    r"(?<![不别勿非])(?:适合|专为|面向)(?:控糖|戒糖|减糖|低糖)"
    r"(?:[与和及、](?:控糖|戒糖|减糖|低糖))*(?=人群|食用|饮用|使用|者|的|[，。；;、与和及\s]|$)"
)
_LEDGER_PREFIX_RE = re.compile(
    r"^(?:去年|今年|前年|上次|之前|最近|中秋|春节|端午|生日|国庆|元旦|已经|已送|送过|送了|买过|买了)+"
)


@dataclass(slots=True)
class ParsedChunk:
    """标题路径语义切分后的单块切片。"""

    chunk_index: int
    heading_path: str
    content: str
    content_hash: str


def compute_content_hash(heading_path: str, content: str) -> str:
    """计算切片内容稳定 SHA-256 指纹（含标题路径，便于增量去重）。"""
    raw = f"{heading_path.strip()}\n{content.strip()}".encode()
    return hashlib.sha256(raw).hexdigest()


def extract_text_from_document(
    *,
    doc_type: str,
    content: str | None = None,
    raw_bytes: bytes | None = None,
) -> str:
    """按文档类型安全抽取纯文本（支持 markdown / txt / csv / pdf）。"""
    dtype = (doc_type or "markdown").strip().lower()
    if dtype not in ALLOWED_DOC_TYPES:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"不支持的知识库文档类型：{dtype}",
            status_code=400,
        )
    if content is not None and content.strip():
        return content.replace("\r\n", "\n").replace("\r", "\n").strip()

    if not raw_bytes:
        raise AppError(ErrorCode.VALIDATION_ERROR, "文档内容不能为空", status_code=400)

    if dtype == "pdf":
        # 优先使用 pypdf（若运行环境已安装）；否则安全回退到可读文本提取
        try:
            from pypdf import PdfReader  # type: ignore[import-not-found]

            reader = PdfReader(io.BytesIO(raw_bytes))
            pages = [page.extract_text() or "" for page in reader.pages]
            extracted = "\n\n".join(p.strip() for p in pages if p.strip()).strip()
            if extracted:
                return extracted
        except Exception:  # noqa: BLE001 - 无 pypdf 或纯文本测试样本走安全兜底
            pass
        decoded = raw_bytes.decode("utf-8", errors="ignore")
        if decoded.startswith("%PDF"):
            literals = [
                m.group(1).replace("\\n", "\n").strip()
                for m in _PDF_LITERAL_RE.finditer(decoded)
                if m.group(1).strip()
            ]
            if literals:
                return "\n".join(literals)
        cleaned = decoded.replace("\r\n", "\n").strip()
        if cleaned:
            return cleaned
        raise AppError(ErrorCode.UNPROCESSABLE, "未能从 PDF 提取有效文本", status_code=422)

    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text_val = raw_bytes.decode(enc).replace("\r\n", "\n").replace("\r", "\n").strip()
            if text_val:
                return text_val
        except UnicodeDecodeError:
            continue
    raise AppError(ErrorCode.UNPROCESSABLE, "文档编码无法识别，请使用 UTF-8", status_code=422)


def _split_section_body(body: str, *, chunk_size: int, overlap: int) -> list[str]:
    """在同一标题段落内按句末标点切分，保持语义完整。"""
    chunk_size = max(1, chunk_size)
    overlap = max(0, min(overlap, chunk_size - 1))
    cleaned = "\n".join(line.strip() for line in body.splitlines() if line.strip()).strip()
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]

    chunks: list[str] = []
    start = 0
    while start < len(cleaned):
        end = min(start + chunk_size, len(cleaned))
        if end < len(cleaned):
            window = cleaned[start:end]
            matches = [m.end() for m in re.finditer(r"[。！？!?\n]", window)]
            if matches and matches[-1] > overlap:
                end = start + matches[-1]
        piece = cleaned[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(cleaned):
            break
        start = end - overlap if (end - start) > overlap else end
    return chunks


def _chunk_markdown(
    text_val: str, *, title: str, chunk_size: int, overlap: int
) -> list[ParsedChunk]:
    """按 Markdown `#` 标题层级栈切分，完整保留 `文档 > 一级 > 二级 > 三级` 标题路径。"""
    stack: list[tuple[int, str]] = []
    sections: list[tuple[str, list[str]]] = []
    current_lines: list[str] = []

    def _current_path() -> str:
        parts = [title.strip()] if title.strip() else []
        for _, heading in stack:
            if not parts or parts[-1] != heading:
                parts.append(heading)
        return " > ".join(parts)

    def _flush() -> None:
        if current_lines:
            sections.append((_current_path(), list(current_lines)))
            current_lines.clear()

    for raw_line in text_val.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = _MD_HEADING_RE.match(line)
        if m:
            _flush()
            level = len(m.group(1))
            heading = m.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, heading))
        else:
            current_lines.append(line)
    _flush()

    parsed: list[ParsedChunk] = []
    idx = 0
    for heading_path, lines in sections:
        body = "\n".join(lines)
        for piece in _split_section_body(body, chunk_size=chunk_size, overlap=overlap):
            parsed.append(
                ParsedChunk(
                    chunk_index=idx,
                    heading_path=heading_path[:500],
                    content=piece,
                    content_hash=compute_content_hash(heading_path, piece),
                )
            )
            idx += 1
    return parsed


def _chunk_csv(text_val: str, *, title: str, chunk_size: int) -> list[ParsedChunk]:
    """按 CSV 行结构化切分，自动识别分类/系列列生成可读 `heading_path`。"""
    reader = csv.reader(io.StringIO(text_val))
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        return []
    headers = [h.strip() for h in rows[0]]
    data_rows = rows[1:] if len(rows) > 1 else rows
    category_col = next(
        (
            i
            for i, h in enumerate(headers)
            if any(k in h for k in ("分类", "类目", "系列", "category", "section"))
        ),
        None,
    )

    parsed: list[ParsedChunk] = []
    idx = 0
    buf_lines: list[str] = []
    buf_path = f"{title} > 表格"

    def _flush_csv() -> None:
        nonlocal idx
        if not buf_lines:
            return
        body = "\n".join(buf_lines)
        parsed.append(
            ParsedChunk(
                chunk_index=idx,
                heading_path=buf_path[:500],
                content=body,
                content_hash=compute_content_hash(buf_path, body),
            )
        )
        idx += 1
        buf_lines.clear()

    for row_num, row in enumerate(data_rows, start=1):
        pairs = [
            f"{headers[i] if i < len(headers) and headers[i] else f'列{i + 1}'}: {cell.strip()}"
            for i, cell in enumerate(row)
            if cell.strip()
        ]
        if not pairs:
            continue
        row_text = "；".join(pairs)
        cat_name = (
            row[category_col].strip()
            if category_col is not None and category_col < len(row) and row[category_col].strip()
            else f"第 {row_num} 行"
        )
        row_path = f"{title} > {cat_name}"
        if buf_lines and (
            row_path != buf_path or sum(len(x) for x in buf_lines) + len(row_text) > chunk_size
        ):
            _flush_csv()
        buf_path = row_path
        buf_lines.append(row_text)
    _flush_csv()
    return parsed


def _chunk_plain_text(
    text_val: str, *, title: str, chunk_size: int, overlap: int
) -> list[ParsedChunk]:
    """按中文小节标题（第X章 / 一、 / 【...】）或自然段切分 TXT/PDF 文本。"""
    current_heading = title.strip() or "正文"
    sections: list[tuple[str, list[str]]] = []
    buf: list[str] = []

    def _flush() -> None:
        if buf:
            sections.append((current_heading, list(buf)))
            buf.clear()

    for raw_line in text_val.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if len(line) <= 40 and _TXT_HEADING_RE.match(line):
            _flush()
            current_heading = f"{title} > {line}" if title.strip() else line
        else:
            buf.append(line)
    _flush()

    parsed: list[ParsedChunk] = []
    idx = 0
    for heading_path, lines in sections:
        body = "\n".join(lines)
        for piece in _split_section_body(body, chunk_size=chunk_size, overlap=overlap):
            parsed.append(
                ParsedChunk(
                    chunk_index=idx,
                    heading_path=heading_path[:500],
                    content=piece,
                    content_hash=compute_content_hash(heading_path, piece),
                )
            )
            idx += 1
    return parsed


def chunk_document(
    *,
    title: str,
    content: str,
    doc_type: str = "markdown",
    chunk_size: int = KB_CHUNK_SIZE,
    overlap: int = KB_CHUNK_OVERLAP,
) -> list[ParsedChunk]:
    """统一入口：将私有文档切分为携带 `heading_path` 与 `content_hash` 的语义切片。"""
    dtype = (doc_type or "markdown").strip().lower()
    if dtype == "csv":
        return _chunk_csv(content, title=title, chunk_size=chunk_size)
    if dtype == "markdown":
        return _chunk_markdown(content, title=title, chunk_size=chunk_size, overlap=overlap)
    return _chunk_plain_text(content, title=title, chunk_size=chunk_size, overlap=overlap)


def _tokenize_for_bm25(text_val: str) -> list[str]:
    """中文 2-gram + 英文数字词 + 核心检索词混合分词，兼顾精确词与长尾词。"""
    low = (text_val or "").lower()
    tokens: list[str] = []
    core, synonyms = rag.expand_query_terms(text_val)
    tokens.extend(t.lower() for t in core)
    tokens.extend(t.lower() for t in synonyms)
    for i in range(max(len(low) - 1, 0)):
        bg = low[i : i + 2]
        if _TOKEN_BIGRAM_RE.match(bg):
            tokens.append(bg)
    # 补充高频中文核心实词单字（如 茶/礼/糖/酒/票/猫），防止「喝茶 vs 泡茶」2-gram 零交集
    for ch in _CJK_CHAR_RE.findall(low):
        if ch in {"茶", "礼", "糖", "酒", "辣", "奶", "猫", "票", "赔", "价", "睡", "杯"}:
            tokens.append(ch)
    return tokens


def bm25_score_chunks(
    query: str,
    candidates: Sequence[dict[str, Any]],
) -> dict[int, float]:
    """纯 Python Okapi BM25 词面打分（对 `heading_path` 命中给予 1.8x 权重加成）。"""
    if not candidates:
        return {}
    core_terms, synonym_terms = rag.expand_query_terms(query)
    q_tokens = _tokenize_for_bm25(query)
    if not q_tokens:
        return {}

    doc_tokens: list[tuple[int, list[str], str]] = []
    df: Counter[str] = Counter()
    for item in candidates:
        cid = int(item["id"])
        heading = str(item.get("heading_path") or "")
        body = str(item.get("content") or "")
        # heading_path 重复注入一次实现结构化标题加权
        toks = _tokenize_for_bm25(f"{heading} {heading} {body}")
        doc_tokens.append((cid, toks, heading.lower()))
        for tok in set(toks):
            df[tok] += 1

    n_docs = len(doc_tokens)
    avgdl = max(sum(len(toks) for _, toks, _ in doc_tokens) / max(n_docs, 1), 1.0)
    unique_q = list(dict.fromkeys(q_tokens))
    core_lower = [t.lower() for t in core_terms]
    syn_lower = [t.lower() for t in synonym_terms]

    scores: dict[int, float] = {}
    for cid, toks, heading_low in doc_tokens:
        tf = Counter(toks)
        dl = max(len(toks), 1)
        score = 0.0
        for qt in unique_q:
            freq = tf.get(qt, 0)
            if freq <= 0:
                continue
            idf = math.log(1.0 + (n_docs - df[qt] + 0.5) / (df[qt] + 0.5))
            denom = freq + KB_BM25_K1 * (1.0 - KB_BM25_B + KB_BM25_B * dl / avgdl)
            score += idf * (freq * (KB_BM25_K1 + 1.0)) / max(denom, 1e-9)

        # 标题路径精确命中核心词或同义词时给予额外加成
        heading_hits = sum(1 for t in core_lower if t and t in heading_low)
        syn_hits = sum(1 for t in syn_lower if t and t in heading_low)
        if heading_hits or syn_hits:
            score *= 1.0 + min(0.8, 0.35 * heading_hits + 0.15 * syn_hits)

        if score > 0.0:
            scores[cid] = round(score, 6)
    return scores


def fuse_bm25_and_vector_rrf(
    bm25_scores: dict[int, float],
    vector_scores: dict[int, float],
    *,
    w_vector: float = 0.65,
    w_bm25: float = 0.35,
    rrf_k: int = KB_RRF_K,
) -> dict[int, float]:
    """双路 BM25 + pgvector 倒数排名融合（Reciprocal Rank Fusion）。"""
    bm25_order = [cid for cid, _ in sorted(bm25_scores.items(), key=lambda kv: -kv[1])]
    vec_order = [cid for cid, _ in sorted(vector_scores.items(), key=lambda kv: -kv[1])]
    bm25_rank = {cid: idx + 1 for idx, cid in enumerate(bm25_order)}
    vec_rank = {cid: idx + 1 for idx, cid in enumerate(vec_order)}

    fused: dict[int, float] = {}
    for cid in set(bm25_rank) | set(vec_rank):
        score = 0.0
        if cid in vec_rank:
            score += w_vector / (rrf_k + vec_rank[cid])
        if cid in bm25_rank:
            score += w_bm25 / (rrf_k + bm25_rank[cid])
        # 双路同时命中给予轻量一致性加成
        if cid in vec_rank and cid in bm25_rank:
            score *= 1.15
        fused[cid] = round(score, 6)
    return fused


def compress_chunk_context(
    *,
    heading_path: str,
    content: str,
    query: str,
    max_chars: int = 220,
) -> str:
    """上下文压缩：保留完整标题路径，仅提取最贴合查询的句子片段，减少 Token 浪费。"""
    prefix = f"[{heading_path}] " if heading_path.strip() else ""
    body = " ".join(content.split())
    budget = max(40, max_chars - len(prefix))
    if len(body) <= budget:
        return f"{prefix}{body}"

    core_terms, synonym_terms = rag.expand_query_terms(query)
    terms = [t.lower() for t in (*core_terms, *synonym_terms) if t]
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(body) if s.strip()]
    if len(sentences) <= 1:
        return f"{prefix}{body[:budget]}…"

    ranked: list[tuple[int, int, str]] = []
    for idx, sent in enumerate(sentences):
        low = sent.lower()
        hits = sum(2 if t in low else 0 for t in terms)
        ranked.append((hits, -idx, sent))
    ranked.sort(key=lambda item: (-item[0], -item[1]))

    selected_indices: list[int] = []
    used = 0
    for _, neg_idx, sent in ranked:
        if used + len(sent) > budget and selected_indices:
            continue
        selected_indices.append(-neg_idx)
        used += len(sent)
        if used >= budget:
            break
    selected_indices.sort()
    snippet = "".join(sentences[i] for i in selected_indices)
    if len(snippet) > budget:
        snippet = snippet[:budget] + "…"
    return f"{prefix}{snippet}"


def _extract_max_price(text_val: str) -> Decimal | None:
    prices: list[Decimal] = []
    for m in _PRICE_RE.finditer(text_val or ""):
        raw = m.group(1) or m.group(2)
        if not raw:
            continue
        try:
            val = Decimal(raw)
            if val > 0:
                prices.append(val)
        except Exception:  # noqa: BLE001
            continue
    return max(prices) if prices else None


def apply_kb_safety_gates(
    candidates: Sequence[dict[str, Any]],
    *,
    taboos: Sequence[str] = (),
    confirmed_contents: Sequence[str] = (),
    budget_max: Decimal | float | int | None = None,
    recent_ledger_notes: Sequence[str] = (),
    dismissed_labels: Sequence[str] = (),
    limit: int = 6,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """知识库检索四道硬安全闸门（与 Keeper M4 闸门保持 100% 一致）：
      ① 状态闸门：过滤非 ready 文档与已下架/停产/作废章节；
      ② 禁忌硬碰撞闸门：命中个人过敏/禁忌或隐性冲突（坚果/控糖/养猫精油/孕期酒精等）100% 剔除；
      ③ 预算闸门：当切片标价最低价 > budget_max * 1.5 时剔除；
      ④ 防重与负反馈闸门：剔除已明确否定（dismissed）或近 1 年已送同款，及重复 content_hash。
    """
    stats = {
        "total_candidates": len(candidates),
        "blocked_status": 0,
        "blocked_taboo": 0,
        "blocked_budget": 0,
        "blocked_feedback": 0,
    }
    budget_limit: Decimal | None = None
    if budget_max is not None:
        budget_limit = Decimal(str(budget_max)) * product_guard.BUDGET_OVERFLOW_RATIO

    negative_terms = [
        t.strip().lower()
        for t in (*dismissed_labels, *recent_ledger_notes)
        if t and len(t.strip()) >= 2
    ]
    seen_hashes: set[str] = set()
    passed: list[dict[str, Any]] = []

    for item in candidates:
        doc_status = str(item.get("doc_status") or "ready")
        heading = str(item.get("heading_path") or "")
        content = str(item.get("content") or "")
        combined = f"{heading} {content}"

        # 闸门 ①：状态与下架/停产硬隔离
        if doc_status != "ready" or _DISCONTINUED_RE.search(combined):
            stats["blocked_status"] += 1
            continue

        # 闸门 ②：禁忌硬碰撞（复用 product_guard.violates_taboo，剥离「适合控糖人群」等合规说明词）
        if (taboos or confirmed_contents) and product_guard.violates_taboo(
            _SAFE_SUITABILITY_RE.sub("", heading),
            _SAFE_SUITABILITY_RE.sub("", content),
            item.get("avoid_taboos") or [],
            taboos,
            confirmed_contents,
        ):
            stats["blocked_taboo"] += 1
            continue

        # 闸门 ③：预算上限硬拦截（取切片内最高单价/标价，防止低价体验装掩盖高价正装）
        if budget_limit is not None:
            max_price = _extract_max_price(combined)
            if max_price is not None and max_price > budget_limit:
                stats["blocked_budget"] += 1
                continue

        # 闸门 ④：防重与负反馈拦截（dismissed / 近一年同款 / content_hash 去重）
        low_blob = combined.lower()
        hit_negative = False
        for term in negative_terms:
            cleaned_term = _LEDGER_PREFIX_RE.sub("", term).strip()
            probe = cleaned_term if len(cleaned_term) >= 2 else term
            if probe in low_blob:
                hit_negative = True
                break
            # 对 4 字以上历史赠礼摘要做 4-gram 重叠检测，防止同款变体漏拦
            if len(probe) >= 4 and any(
                probe[i : i + 4] in low_blob for i in range(len(probe) - 3)
            ):
                hit_negative = True
                break
        if hit_negative:
            stats["blocked_feedback"] += 1
            continue

        chash = str(item.get("content_hash") or "")
        if chash and chash in seen_hashes:
            stats["blocked_feedback"] += 1
            continue
        if chash:
            seen_hashes.add(chash)

        passed.append(item)
        if len(passed) >= limit:
            break

    return passed, stats


def search_chunks_offline(
    *,
    query: str,
    chunks: Sequence[dict[str, Any]],
    query_embedding: Sequence[float] | None = None,
    limit: int = 5,
    taboos: Sequence[str] = (),
    confirmed_contents: Sequence[str] = (),
    budget_max: Decimal | float | int | None = None,
    recent_ledger_notes: Sequence[str] = (),
    dismissed_labels: Sequence[str] = (),
    rerank_fn: Callable[[str, list[str]], list[float] | None] | None = None,
    max_snippet_chars: int = 220,
) -> dict[str, Any]:
    """离线双路 BM25 + 向量 RRF 检索 + 可选重排 + 四闸门 + 上下文压缩（单测与 eval 复用）。"""
    safe_limit = max(1, min(int(limit), KB_MAX_LIMIT))
    bm25_scores = bm25_score_chunks(query, chunks)

    vector_scores: dict[int, float] = {}
    if query_embedding is not None:
        for item in chunks:
            emb = item.get("embedding")
            if emb:
                sim = product_guard.cosine_similarity(query_embedding, emb)
                if sim > 0.0:
                    vector_scores[int(item["id"])] = round(sim, 6)

    if vector_scores and bm25_scores:
        fused = fuse_bm25_and_vector_rrf(bm25_scores, vector_scores)
        mode = "hybrid_rrf"
    elif vector_scores:
        fused = fuse_bm25_and_vector_rrf({}, vector_scores, w_vector=1.0, w_bm25=0.0)
        mode = "vector_only"
    else:
        fused = fuse_bm25_and_vector_rrf(bm25_scores, {}, w_vector=0.0, w_bm25=1.0)
        mode = "bm25_only"

    by_id = {int(c["id"]): dict(c) for c in chunks}
    ranked_ids = [cid for cid, _ in sorted(fused.items(), key=lambda kv: -kv[1])]
    ranked_candidates: list[dict[str, Any]] = []
    for cid in ranked_ids[: max(safe_limit * 4, 20)]:
        row = by_id[cid]
        row["bm25_score"] = bm25_scores.get(cid, 0.0)
        row["vector_score"] = vector_scores.get(cid, 0.0)
        row["rrf_score"] = fused[cid]
        row["score"] = fused[cid]
        ranked_candidates.append(row)

    # 可选二阶段重排挂钩（rerank_fn 返回 None 时静默回退）
    reranked = False
    if rerank_fn is not None and len(ranked_candidates) > 1:
        doc_texts = [
            f"{c.get('heading_path', '')}\n{c.get('content', '')}" for c in ranked_candidates
        ]
        rr_scores = rerank_fn(query, doc_texts)
        if rr_scores is not None and len(rr_scores) == len(ranked_candidates):
            max_rrf = max((float(c["rrf_score"]) for c in ranked_candidates), default=0.0)
            for cand, rscore in zip(ranked_candidates, rr_scores, strict=True):
                rrf_norm = (float(cand["rrf_score"]) / max_rrf) if max_rrf > 0.0 else 0.0
                cand["rerank_score"] = round(float(rscore), 4)
                cand["score"] = round(0.45 * rrf_norm + 0.55 * float(rscore), 6)
            ranked_candidates.sort(key=lambda c: -float(c["score"]))
            reranked = True

    safe_hits, gate_stats = apply_kb_safety_gates(
        ranked_candidates,
        taboos=taboos,
        confirmed_contents=confirmed_contents,
        budget_max=budget_max,
        recent_ledger_notes=recent_ledger_notes,
        dismissed_labels=dismissed_labels,
        limit=safe_limit,
    )

    items: list[dict[str, Any]] = []
    for hit in safe_hits:
        heading = str(hit.get("heading_path") or "")
        content = str(hit.get("content") or "")
        items.append(
            {
                "id": int(hit["id"]),
                "doc_id": int(hit.get("doc_id") or 0),
                "doc_title": str(hit.get("doc_title") or ""),
                "chunk_index": int(hit.get("chunk_index") or 0),
                "heading_path": heading,
                "content": content,
                "compressed_context": compress_chunk_context(
                    heading_path=heading,
                    content=content,
                    query=query,
                    max_chars=max_snippet_chars,
                ),
                "score": round(float(hit.get("score") or 0.0), 6),
                "bm25_score": round(float(hit.get("bm25_score") or 0.0), 4),
                "vector_score": round(float(hit.get("vector_score") or 0.0), 4),
            }
        )

    return {
        "query": query,
        "mode": mode,
        "reranked": reranked,
        "items": items,
        "gate_stats": gate_stats,
    }


async def list_knowledge_docs(session: AsyncSession) -> list[KnowledgeDoc]:
    """列出当前租户私有知识库文档（RLS 自动隔离）。"""
    rows = (
        await session.execute(select(KnowledgeDoc).order_by(KnowledgeDoc.created_at.desc()))
    ).scalars().all()
    return list(rows)


async def create_knowledge_doc(
    session: AsyncSession,
    *,
    user_id: int,
    title: str,
    content: str | None = None,
    doc_type: str = "markdown",
    source_filename: str | None = None,
    raw_bytes: bytes | None = None,
) -> KnowledgeDoc:
    """入库一篇私有知识库文档：校验存储配额 → 解析与标题路径切片 → 可选向量化 → 持久化。"""
    cleaned_title = title.strip()
    if not cleaned_title:
        raise AppError(ErrorCode.VALIDATION_ERROR, "文档标题不能为空", status_code=400)
    dtype = (doc_type or "markdown").strip().lower()
    text_val = extract_text_from_document(doc_type=dtype, content=content, raw_bytes=raw_bytes)
    byte_size = len(raw_bytes) if raw_bytes is not None else len(text_val.encode("utf-8"))

    # 检查租户知识库字节配额（先锁定 tenant_quotas 行防止并发上传超配额）
    quota = await metering.ensure_metering_quota(session, user_id=user_id, for_update=True)
    kb_limit = int(quota.kb_max_bytes) if quota is not None else metering.DEFAULT_KB_MAX_BYTES
    used_bytes = int(
        (await session.execute(select(func.coalesce(func.sum(KnowledgeDoc.byte_size), 0)))).scalar()
        or 0
    )
    if (kb_limit > 0 and used_bytes + byte_size > kb_limit) or (
        kb_limit == 0 and byte_size > 0
    ):
        raise AppError(
            ErrorCode.QUOTA_EXCEEDED,
            "私有知识库存储空间已达上限，请清理旧文档或联系管理员调整配额",
            status_code=429,
        )

    parsed_chunks = chunk_document(title=cleaned_title, content=text_val, doc_type=dtype)
    if not parsed_chunks:
        raise AppError(ErrorCode.UNPROCESSABLE, "文档未切出任何有效内容", status_code=422)

    vectors: list[list[float]] | None = None
    if embedding.available():
        embed_inputs = [f"{c.heading_path}\n{c.content}" for c in parsed_chunks]
        vectors = await embedding.embed(embed_inputs)

    doc = KnowledgeDoc(
        user_id=user_id,
        title=cleaned_title[:200],
        doc_type=dtype,
        source_filename=(source_filename or "").strip()[:255] or None,
        chunk_count=len(parsed_chunks),
        byte_size=byte_size,
        status="ready",
    )
    session.add(doc)
    await session.flush()
    assert doc.id is not None

    for idx, pc in enumerate(parsed_chunks):
        vec = vectors[idx] if vectors is not None and idx < len(vectors) else None
        session.add(
            KnowledgeChunk(
                user_id=user_id,
                doc_id=doc.id,
                chunk_index=pc.chunk_index,
                heading_path=pc.heading_path,
                content=pc.content,
                content_hash=pc.content_hash,
                embedding=vec,
            )
        )

    await session.commit()
    await session.refresh(doc)
    logger.info("knowledge_doc_created doc_id=%s chunk_count=%s", doc.id, doc.chunk_count)
    return doc


async def delete_knowledge_doc(session: AsyncSession, doc_id: int) -> None:
    """删除一篇私有知识库文档（切片通过外键 ON DELETE CASCADE 自动清理）。"""
    doc = await session.get(KnowledgeDoc, doc_id)
    if doc is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这份知识库文档", status_code=404)
    await session.delete(doc)
    await session.commit()
    logger.info("knowledge_doc_deleted doc_id=%s", doc_id)


async def _pgvector_kb_search(
    session: AsyncSession,
    *,
    query_vec: list[float],
    doc_ids: Sequence[int] | None,
    candidate_limit: int,
) -> dict[int, float]:
    """pgvector 余弦检索路径（走 RLS，绝不写 where user_id）。"""
    vec_literal = "[" + ",".join(f"{v:.8f}" for v in query_vec) + "]"
    params: dict[str, Any] = {"vec": vec_literal, "lim": candidate_limit}
    doc_filter = ""
    if doc_ids:
        doc_filter = "AND kc.doc_id = ANY(:doc_ids)"
        params["doc_ids"] = list(doc_ids)

    sql = text(
        f"""
        SELECT kc.id, 1 - (kc.embedding <=> CAST(:vec AS vector)) AS sim
        FROM knowledge_chunks kc
        JOIN knowledge_docs kd ON kd.id = kc.doc_id
        WHERE kc.embedding IS NOT NULL
          AND kd.status = 'ready'
          {doc_filter}
        ORDER BY kc.embedding <=> CAST(:vec AS vector)
        LIMIT :lim
        """
    )
    rows = (await session.execute(sql, params)).all()
    return {int(r[0]): max(0.0, float(r[1])) for r in rows if r[1] is not None}


async def search_knowledge(
    session: AsyncSession,
    *,
    query: str,
    limit: int = 6,
    doc_ids: Sequence[int] | None = None,
    doc_type: str | None = None,
    person_id: int | None = None,
    max_snippet_chars: int = 220,
) -> dict[str, Any]:
    """数据库侧私有知识库混合检索：BM25 + pgvector RRF + 可选 Cross-Encoder 重排 + 四道安全闸门。"""
    cleaned_q = (query or "").strip()
    if not cleaned_q:
        raise AppError(ErrorCode.VALIDATION_ERROR, "检索问题不能为空", status_code=400)
    safe_limit = max(1, min(int(limit), KB_MAX_LIMIT))

    taboos: list[str] = []
    confirmed_contents: list[str] = []
    budget_max: Decimal | None = None
    recent_ledger_notes: list[str] = []
    dismissed_labels: list[str] = []

    if person_id is not None:
        person = await session.get(Person, person_id)
        if person is None:
            raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)
        ctx = await product_guard.load_person_guard_context(session, person_id)
        taboos = ctx.taboos
        confirmed_contents = ctx.confirmed_contents
        budget_max = ctx.budget_max
        recent_ledger_notes = ctx.recent_ledger_notes
        dismissed_labels = ctx.dismissed_labels

    stmt = (
        select(KnowledgeChunk, KnowledgeDoc.title, KnowledgeDoc.status)
        .join(KnowledgeDoc, KnowledgeDoc.id == KnowledgeChunk.doc_id)
        .order_by(KnowledgeChunk.doc_id.desc(), KnowledgeChunk.chunk_index.asc())
        .limit(800)
    )
    if doc_ids:
        stmt = stmt.where(KnowledgeChunk.doc_id.in_(list(doc_ids)))
    if doc_type:
        stmt = stmt.where(KnowledgeDoc.doc_type == doc_type.strip().lower())
    rows = (await session.execute(stmt)).all()

    chunks: list[dict[str, Any]] = [
        {
            "id": int(kc.id or 0),
            "doc_id": kc.doc_id,
            "doc_title": str(doc_title),
            "doc_status": str(doc_status),
            "chunk_index": kc.chunk_index,
            "heading_path": kc.heading_path,
            "content": kc.content,
            "content_hash": kc.content_hash,
        }
        for kc, doc_title, doc_status in rows
    ]
    if not chunks:
        return {
            "query": cleaned_q,
            "mode": "empty",
            "reranked": False,
            "items": [],
            "gate_stats": {
                "total_candidates": 0,
                "blocked_status": 0,
                "blocked_taboo": 0,
                "blocked_budget": 0,
                "blocked_feedback": 0,
            },
        }

    bm25_scores = bm25_score_chunks(cleaned_q, chunks)
    vector_scores: dict[int, float] = {}
    if embedding.available():
        q_vecs = await embedding.embed([cleaned_q])
        if q_vecs and q_vecs[0]:
            try:
                async with session.begin_nested():
                    vector_scores = await _pgvector_kb_search(
                        session,
                        query_vec=q_vecs[0],
                        doc_ids=doc_ids,
                        candidate_limit=max(safe_limit * 5, 30),
                    )
            except Exception as exc:  # noqa: BLE001 - 向量检索异常优雅降级为 BM25
                logger.warning("kb_pgvector_fallback error=%s", type(exc).__name__)

    if vector_scores and bm25_scores:
        fused = fuse_bm25_and_vector_rrf(bm25_scores, vector_scores)
        mode = "hybrid_rrf"
    elif vector_scores:
        fused = fuse_bm25_and_vector_rrf({}, vector_scores, w_vector=1.0, w_bm25=0.0)
        mode = "vector_only"
    else:
        fused = fuse_bm25_and_vector_rrf(bm25_scores, {}, w_vector=0.0, w_bm25=1.0)
        mode = "bm25_only"

    by_id = {int(c["id"]): c for c in chunks}
    ranked_candidates: list[dict[str, Any]] = []
    for cid, rrf_val in sorted(fused.items(), key=lambda kv: -kv[1])[: max(safe_limit * 4, 24)]:
        cand = by_id.get(cid)
        if cand is None:
            continue
        cand["bm25_score"] = bm25_scores.get(cid, 0.0)
        cand["vector_score"] = vector_scores.get(cid, 0.0)
        cand["rrf_score"] = rrf_val
        cand["score"] = rrf_val
        ranked_candidates.append(cand)

    reranked = False
    if rerank.available() and len(ranked_candidates) > 1:
        rr_docs = [f"{c['heading_path']}\n{c['content']}" for c in ranked_candidates]
        rr_scores = await rerank.rerank_documents(cleaned_q, rr_docs, top_n=len(rr_docs))
        if rr_scores is not None and len(rr_scores) == len(ranked_candidates):
            max_rrf = max((float(c["rrf_score"]) for c in ranked_candidates), default=0.0)
            for cand, rscore in zip(ranked_candidates, rr_scores, strict=True):
                rrf_norm = (float(cand["rrf_score"]) / max_rrf) if max_rrf > 0.0 else 0.0
                cand["rerank_score"] = round(float(rscore), 4)
                cand["score"] = round(0.45 * rrf_norm + 0.55 * float(rscore), 6)
            ranked_candidates.sort(key=lambda c: -float(c["score"]))
            reranked = True

    safe_hits, gate_stats = apply_kb_safety_gates(
        ranked_candidates,
        taboos=taboos,
        confirmed_contents=confirmed_contents,
        budget_max=budget_max,
        recent_ledger_notes=recent_ledger_notes,
        dismissed_labels=dismissed_labels,
        limit=safe_limit,
    )

    items = [
        {
            "id": int(hit["id"]),
            "doc_id": int(hit["doc_id"]),
            "doc_title": str(hit["doc_title"]),
            "chunk_index": int(hit["chunk_index"]),
            "heading_path": str(hit["heading_path"]),
            "content": str(hit["content"]),
            "compressed_context": compress_chunk_context(
                heading_path=str(hit["heading_path"]),
                content=str(hit["content"]),
                query=cleaned_q,
                max_chars=max_snippet_chars,
            ),
            "score": round(float(hit["score"]), 6),
            "bm25_score": round(float(hit["bm25_score"]), 4),
            "vector_score": round(float(hit["vector_score"]), 4),
        }
        for hit in safe_hits
    ]
    return {
        "query": cleaned_q,
        "mode": mode,
        "reranked": reranked,
        "items": items,
        "gate_stats": gate_stats,
        "searched_at": datetime.now(UTC).isoformat(),
    }
