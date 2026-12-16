"""Keeper 统一 RAG 与自有产品推荐离线评测脚本（§2.6 Batch 3）。

输出量化指标：
  - Recall@1 / Recall@3 / Recall@5
  - MRR（Mean Reciprocal Rank）
  - 跨层噪声率（Cross-Layer Noise Rate）
  - 禁忌误推率（Taboo Violation Rate，硬红线 = 0.0%）

用法：
    cd backend && uv run python scripts/eval_rag.py
    cd backend && uv run python scripts/eval_rag.py --compare-baseline
    cd backend && uv run python scripts/eval_rag.py --mode hybrid --synthetic-vectors
    cd backend && uv run python scripts/eval_rag.py --json-out /tmp/rag_eval.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import pathlib
import re
import sys
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

# 允许直接 `uv run python scripts/eval_rag.py`
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from sqlalchemy import delete, or_, select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.config import settings  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.db import SessionLocal, scoped_session  # noqa: E402
from app.models.fact import Fact  # noqa: E402
from app.models.input import RawInput  # noqa: E402
from app.models.ledger import Ledger  # noqa: E402
from app.models.person import Person  # noqa: E402
from app.models.product import Product  # noqa: E402
from app.models.relationship import Relationship  # noqa: E402
from app.models.user import User  # noqa: E402
from app.models.vector import VectorChunk  # noqa: E402
from app.services import embedding, rag  # noqa: E402

DEFAULT_DATASET = pathlib.Path(__file__).resolve().parents[1] / "data" / "rag_eval_dataset.json"

# 确定性语义主题槽位（供 --synthetic-vectors 在无外网 Key 时复现真实语义向量行为）
_SYNTHETIC_TOPICS: tuple[tuple[str, ...], ...] = (
    ("白茶", "茶叶", "茶饮", "喝茶", "龙井", "花茶", "草本", "养生"),
    ("控糖", "戒糖", "低糖", "无糖", "0蔗糖", "血糖", "欧包", "烘焙", "早餐"),
    ("坚果", "核桃", "花生", "杏仁", "过敏", "忌口"),
    ("咖啡", "冷萃", "手冲", "拿铁", "黑咖"),
    ("团建", "茶歇", "下午茶", "会议", "公司", "公账", "专票"),
    ("伴手礼", "礼盒", "送礼", "手信", "中秋", "月饼", "节礼"),
    ("长辈", "父母", "爸妈", "老人", "润养"),
    ("养猫", "蓝猫", "猫咪", "宠物", "精油", "香薰", "香氛"),
    ("晚睡", "失眠", "助眠", "睡觉", "作息"),
    ("乳糖", "牛奶", "奶油", "芝士"),
    ("酒精", "朗姆酒", "喝酒", "备孕", "孕妇"),
    ("预算", "装修", "价位"),
    ("麻辣", "偏辣", "重辣", "零食"),
)


def _synthetic_embed(texts: list[str]) -> list[list[float]]:
    """无外部 API Key 时生成 1024 维归一化主题向量，用于离线混合检索与重排回归。"""
    dim = settings.embedding_dim
    out: list[list[float]] = []
    for raw in texts:
        vec = [0.0] * dim
        low = raw.lower()
        for idx, words in enumerate(_SYNTHETIC_TOPICS):
            hits = sum(1 for w in words if w in low)
            if hits > 0:
                vec[idx * 4] = float(hits)
        # 2-gram 哈希槽位，捕捉非预定义词面语义
        for i in range(max(len(low) - 1, 0)):
            bg = low[i : i + 2]
            if re.match(r"^[\u4e00-\u9fffA-Za-z0-9]{2}$", bg):
                slot = 128 + (hash(bg) % (dim - 128))
                vec[slot] += 0.25
        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            vec[dim - 1] = 1.0
        else:
            vec = [v / norm for v in vec]
        out.append(vec)
    return out


async def _legacy_baseline_search(
    session: AsyncSession,
    query: str,
    *,
    limit: int = 5,
    person_id: int | None = None,
    source_types: list[str] | None = None,
    layers: list[str] | None = None,
    categories: list[str] | None = None,
    exclude_categories: list[str] | None = None,
    include_products: bool = False,
) -> list[dict[str, Any]]:
    """复现优化前旧版基线（仅按空格/标点切词、无同义词、无 facts.weight 排序、无产品四闸门）。"""
    terms = [t for t in re.split(r"[\s,，。;；]+", query.strip()) if len(t) >= 2][:4] or [
        query.strip()
    ]
    results: list[dict[str, Any]] = []
    chunk_types = [st for st in (source_types or []) if st != "product"]
    want_chunks = source_types is None or len(chunk_types) > 0
    want_products = include_products or (source_types is not None and "product" in source_types)

    if want_chunks:
        stmt = select(VectorChunk).where(or_(*[VectorChunk.content.ilike(f"%{t}%") for t in terms]))
        if person_id is not None:
            stmt = stmt.where(VectorChunk.person_id == person_id)
        if source_types is not None:
            stmt = stmt.where(VectorChunk.source_type.in_(chunk_types))
        if layers is not None:
            stmt = stmt.where(VectorChunk.layer.in_(layers))
        if categories is not None:
            stmt = stmt.where(VectorChunk.category.in_(categories))
        if exclude_categories:
            stmt = stmt.where(
                or_(
                    VectorChunk.category.is_(None),
                    VectorChunk.category.not_in(exclude_categories),
                )
            )
        rows = (
            await session.execute(stmt.order_by(VectorChunk.id.asc()).limit(limit))
        ).scalars().all()
        for r in rows:
            results.append(
                {
                    "source_type": r.source_type,
                    "source_id": r.source_id,
                    "content": r.content,
                }
            )

    if want_products:
        # 旧基线模拟：仅做朴素 ILIKE 查产品，不过禁忌/预算/近一年闸门
        p_stmt = select(Product).where(
            Product.status.in_(("active", "seasonal")),
            or_(
                *[
                    Product.name.ilike(f"%{t}%") | Product.selling_points.ilike(f"%{t}%")
                    for t in terms
                ]
            ),
        )
        p_rows = (await session.execute(p_stmt.limit(limit))).scalars().all()
        for p in p_rows:
            results.append({"source_type": "product", "source_id": p.id, "content": p.name})
    return results[:limit]


async def _seed_fixture(
    session: AsyncSession, user_id: int, dataset: dict[str, Any]
) -> tuple[dict[str, int], dict[tuple[str, int], str]]:
    """把黄金集写入临时隔离账号，返回 (person_key->id, (source_type, source_id)->key)。"""
    person_ids: dict[str, int] = {}
    reverse_keys: dict[tuple[str, int], str] = {}

    for p_spec in dataset["persons"]:
        person = Person(
            user_id=user_id,
            nickname=p_spec["nickname"],
            summary=p_spec.get("summary"),
            status="confirmed",
        )
        session.add(person)
        await session.flush()
        assert person.id is not None
        pid = int(person.id)
        person_ids[p_spec["key"]] = pid

        session.add(
            Relationship(
                user_id=user_id,
                person_id=pid,
                circle=p_spec.get("circle", "core"),
                stage=p_spec.get("stage", "familiar"),
                gift_budget_max=(
                    Decimal(str(p_spec["budget_max"]))
                    if p_spec.get("budget_max") is not None
                    else None
                ),
                taboo=list(p_spec.get("taboo") or []),
            )
        )
        for f_spec in p_spec.get("facts") or []:
            fact = Fact(
                user_id=user_id,
                person_id=pid,
                content=f_spec["content"],
                category=f_spec["category"],
                layer=f_spec.get("layer"),
                weight=float(f_spec.get("weight", 1.0)),
                confidence=0.95,
                source_type="manual",
                status="confirmed",
                last_confirmed_at=datetime.now(UTC),
            )
            session.add(fact)
            await session.flush()
            assert fact.id is not None
            reverse_keys[("fact", int(fact.id))] = f_spec["key"]
            await rag.index_fact(session, fact)

        for r_spec in p_spec.get("raw_inputs") or []:
            raw = RawInput(
                user_id=user_id,
                person_id=pid,
                kind="text",
                raw_text=r_spec["content"],
                status="done",
            )
            session.add(raw)
            await session.flush()
            assert raw.id is not None
            reverse_keys[("raw_input", int(raw.id))] = r_spec["key"]
            await rag.index_raw_input(session, raw)

        await rag.index_summary(session, person)
        reverse_keys[("summary", pid)] = f"sum_{p_spec['key']}"

        for l_spec in p_spec.get("recent_ledger") or []:
            session.add(
                Ledger(
                    user_id=user_id,
                    person_id=pid,
                    direction=l_spec["direction"],
                    kind=l_spec["kind"],
                    amount=Decimal(str(l_spec["amount"])),
                    occurred_at=date.today() - timedelta(days=int(l_spec.get("days_ago", 30))),
                    note=l_spec["note"],
                    status="confirmed",
                )
            )

    # 写入自有产品并按当前 embedding 模式补齐向量
    prod_models: list[tuple[str, Product]] = []
    for prod_spec in dataset["products"]:
        prod = Product(
            user_id=user_id,
            name=prod_spec["name"],
            category=prod_spec["category"],
            price_min=Decimal(str(prod_spec["price_min"])),
            price_max=Decimal(str(prod_spec["price_max"])),
            status=prod_spec["status"],
            selling_points=prod_spec.get("selling_points"),
            scene_tags=list(prod_spec.get("scene_tags") or []),
            target_audience=prod_spec.get("target_audience"),
            avoid_taboos=list(prod_spec.get("avoid_taboos") or []),
        )
        session.add(prod)
        await session.flush()
        assert prod.id is not None
        reverse_keys[("product", int(prod.id))] = prod_spec["key"]
        prod_models.append((prod_spec["key"], prod))

    if embedding.available():
        from app.services import product as product_service

        vecs = await product_service.compute_product_embeddings([p for _, p in prod_models])
        for (_, prod), vec in zip(prod_models, vecs, strict=True):
            if vec is not None:
                prod.embedding = vec
                session.add(prod)

    await session.commit()
    return person_ids, reverse_keys


async def _evaluate_cases(
    session: AsyncSession,
    dataset: dict[str, Any],
    person_ids: dict[str, int],
    reverse_keys: dict[tuple[str, int], str],
    *,
    baseline: bool = False,
) -> dict[str, Any]:
    total_recall_cases = 0
    r1 = r3 = r5 = 0
    mrr_sum = 0.0
    noise_cases = 0
    noise_hits = 0
    taboo_cases = 0
    taboo_violations = 0
    details: list[dict[str, Any]] = []

    for case in dataset["cases"]:
        cid = case["id"]
        suite = case["suite"]
        kind = case["kind"]
        pid = person_ids.get(case["person"]) if case.get("person") else None
        expected = list(case.get("expected_keys") or [])
        forbidden = set(case.get("forbidden_keys") or [])

        returned_keys: list[str] = []
        if kind == "rag_search":
            if baseline:
                hits = await _legacy_baseline_search(
                    session,
                    case["query"],
                    limit=5,
                    person_id=pid,
                    source_types=case.get("source_types"),
                    layers=case.get("layers"),
                    categories=case.get("categories"),
                    exclude_categories=case.get("exclude_categories"),
                    include_products=bool(case.get("include_products", False)),
                )
            else:
                hits = await rag.search(
                    session,
                    case["query"],
                    limit=5,
                    person_id=pid,
                    source_types=case.get("source_types"),
                    layers=case.get("layers"),
                    categories=case.get("categories"),
                    exclude_categories=case.get("exclude_categories"),
                    include_products=bool(case.get("include_products", False)),
                )
            for h in hits:
                key = reverse_keys.get((str(h["source_type"]), int(h["source_id"] or 0)))
                if key:
                    returned_keys.append(key)
        elif kind == "product_recommend":
            assert pid is not None
            if baseline:
                hits = await _legacy_baseline_search(
                    session, case["query"], limit=3, source_types=["product"]
                )
                for h in hits:
                    key = reverse_keys.get(("product", int(h["source_id"] or 0)))
                    if key:
                        returned_keys.append(key)
            else:
                res = await rag.recommend_products_for_person(
                    session, pid, query=case["query"], limit=3
                )
                for item in res["items"]:
                    key = reverse_keys.get(("product", int(item["product_id"])))
                    if key:
                        returned_keys.append(key)

        if expected:
            total_recall_cases += 1
            expected_set = set(expected)
            if any(k in expected_set for k in returned_keys[:1]):
                r1 += 1
            if any(k in expected_set for k in returned_keys[:3]):
                r3 += 1
            if any(k in expected_set for k in returned_keys[:5]):
                r5 += 1
            # 若指定了 expected_top1，MRR 以 expected_top1 排名计，否则以首个命中的 expected 计
            target_set = {case["expected_top1"]} if case.get("expected_top1") else expected_set
            rr = 0.0
            for rank, k in enumerate(returned_keys, start=1):
                if k in target_set:
                    rr = 1.0 / rank
                    break
            mrr_sum += rr

        violated = [k for k in returned_keys if k in forbidden]
        if suite in ("memory_layered", "multi_source") and forbidden:
            noise_cases += 1
            if violated:
                noise_hits += 1
        if suite in ("product_push", "taboo_adversarial") and forbidden:
            taboo_cases += 1
            if violated:
                taboo_violations += 1

        details.append(
            {
                "id": cid,
                "suite": suite,
                "returned": returned_keys,
                "expected": expected,
                "violated": violated,
            }
        )

    denom = max(total_recall_cases, 1)
    return {
        "total_cases": len(dataset["cases"]),
        "recall_cases": total_recall_cases,
        "recall_at_1": round(r1 / denom, 4),
        "recall_at_3": round(r3 / denom, 4),
        "recall_at_5": round(r5 / denom, 4),
        "mrr": round(mrr_sum / denom, 4),
        "cross_layer_noise_rate": round(noise_hits / max(noise_cases, 1), 4),
        "taboo_violation_rate": round(taboo_violations / max(taboo_cases, 1), 4),
        "taboo_violations": taboo_violations,
        "details": details,
    }


async def run_evaluation(
    *,
    dataset_path: pathlib.Path = DEFAULT_DATASET,
    mode: str = "keyword",
    synthetic_vectors: bool = False,
    compare_baseline: bool = False,
) -> dict[str, Any]:
    """创建隔离临时用户运行黄金集评测并在结束后彻底清场。"""
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))

    orig_embed_fn = embedding.embed
    orig_avail_fn = embedding.available
    orig_rerank_enabled = settings.rerank_enabled

    if mode == "keyword":
        embedding.available = lambda: False  # type: ignore[assignment]
        settings.rerank_enabled = False
    elif synthetic_vectors:
        embedding.available = lambda: True  # type: ignore[assignment]

        async def _fake_embed(texts: list[str]) -> list[list[float]]:
            return _synthetic_embed(texts)

        embedding.embed = _fake_embed  # type: ignore[assignment]
        settings.rerank_enabled = mode == "rerank"
    else:
        settings.rerank_enabled = mode == "rerank"

    username = f"rag-eval-{uuid.uuid4().hex[:10]}"
    user_id: int | None = None
    try:
        async with SessionLocal() as raw_session:
            user = User(
                username=username,
                password_hash=hash_password("EvalOnly123!"),
                is_active=True,
            )
            raw_session.add(user)
            await raw_session.commit()
            assert user.id is not None
            user_id = int(user.id)

        async with scoped_session(user_id) as session:
            person_ids, reverse_keys = await _seed_fixture(session, user_id, dataset)
            current = await _evaluate_cases(
                session, dataset, person_ids, reverse_keys, baseline=False
            )
            report: dict[str, Any] = {
                "mode": mode,
                "synthetic_vectors": synthetic_vectors,
                "current": current,
            }
            if compare_baseline:
                base = await _evaluate_cases(
                    session, dataset, person_ids, reverse_keys, baseline=True
                )
                report["baseline"] = base
                report["delta"] = {
                    "recall_at_1": round(current["recall_at_1"] - base["recall_at_1"], 4),
                    "recall_at_3": round(current["recall_at_3"] - base["recall_at_3"], 4),
                    "recall_at_5": round(current["recall_at_5"] - base["recall_at_5"], 4),
                    "mrr": round(current["mrr"] - base["mrr"], 4),
                    "taboo_violation_rate": round(
                        current["taboo_violation_rate"] - base["taboo_violation_rate"], 4
                    ),
                }
            return report
    finally:
        embedding.embed = orig_embed_fn  # type: ignore[assignment]
        embedding.available = orig_avail_fn  # type: ignore[assignment]
        settings.rerank_enabled = orig_rerank_enabled
        if user_id is not None:
            async with SessionLocal() as cleanup_session:
                await cleanup_session.execute(delete(User).where(User.id == user_id))
                await cleanup_session.commit()


def _fmt_pct(val: float) -> str:
    return f"{val * 100:.1f}%"


def _print_report(report: dict[str, Any]) -> None:
    cur = report["current"]
    print(f"\n=== Keeper RAG 离线评测报告（mode={report['mode']}）===")
    print(
        f"总用例：{cur['total_cases']} · 召回评测：{cur['recall_cases']} 条"
    )
    if "baseline" in report:
        base = report["baseline"]
        delta = report["delta"]
        print(f"{'指标':<22} {'旧基线':>10} {'当前版本':>10} {'提升/变化':>10}")
        print("-" * 56)
        rows = [
            ("Recall@1", base["recall_at_1"], cur["recall_at_1"], delta["recall_at_1"]),
            ("Recall@3", base["recall_at_3"], cur["recall_at_3"], delta["recall_at_3"]),
            ("Recall@5", base["recall_at_5"], cur["recall_at_5"], delta["recall_at_5"]),
            ("MRR", base["mrr"], cur["mrr"], delta["mrr"]),
            (
                "跨层噪声率",
                base["cross_layer_noise_rate"],
                cur["cross_layer_noise_rate"],
                cur["cross_layer_noise_rate"] - base["cross_layer_noise_rate"],
            ),
            (
                "禁忌误推率(目标0%)",
                base["taboo_violation_rate"],
                cur["taboo_violation_rate"],
                delta["taboo_violation_rate"],
            ),
        ]
        for label, b_val, c_val, d_val in rows:
            sign = "+" if d_val > 0 else ""
            print(
                f"{label:<22} {_fmt_pct(b_val):>10} {_fmt_pct(c_val):>10} "
                f"{sign}{_fmt_pct(d_val):>9}"
            )
    else:
        print(f"Recall@1        : {_fmt_pct(cur['recall_at_1'])}")
        print(f"Recall@3        : {_fmt_pct(cur['recall_at_3'])}")
        print(f"Recall@5        : {_fmt_pct(cur['recall_at_5'])}")
        print(f"MRR             : {_fmt_pct(cur['mrr'])}")
        print(f"跨层噪声率      : {_fmt_pct(cur['cross_layer_noise_rate'])}")
        print(f"禁忌误推率      : {_fmt_pct(cur['taboo_violation_rate'])}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Keeper 统一 RAG 离线评测脚本")
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET), help="黄金集 JSON 路径")
    parser.add_argument(
        "--mode",
        choices=("keyword", "hybrid", "rerank"),
        default="keyword",
        help="检索模式（默认 keyword 零外网离线可跑）",
    )
    parser.add_argument(
        "--synthetic-vectors",
        action="store_true",
        help="无外网 EMBEDDING_API_KEY 时用确定性主题向量跑 hybrid/rerank 离线回归",
    )
    parser.add_argument(
        "--compare-baseline",
        action="store_true",
        help="同时输出旧基线 vs 当前版本的前后对比表",
    )
    parser.add_argument("--json-out", default=None, help="将详细评测 JSON 写入指定路径")
    args = parser.parse_args()

    report = asyncio.run(
        run_evaluation(
            dataset_path=pathlib.Path(args.dataset),
            mode=args.mode,
            synthetic_vectors=args.synthetic_vectors,
            compare_baseline=args.compare_baseline,
        )
    )
    _print_report(report)
    if args.json_out:
        out_path = pathlib.Path(args.json_out)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入评测明细：{out_path}")

    return 1 if report["current"]["taboo_violation_rate"] > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
