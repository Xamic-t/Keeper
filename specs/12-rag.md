# 12 · RAG 分层检索与偏好推断板块 Spec

> 对应文件：`services/rag.py`、`services/preference_inference.py`、`api/preferences.py`
> 对应设计：`docs/63-RAG分层检索与偏好推断交接方案.md`、`ARCHITECTURE` §23.13、`docs/06` §5.16
> 依赖：`vector_chunks`、`facts`、`raw_inputs`、`persons`、`relationships`、`catalog_chunks`、`inferred_preferences`

---

## 1. 这个板块解决什么问题

**一句话**：让 RAG 切片带结构化分层元数据并支持全链路过滤（含降级路径），在此基础上用「分簇质心 + 知识库 RAG + 语境回溯 + 禁忌/负反馈拦截」产出可追溯的独立软建议。

四条红线：
1. **猜测绝不污染 `facts` 主表**：偏好推断产物只落独立表 `inferred_preferences`，严禁写入 `facts` 或 `vector_chunks`。
2. **全链路过滤一致**：向量混合路径与无向量关键词降级路径必须共享完全一致的过滤条件，`exclude_categories` 必须 `NULL` 安全（不误杀 `raw_input`/`summary`）。
3. **跨层抗干扰**：作息习惯（`behavior`/`structure`）不进入偏好聚类；孤立单点偏好（`len(cluster) == 1`）不建质心。
4. **建议必带真实依据**：缺 `evidence_fact_ids` 或引用不属于该子簇真实 `fact.id` 的项一律丢弃。

---

## 2. 数据流

| 操作 | 读 | 写 |
|---|---|---|
| 分层索引 (`index_source` / `index_fact`) | `facts`、`vector_chunks` | `vector_chunks` |
| 分层混合检索 (`search`) | `vector_chunks` | — |
| 偏好推断 (`refresh_inferred_preferences`) | `facts`、`vector_chunks`、`relationships`、`catalog_chunks`、`inferred_preferences` | `inferred_preferences` |
| 列表与忽略 (`list_active` / `dismiss_preference`) | `inferred_preferences` | `inferred_preferences` |

---

## 3. 函数清单

| 函数 | 一句话 | 被谁调用 |
|---|---|---|
| `rag.index_source` | 幂等写入/补齐来源切片（含 `layer`/`category`） | `index_fact`、`index_raw_input`、`index_summary` |
| `rag.index_fact` | 透传 `layer`/`category` 索引已确认事实 | `confirm`、`facts`、`scripts/reindex.py` |
| `rag.index_facts_batch` | 单批查旧切片 + 每批 20 条向量化 + 单事务写入多条已确认事实 | `schedule_index_facts_batch` |
| `rag.schedule_index_facts_batch` | 批量确认后受并发护栏保护的后台批量向量化任务 | `confirm.batch_confirm` |
| `rag.search` | 全链路分层过滤混合检索（支持 `facts`/`raw_inputs`/`summary`/`products` 多源融合、中文 2-gram/同义词扩展、事实权重加权与可选 Rerank） | `api/assistant.py`、`api/search.py`、`preference_inference.py` |
| `preference_inference.strip_preference_template` | 聚类前剥离「平时/经常/喜欢/爱吃/爱喝/常用/偏好」等高频模板前缀（仅用于聚类向量化，解决跨类句式前缀拉近问题） | `preference_inference.refresh_inferred_preferences`、`scripts/calibrate_cluster_tau.py` |
| `preference_inference.apply_seasonal_and_feedback_adjustments` | 按近 30 天临近节令窗口与同类簇级忽略记录对候选打分做确定性轻加权/轻降权 | `preference_inference.refresh_inferred_preferences` |
| `rag.expand_query_terms` | 中文 2-gram 切分、停用词清理与私域同义词扩展 | `rag._keyword_search`、`rag._keyword_score`、`rag._product_text_overlap_score` |
| `rerank.rerank_documents` | 可选轻量 Cross-Encoder 重排（`RERANK_ENABLED=True` 时生效，失败/超时静默回退） | `rag.search`、`scripts/eval_rag.py` |
| `rag.search_products` | 自有在售/限定 `products` 语义+关键词混合检索（带 `person_id` 时自动过四道硬拦截闸门） | `rag.search`、`api/assistant.py::assistant_products` |
| `rag.recommend_products_for_person` | 基于客户画像、偏好、近一年往来与当下场景的实时统一 RAG 推品（复用 M4 四闸门，附真实事实依据，绝不写 `facts`/`vector_chunks`） | `api/assistant.py::assistant_person_recommendations`、`conversation.build_snapshot` |
| `product_guard.filter_products_by_guards` | 统一执行 M4 四道硬拦截闸门（状态 / 全量禁忌与隐性冲突含否定词剥离 / 预算 1.5x / 近 1 年往来与已忽略防重） | `preference_inference.search_active_products`、`rag.search_products`、`rag.recommend_products_for_person` |
| `preference_inference.cluster_embeddings` | 纯 Python Average Linkage 层次凝聚聚类 | `refresh_inferred_preferences` |
| `preference_inference.compute_weighted_centroid` | 计算衰减加权归一化簇质心 | `refresh_inferred_preferences` |
| `preference_inference.search_catalog` | 用簇质心在 `catalog_chunks` 召回 Top-K 礼赠知识卡 | `refresh_inferred_preferences` |
| `preference_inference.search_active_products` | 用簇质心（或关键词降级）在自有在售/限定 `products` 召回 Top-K 候选并过状态/预算/禁忌/近一年往来四闸门 | `refresh_inferred_preferences` |
| `preference_inference.refresh_inferred_preferences` | 执行抗干扰单客推品（自有产品优先、无匹配回落礼赠灵感）并写入软建议表（支持 `temporary=True` 泛客临时匹配） | `POST /api/persons/{person_id}/inferred-preferences/refresh`、`schedule_preference_refresh`、`api/assistant.py` |
| `preference_inference.list_active_preferences` | 列出某人当前活跃（`status='active'`）软建议，自动过滤已下架或无在售产品的 `product` 项 | `GET /api/persons/{person_id}/inferred-preferences`、`reminder.py`、`api/assistant.py` |
| `preference_inference.dismiss_preference` | 将一条软建议标为已忽略并记 `dismissed_at` | `POST /api/inferred-preferences/{pref_id}/dismiss` |
| `preference_inference.schedule_preference_refresh` | 确认新偏好事实后按阈值增量异步触发推断 | `confirm.confirm_fact`、`confirm.reassign_fact`、`facts.create_manual_fact` |
| `preference_inference.PreferenceFusionConfig` | 可配置融合权重与 Embedding/Rerank/人群标签开关（供 Phase 2 多组件横评） | `fuse_preference_scores`、`score_and_rank_product_candidates`、`rag.recommend_products_for_person` |
| `preference_inference.compute_persona_prior_score` | 基于 `person.persona_tags` 计算结构化人群身份先验分与真实 `persona_tag_evidences` | `score_and_rank_product_candidates`、`rag.recommend_products_for_person` |
| `preference_inference.fuse_preference_scores` | 个人有效非撤销 Facts + 人群先验 + Embedding + Rerank + 节令/负反馈可配置融合打分与双依据拆分 | `score_and_rank_product_candidates`、`rag.recommend_products_for_person` |
| `preference_inference.score_and_rank_product_candidates` | 离线/在线共用的四道硬拦截 + 融合打分 + 双依据输出管道（禁忌 0 穿透） | `refresh_inferred_preferences`、Phase 2 横评与单测 |

---

## 4. 逐函数六问（Phase A · `services/rag.py`）

---

#### `rag.index_source(session, *, user_id, source_type, source_id, content, person_id=None, scope="memory", layer=None, category=None) -> int`

1) **WHAT** —— 幂等切片并写入（或原位补齐元数据/向量）一份来源。
2) **WHO** —— `index_fact`、`index_raw_input`、`index_summary`。
3) **INPUT** —— `user_id`、`source_type`、`source_id`、`content`、可选 `person_id` / `scope` / `layer` / `category`。
4) **OUTPUT** —— 有效切片条数（空文本删旧切片并返回 0）。
5) **HAPPY** ——
   - 文本切段后查已有切片（RLS 隔离，不写 `where user_id`）
   - 若切片正文/归属/`scope` 一致：仅 `layer`/`category` 变化时原位 UPDATE 元数据不重算向量；缺向量时原位补齐；都一致直接短路返回
   - 否则删旧切片并按需向量化后重写
6) **EDGE** ——
   - 文本为空 → 删除旧切片返回 0
   - 无 `EMBEDDING_API_KEY` 或 `RAG_ENABLED=False` → 切片照写，`embedding=None`

---

#### `rag.index_fact(session, fact: Fact) -> int`

1) **WHAT** —— 将一条已确认事实连同 `layer`/`category` 写入检索切片。
2) **WHO** —— `confirm.confirm_fact`、`confirm.reassign_fact`、`facts.create_manual_fact`、`facts.update_fact`、`scripts/reindex.py`。
3) **INPUT** —— `Fact` 实例。
4) **OUTPUT** —— 切片条数；非 `confirmed` 或缺 `id`/`user_id` 返回 0。
5) **HAPPY** —— 透传 `layer=fact.layer, category=fact.category, scope="memory", source_type="fact"` 调 `index_source`。
6) **EDGE** —— `pending`/`rejected` 事实绝不入索引。

---

#### `rag.index_facts_batch(session, facts: Sequence[Fact]) -> int`

1) **WHAT** —— 一次批量为多条已确认事实建/补齐 `vector_chunks`，将 N 次串行外部 Embedding 合并为每批 20 条调用。
2) **WHO** —— `rag.schedule_index_facts_batch`。
3) **INPUT** —— 已确认 `Fact` 序列。
4) **OUTPUT** —— 有效切片总数。
5) **HAPPY** —— 单次查询既有 `vector_chunks` → 过滤已最新事实 → 收集待向量化文本批量调用 `embedding.embed()`（20 条/批）→ 单事务删除变更旧切片并写入新切片。
6) **EDGE** —— 非 `confirmed` 或空内容跳过；Embedding 不可用/失败时仍写入无向量切片以保关键词检索。

---

#### `rag.schedule_index_facts_batch(user_id: int, fact_ids: Sequence[int]) -> asyncio.Task[None] | None`

1) **WHAT** —— 异步后台启动一批已确认事实的批量索引，受 `db.get_bg_semaphore()` 并发护栏保护，避免阻塞批量确认响应。
2) **WHO** —— `confirm.batch_confirm`。
3) **INPUT** —— `user_id` 与已确认 `fact_ids`。
4) **OUTPUT** —— 后台 `asyncio.Task`（无事件循环时返回 `None`）。
5) **HAPPY** —— 获取并发护栏后通过 `scoped_session(user_id)` 加载已确认事实并调用 `index_facts_batch`。
6) **EDGE** —— 后台失败仅记录日志不抛异常，绝不拖垮批量确认主流程。

---

#### `rag.search(session, query: str, *, limit=5, person_id=None, source_types=None, layers=None, categories=None, exclude_categories=None, scopes=None, query_vector=None) -> list[dict[str, Any]]`

1) **WHAT** —— 按结构化过滤条件执行向量 + 关键词混合检索（无向量降级纯关键词）。
2) **WHO** —— `api/assistant.py::assistant_search`、`preference_inference.py`。
3) **INPUT** —— `query`（使用 `query_vector` 时允许为空串）、`limit`（兜底 1..20）及可选过滤集合与 `query_vector`。
4) **OUTPUT** —— 字典列表，每条含 `id / content / source_type / source_id / person_id / scope / layer / category / score`。
5) **HAPPY** ——
   - `RAG_ENABLED=False` 直接返回 `[]`
   - 任一白名单过滤集合显式为空序列（如 `categories=[]`）直接返回 `[]`
   - 若提供 `query_vector` 直接走向量过滤检索；否则调 `embedding.embed([query])` 成功走 `_hybrid_search`，失败降级 `_keyword_search`
   - 向量与关键词两路施加完全相同的过滤条件
6) **EDGE** ——
   - `exclude_categories` 必须写 `(category IS NULL OR NOT (category = ANY(...)))`，绝不误杀 `raw_input`/`summary`
   - 不写 `where user_id`，隔离靠 RLS

---

#### `product_guard.filter_products_by_guards(scored_products, ctx, *, limit=5) -> tuple[list[dict[str, Any]], dict[str, int]]`

1) **WHAT** —— 对候选自有商品统一执行 M4 四道硬拦截闸门，返回安全商品列表与各类拦截计数。
2) **WHO** —— `preference_inference.search_active_products`、`rag.search_products`、`rag.recommend_products_for_person`。
3) **INPUT** —— `(Product, score)` 列表、客户 `PersonGuardContext`（全量禁忌、已确认事实、预算上限、近 1 年往来备注、已忽略标签）、`limit`。
4) **OUTPUT** —— `(passed_items, guard_stats)`，其中 `guard_stats` 含 `blocked_status / blocked_taboo / blocked_budget / blocked_recent / blocked_dismissed`。
5) **HAPPY** ——
   - 闸门 1：仅允许 `status IN ('active', 'seasonal')`
   - 闸门 2：全量禁忌 + `_IMPLICIT_TABOO_RULES` 隐性冲突 + 商品 `avoid_taboos`（正文剥离「无坚果/0蔗糖」安全否定词）
   - 闸门 3：`budget_max > 0` 且 `price_min > budget_max * 1.5` 剔除
   - 闸门 4：近 1 年 `ledger` 同款消费/赠礼或已 `dismissed` 精确匹配剔除
6) **EDGE** —— 所有商品均被拦截时返回 `([], guard_stats)`，绝不放宽禁忌闸门凑数。

---

#### `rag.search_products(session, query: str, *, limit=5, category=None, query_vector=None, person_id=None) -> list[dict[str, Any]]`

1) **WHAT** —— 直接在 `products` 表检索 `status IN ('active', 'seasonal')` 商品（语义 + 中文 2-gram/同义词混合），指定 `person_id` 时自动过四道硬闸门。
2) **WHO** —— `rag.search`（`include_products=True` 或 `source_types` 含 `"product"`）、`api/assistant.py::assistant_products`。
3) **INPUT** —— `session`、`query`、`limit`、可选 `category` / `query_vector` / `person_id`。
4) **OUTPUT** —— 统一检索字典列表（`source_type='product'`, `source_id=product.id`, `product_meta={...}`, `score`）。
5) **HAPPY** —— 有向量走 pgvector 余弦 + 关键词融合；无向量走中文 2-gram/同义词关键词打分；带 `person_id` 时调用 `product_guard.filter_products_by_guards` + 语义已忽略防重。
6) **EDGE** —— `pending`/`archived` 商品永不返回；无在售产品时返回 `[]`。

---

#### `rag.recommend_products_for_person(session, person_id: int, *, query: str | None = None, limit: int = 3) -> dict[str, Any]`

1) **WHAT** —— 围绕客户真实已确认画像、偏好、近一年往来与当下场景 `query`，实时经统一 RAG 召回并推送通过四道硬闸门的自有产品。
2) **WHO** —— `api/assistant.py::assistant_person_recommendations`（`q` 非空或 `realtime=True`）、`conversation.build_snapshot`、离线评测 `scripts/eval_rag.py`。
3) **INPUT** —— `session`、`person_id`、可选场景词 `query`、`limit`（上限 5）。
4) **OUTPUT** —— `{person_id, active_product_count, items[], guard_stats}`；每条 item 必含 `product_id / label / price_label / is_seasonal / reason / evidence_fact_ids / evidence_snippets / confidence`。
5) **HAPPY** ——
   - 校验人物存在（404）并查在售/限定产品数（0 则空库自隐返回空）
   - 读取客户 `PersonGuardContext` 与有效已确认事实（排除 `taboo`）；无任何可引用已确认事实时不编造依据直接返回空
   - 组合场景 `query` + 高权重偏好/处境事实构建语义与关键词检索，过四道硬闸门与已忽略语义防重
   - 为每条通过商品绑定最相关的真实 `evidence_fact_ids` 与 `evidence_snippets`；**纯只读，绝不写 `facts` 或 `vector_chunks`**
6) **EDGE** —— 越权 `person_id` 返回 404；全量候选均触禁忌/超预算/近期已购时返回空列表与 `guard_stats`，绝不强推。

---

#### `rag.expand_query_terms(query: str) -> tuple[list[str], list[str]]`

1) **WHAT** —— 将中英文查询拆分为核心检索词与私域同义词扩展词，解决连续无空格中文短句与长尾词召回低的问题。
2) **WHO** —— `rag._keyword_search`、`rag._keyword_score`、`rag._product_text_overlap_score`。
3) **INPUT** —— 原始查询字符串 `query`。
4) **OUTPUT** —— `(core_terms, synonym_terms)` 两个去重词片列表（带上限防 SQL 膨胀）。
5) **HAPPY** —— 按标点/空白切段 → 剔除高频口语虚词（如「推荐」「一下」「请问」）→ 对长中文段抽取 2-gram → 命中私域同义词簇时补充等价词（如「戒糖」↔「控糖/无糖/0蔗糖」、「手信」↔「伴手礼/礼盒」）。
6) **EDGE** —— 空串返回 `([], [])`；单字/短词保留原词兜底。

---

#### `rerank.rerank_documents(query: str, documents: Sequence[str], *, top_n: int | None = None) -> list[float] | None`

1) **WHAT** —— 调用可选轻量 Cross-Encoder（默认硅基流动 `BAAI/bge-reranker-v2-m3`）对候选片段二次精排。
2) **WHO** —— `rag.search`、`scripts/eval_rag.py`。
3) **INPUT** —— `query`、`documents` 文本序列、可选 `top_n`。
4) **OUTPUT** —— 与 `documents` 等长的相关度分数列表 `[0, 1]`；未启用、缺 Key、超时或上游报错时返回 `None` 触发静默回退。
5) **HAPPY** —— `RERANK_ENABLED=True` 且有效 Key 存在 → `POST {base_url}/rerank`（超时 `RERANK_TIMEOUT_S=8s`）→ 按 `index` 还原分数顺序返回。
6) **EDGE** —— `RERANK_ENABLED=False`、文档数 ≤ 1 或任何网络异常绝不抛错，直接返回 `None` 保持混合融合排序。

---

## 5. 逐函数六问（Phase B · `services/preference_inference.py`）

---

#### `cluster_embeddings(vectors: Sequence[Sequence[float]], *, tau: float) -> list[list[int]]`

1) **WHAT** —— 用纯 Python 层次凝聚聚类（Average Linkage）将偏好事实索引划分为高内聚子簇。
2) **WHO** —— `refresh_inferred_preferences`、离线校准脚本与单测。
3) **INPUT** —— 向量列表（`N × D`）与合并阈值 `tau`。
4) **OUTPUT** —— 簇索引列表（如 `[[0, 1], [2]]`），每个内部列表按原下标升序。
5) **HAPPY** ——
   - 预计算 `N × N` 余弦相似度矩阵
   - 初始化 `N` 个单点簇；每轮找到簇间**平均**余弦相似度最大的簇对，若 `>= tau` 则合并，否则终止
6) **EDGE** —— `N == 0` 返回 `[]`；零向量相似度按 `0.0` 处理；杜绝单桥链式塌缩。

---

#### `compute_weighted_centroid(vectors: Sequence[Sequence[float]], weights: Sequence[float]) -> list[float]`

1) **WHAT** —— 计算簇内向量的衰减加权 L2 归一化质心。
2) **WHO** —— `refresh_inferred_preferences`。
3) **INPUT** —— 簇内向量序列与对应有效衰减权重 `eff_weight`。
4) **OUTPUT** —— L2 归一化后的 `list[float]` 质心向量。
5) **HAPPY** —— 计算 `Σ (w_i · v_i)` 并除以 L2 范数。
6) **EDGE** —— 权重全 0 或合向量范数为 0 时抛出 `ValueError` 或由调用方跳过该簇。

---

#### `search_catalog(session, centroid: Sequence[float], *, limit: int = 5) -> list[dict[str, Any]]`

1) **WHAT** —— 用簇质心在公共只读表 `catalog_chunks` 中检索 Top-K 礼赠/生活方式知识卡。
2) **WHO** —— `refresh_inferred_preferences`。
3) **INPUT** —— 归一化质心向量、`limit`（默认 5）。
4) **OUTPUT** —— 知识卡字典列表（含 `code / label / content / meta / score`）。
5) **HAPPY** —— `ORDER BY embedding <=> CAST(:vector AS vector) LIMIT :limit`（`embedding IS NOT NULL`）。
6) **EDGE** —— `catalog_chunks` 为空或全部未向量化时返回 `[]`。

---

#### `search_active_products(session, centroid: Sequence[float] | None, *, cluster_texts: Sequence[str], taboos: Sequence[str], confirmed_contents: Sequence[str], budget_max: Decimal | None, recent_ledger_notes: Sequence[str], dismissed_labels: Sequence[str], limit: int = 5) -> list[dict[str, Any]]`

1) **WHAT** —— 在当前用户的 `products` 表中仅检索 `status IN ('active','seasonal')` 商品，按向量余弦（无向量降级文本相关性）召回并依次执行 4 道硬拦截闸门。
2) **WHO** —— `refresh_inferred_preferences`。
3) **INPUT** —— 簇质心向量、簇事实文本、个人全量禁忌与已确认事实、预算上限、近 1 年已确认往来备注与已忽略标签。
4) **OUTPUT** —— 通过四道硬闸门的自有商品候选列表（含 `id / name / category / price_label / is_seasonal / selling_points / scene_tags / avoid_taboos / score`）。
5) **HAPPY** ——
   - 闸门 1（状态）：只查 `status IN ('active', 'seasonal')`（`pending`/`archived` 绝不进入候选）
   - 闸门 2（禁忌硬碰撞）：逐项检查 `product.avoid_taboos` 与商品名/卖点，命中 `relationships.taboo` / `facts(taboo)` / 全量隐性禁忌事实（坚果过敏/控糖/乳糖不耐/养猫等）直接剔除
   - 闸门 3（预算）：若 `budget_max > 0` 且 `price_min > budget_max * 1.5` 直接剔除
   - 闸门 4（防重与负反馈）：命中近 1 年 `ledger` 同款消费/赠礼或已 `dismissed` 精确匹配直接剔除
6) **EDGE** —— 自有在售产品为 0 或全部被闸门剔除时返回 `[]`，由上层自然回落至 `catalog_chunks`。

---

#### `refresh_inferred_preferences(session, user_id: int, person_id: int, *, respect_cooldown: bool = True, temporary: bool = False) -> list[InferredPreference]`

1) **WHAT** —— 执行抗干扰偏好/产品软建议推断（自有在售产品优先，无命中则回落公共礼赠灵感），将带真实依据且通过 4 道硬闸门的 1–3 条软建议写入 `inferred_preferences`（`temporary=True` 时支持泛客池单次按需匹配且不写入自动刷新循环）。
2) **WHO** —— `POST /api/persons/{person_id}/inferred-preferences/refresh`、`schedule_preference_refresh`、`api/assistant.py`。
3) **INPUT** —— `user_id`、`person_id`、`respect_cooldown`、`temporary`。
4) **OUTPUT** —— 该人当前活跃的 `InferredPreference` 列表（产品模式上限 3 条，礼赠模式上限 5 条）。
5) **HAPPY** ——
   - 校验人物存在（404）；手动刷新命中 5 分钟冷却抛 `RATE_LIMITED` (429)
   - 冷启动门控：有效已确认 `preference` 事实 `< 3` 时清理旧活跃项并返回 `[]`（支持无向量时的降级单簇匹配，以便未配 Embedding 时自有产品库仍可被测试与基础匹配）
   - 自有在售/限定产品 `>= 1` 时优先走 `search_active_products` + `v2_infer_preference.md`；若自有品无命中或全被禁忌/预算拦截，自动回落 `search_catalog`
   - 后置硬校验：① `evidence_fact_ids` 非空且全属本簇真实 `fact.id`；② 再次核验禁忌与预算闸门；③ 已忽略精确与语义（`cos >= 0.85`）防重；④ 自有产品必须存在于在售/限定集合
   - 幂等替换 `status='active'` 行（`temporary=True` 且为泛客池时也可返回即时结果而不触发自动刷新），绝不写 `facts` / `vector_chunks`
6) **EDGE** ——
   - 上游模型失败 → 保留当前活跃列表不清空
   - 跨用户 `person_id` → RLS 下 404

---

#### `list_active_preferences(session, person_id: int) -> list[InferredPreference]`

1) **WHAT** —— 返回某人当前所有 `status='active'` 的偏好软建议。
2) **WHO** —— `GET /api/persons/{person_id}/inferred-preferences`。
3) **INPUT** —— `person_id`。
4) **OUTPUT** —— 按 `confidence DESC, created_at DESC` 排序的活跃软建议列表。
5) **HAPPY** —— 校验 `Person` 存在（404）后查 `inferred_preferences(person_id=person_id, status='active')`。
6) **EDGE** —— 越权 `person_id` 返回 404。

---

#### `dismiss_preference(session, pref_id: int) -> InferredPreference`

1) **WHAT** —— 将一条偏好软建议标记为已忽略，后续同义词不再推荐。
2) **WHO** —— `POST /api/inferred-preferences/{pref_id}/dismiss`。
3) **INPUT** —— `pref_id`。
4) **OUTPUT** —— 更新后的 `InferredPreference`。
5) **HAPPY** —— 查记录（404），若未忽略则置 `status='dismissed'` 与 `dismissed_at=now()` 并提交。
6) **EDGE** —— 重复忽略幂等返回；越权 `pref_id` 在 RLS 下返回 404。

---

#### `schedule_preference_refresh(user_id: int, person_id: int) -> asyncio.Task[None] | None`

1) **WHAT** —— 确认新的 `preference` 事实后，若距上次推断新增确认偏好 `>= 2` 条，异步触发一次刷新。
2) **WHO** —— `confirm.confirm_fact`、`confirm.reassign_fact`、`facts.create_manual_fact`。
3) **INPUT** —— `user_id`、`person_id`。
4) **OUTPUT** —— 后台 `asyncio.Task`（便于测试 `await`）或 `None`。
5) **HAPPY** —— 按 `(user_id, person_id)` 任务去重，在 `scoped_session(user_id)` 内检查增量门槛 `>= 2`，达标后调 `refresh_inferred_preferences(..., respect_cooldown=False)`。
6) **EDGE** —— 后台异常捕获只记 `person_id` 与异常类型，不影响确认/新增主流程。

---

## 变更记录

| 日期 | 版本 | 变更 |
|---|---|---|
| 2026-12-11 | v1.0 | 首版：覆盖 Phase A 分层 RAG 索引/检索与 Phase B 分簇质心偏好推断引擎 |
| 2026-12-24 | v1.1 | v1.1.0 模块 3：新增 `PreferenceFusionConfig`、`compute_persona_prior_score`、`fuse_preference_scores`、`score_and_rank_product_candidates`；严格过滤 `revoked` 事实并拆分输出 `personal_fact_evidences` 与 `persona_tag_evidences` |


---

## v1.1.0 增补 · 通用知识库 Tool（与私域档案物理隔离）

| 函数 | 一句话 | 被谁调用 |
|---|---|---|
| `general_knowledge.search_knowledge` | 离线确定性检索送礼礼仪/茶酒/节令/沟通/避雷知识 | `GET /api/assistant/knowledge` / `conversation.run_turn` |
| `general_knowledge.list_categories` | 列出通用知识分类 | 未来管理/提示展示 |

- **WHAT**：提供零外部依赖、零隐私的通用知识库工具 `keeper_general_knowledge`，支撑闲聊与礼仪/茶酒/人情世故咨询。
- **WHO**：Harness 侧车（`v3_harness_task.md` / `v4_harness_task.md`）与降级对话（`v4_assistant.md` / `v5_assistant.md`）。
- **INPUT**：`q: str`、`category: str | None`、`limit: int`。
- **OUTPUT**：`{query, category, total, items: [{code, category, title, summary, key_points, avoid, tags, score}]}`。
- **HAPPY**：纯常识/闲聊无需绑定联系人，自然流畅回答；`keeper_general_knowledge` 与私域档案工具边界清晰。
- **EDGE**：空查询返回分类前 N 条；无匹配返回空 `items` 不报错。

---

## v1.1.4 增补 · 复合只读工具 `keeper_person_brief`（压缩多跳工具调用）

| 函数 | 一句话 | 被谁调用 |
|---|---|---|
| `conversation.get_person_brief` | 单次 RLS 安全聚合某人档案、人群标签、全量禁忌、已确认事实、近 12 个月往来与互动及关系温度 | `GET /api/assistant/persons/{person_id}/brief`（`keeper_person_brief`） |
| `turn_budget.ToolCircuitBreaker` | 单轮工具调用 3 次同参数连续失败熔断器，抛出稳定 `ErrorCode.TOOL_CIRCUIT_OPEN` | `harness._Runtime.turn` |
| `harness.cancel_turn` | 优雅取消指定用户的在途 Harness 轮次（`SIGUSR2` → 超时回退 `_stop`），防止 `dsh` 进程泄漏 | `assistant_stream.stream_events`、测试 |

#### `conversation.get_person_brief(session, person_id: int, *, ledger_limit: int = 12, fact_limit: int = 30) -> dict[str, Any]`

1) **WHAT** —— 一次聚合返回单个联系人的完整档案简报（基础档案 + `persona_tags` + 全量去重禁忌 + 已确认事实 + 近 12 个月往来与互动统计 + 关系温度与 2×2 落点），把原先 `keeper_person` + `keeper_facts` + `keeper_ledger` + `keeper_temperature` 4–5 跳工具调用压缩为 1 次调用。
2) **WHO** —— `GET /api/assistant/persons/{person_id}/brief`（供 Harness `keeper_person_brief` 工具调用）。
3) **INPUT** —— RLS 作用域 `session`、`person_id: int`、可选 `ledger_limit`（1..50，默认 12）、`fact_limit`（1..50，默认 30）。
4) **OUTPUT** —— `{person_id, profile, persona_tags, taboos, facts, ledger_12m, interactions, temperature}`；全量字段均为最小可读集合，不暴露内部敏感字段。
5) **HAPPY** ——
   - 复用 `person_service.get_person_detail` 校验已确认状态与存在性（RLS 隔离，不写 `where user_id`）
   - 合并 `relationship.taboo` 与 `facts(status='confirmed', category='taboo')` 生成零遗漏去重 `taboos`
   - 仅返回 `status='confirmed'` 事实（严格排除 `pending` / `revoked` / `rejected`）
   - 聚合近 365 天 `status='confirmed'` 往来明细、收支合计与未结清数，以及近 12 个月有效互动数与距上次互动天数
   - 读取 `temperature_service.read(session, person_id)` 返回关系温度与行动落点（泛客池或冷启动返回 `insufficient=True`）
6) **EDGE** ——
   - 不存在、待确认或跨用户 `person_id` → 统一返回 404（`ErrorCode.NOT_FOUND`）
   - 无往来/无事实/冷启动联系人 → 各数组返回空列表、温度返回 `insufficient=True`，绝不报错或编造分数。
