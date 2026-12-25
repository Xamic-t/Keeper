# PR Acceptance Record — Keeper `v1.1.5`

- **Branch**: `feat/v1.1.5-rag-v9` → `main` (`--no-ff`)
- **Date**: 2026-12-26
- **Theme**: 【评测驱动第 2 轮】RAG + 知识库 + 记忆清洗迭代

## 1. Independent Strict Code Review (`v115-reviewer`, Gemini Helium High) & Debug Zeroing (`v115-debugger`, `d1168de`)
- **P0**: `0`
- **P1 (4/4 resolved + 6 regression tests)**:
  1. `services/extract.py:881`：`extract_from_raw_input()` 补传 `source_text=raw_input.raw_text or raw_input.ocr_text`，使 v9 原句幻觉证据过滤在生产路径真正生效。
  2. `services/memory_cleanup.py`：`_facts_are_semantic_duplicates` 增加正负极性校验 `_has_negation_polarity`，杜绝 `"喜欢喝绿茶"` 与 `"不喜欢喝绿茶"` 误合并。
  3. `services/rag.py`：价格硬过滤改用 `COALESCE(price_max, price_min) <= :price_max` 与 `COALESCE(price_min, price_max) >= :price_min`，封堵单价/区间漏网 SKU。
  4. `services/rag.py`：补齐 `糖/蔗糖/乳制品/海鲜` 隐性禁忌映射与 `过敏|不耐` 后缀识别，杜绝查询侧禁忌穿透。
- **P2 (5/5 resolved)**: `memory_cleanup.py` 数值差异改精确不等并对齐 `product_guard._IMPLICIT_TABOO_RULES`；`rag.py` 跳过空向量回填提交、补齐 `dense_ids` 截断并解除内部 `candidate_limit` 20 条硬上限。

## 2. Live Eval & Automated Gates
- **Eval (`docs/评测记录/AI引擎迭代实验台账.md`, PG runs #29–#36, spend < ¥0.05)**:
  - `rag (keyword BM25+expand)`: **Recall@5 `1.0000 (+0.0741)`** · **MRR `0.9259 (+0.0617)`** · **pass@1 `1.0000 (+0.0714)`** · **Taboo Veto `0.0%`**.
  - `preference`: **Recall@3 `1.0000`** · **MRR `0.9608`** · **pass@1 `0.9500`** · **Taboo Veto `0.0%`**.
  - `extraction (v9 live)`: **pass@1 `1.0000`** (20/20 offline & 5/5 live, BC-03 fixed) · **Taboo Veto `0.0%`**.
- **Gates**: `ruff` (0 errors) · `check_api_docs.py` (**170/170 zero drift**) · `pytest` (**993 passed**).
