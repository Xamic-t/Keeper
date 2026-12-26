# PR Acceptance Record — Keeper `v1.2.1`

- **Branch**: `feat/v1.2.1-eval-tune-r1` → `main` (`--no-ff`)
- **Date**: 2026-12-26
- **Theme**: 【评测驱动 `v1.2.0` 第 1 轮调优】RAG RRF/安全否定 + 偏好负反馈簇降权 + KB RRF 归一化 + 记忆冲突子域精调

## 1. Thinking-Layer Diagnosis & Strict Review (`Gemini Neon High`) + Execution Zeroing (`Gemini Helium High`)
- **Diagnosis (`v121-diagnostician`, `#102`)**: 精准定位 4 处零硬编码算法缺陷并由 `v121-executor` (`ffeae80`) 落地。
- **Independent Review (`v121-reviewer`, `#106`) & Debug (`v121-debugger`, `4380c40`)**:
  - **P0**: `0`
  - **P1 (3/3 resolved + regression tests)**:
    1. `product_guard.extract_safe_negations()` 单独提取并精确匹配 `低糖`/`无糖`/`0蔗糖`/`无坚果`，防止 `strip_safe_negations` 误删正向饮食词同时保持 `无咖啡因` 不触发咖啡。
    2. `memory_v2.py` 将 `重新开始`/`恢复`/`又开始` 独立为 `_RESUMPTION_MARKERS` 仅用于 `habit_resumed`，杜绝 `体检恢复正常` 误覆盖正向习惯。
    3. `memory_v2.py` 在匹配 `tea` 前剥离 `奶茶`，杜绝 `不再喝奶茶` 误覆盖 `喜欢喝白茶`。
  - **P2 (3/3 resolved)**: `preference_inference.py` 对 `cand_low` 做安全否定剥离；`knowledge_base.py` 夹紧 `chunk_size`/`overlap` 防死循环；`rag.py` 避免空查询浪费 Embedding 调用。

## 2. 7-Suite Eval & Automated Gates
- **7-Suite Eval (PG runs #74–#90, Taboo Veto `0.0%` across all)**:
  - `rag`: kw **`1.0000`** · syn-off **`0.9286 → 1.0000`** · syn+rr+tags **`0.9286 → 1.0000`** (`MRR 0.8704 → 0.9630`)
  - `preference`: syn+tags **`0.9500 → 1.0000`** · syn+rr+tags **`0.9500 → 1.0000`** (`MRR 0.9608 → 1.0000`, `R@1 1.0000`)
  - `memory_conflict`: **`1.0000`** · `knowledge_rag`: **`1.0000`** · `harness`: **`1.0000`** · `extraction`: **`1.0000`** · `sensing`: `0.9062` (留待 `v1.2.2` 调优)
- **Gates**: `ruff` (0 errors) · `check_api_docs.py` (**197/197 zero drift**) · `pytest -q` (**1160 passed**).
