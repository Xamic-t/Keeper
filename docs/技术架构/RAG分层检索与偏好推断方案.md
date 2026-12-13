# 63 · 私域客户画像 RAG 分层检索与抗干扰偏好推断 · 交接方案

> 2026-12-11 · 状态：**设计定稿（用户已拍板核心取舍），待后端 Agent 按两阶段施工**
> 基准版本：Migration Head `0020` / 多模态抽取 `v5` / PostgreSQL 17 + pgvector / `BAAI/bge-m3`（1024 维）
> 用途：作为后端接手者的唯一施工蓝图，以及更新 `ARCHITECTURE`、`docs/06`、`docs/07`、`specs/` 的前置依据。

---

## 0. 接手者开工前必知

1. **必读顺序（不要跳）**：
   `AGENTS.md` → `docs/CONSTITUTION.md` → `docs/ARCHITECTURE.md` §11 / §15 / §19.6 / §23.13 → `docs/06-数据库设计.md` §5.7 / §5.16 → `docs/07-后端设计.md` → `backend/app/services/rag.py` / `backend/app/models/vector.py` / `backend/app/models/fact.py` / `backend/app/services/reminder.py`。
2. **硬红线（违反就是返工）**：
   - **先改文档再改代码**（宪法纪律 2）：动表先改 `docs/06`，动接口先改 `docs/07`，新增函数先在 `specs/` 补清单与六问（WHAT/WHO/INPUT/OUTPUT/HAPPY/EDGE）。
   - **RLS 纪律**：所有新表必须 `ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY` + 授权 `keeper_app`；业务查询一律**不写 `where user_id`**；登记点只走 `db.scoped_session(user_id)`。
   - **最小必要封装（宪法纪律 1 / §19.6）**：**不在 `0021` 预留无写入源的空列 `domain`**；不引入 `scikit-learn` / `scipy` 等重型 ML 依赖（20 人规模单人几十条向量，纯 Python 约 25 行即可完成层次凝聚聚类）。
   - **猜测绝不污染 `facts` 主表**：偏好推断产物存独立软建议表 `inferred_preferences`，**禁止写入 `facts` 或 `vector_chunks`**，绝不通过一次点击把未经对方证实的猜测洗白成客观事实。
   - **改 Prompt 纪律**：修改提醒/话术 Prompt 必须新建 `vN` 文件并升对应 service 的 `PROMPT_VERSION`，严禁原地改 `v1_reminder.md` 或 `v5_extract.md`。
   - **隐私与密钥红线**：不读 `.env`，不打印密钥或人名/原文日志；日志只记 `person_id` / `chunk_id` / `cluster_count`。
   - **不擅自 commit / push**：完成测试与双账号 RLS 验收后汇报，等用户确认。

---

## 1. 背景、现状核实与已拍板决策

### 1.1 仓库现状核实

- **RAG 三条入库链路**（`backend/app/services/rag.py`）：
  - 已确认事实：`source_type='fact'`, `scope='memory'`
  - 已处理投喂材料：`source_type='raw_input'`, `scope='knowledge'`（`CHUNK_SIZE=400`, `CHUNK_OVERLAP=60`）
  - 人物综述：`source_type='summary'`, `scope='memory'`
- **现有缺口**：
  1. `facts` 表自迁移 `0015` 起已有 `layer`（`meta` / `behavior` / `attitude`）与 `category`（`permanent` / `taboo` / `structure` / `preference` / `situation` / `mood`），但 `rag.index_fact()` 仅传入 `fact.content`，`vector_chunks` 丢失了结构化维度。
  2. `rag.search()` / `_hybrid_search()` / `_vector_search()` / `_keyword_search()` 目前既无 `person_id` 过滤，也无 `source_type` / `layer` / `category` / 排除 `taboo` 过滤。
  3. 提醒/话术生成（`backend/app/services/reminder.py`）目前直接 SQL 查 `profile.select_facts_for_summary()`，未按「偏好切入点 vs 作息行为与禁忌边界」做双轨分区注入。

### 1.2 核心痛点

1. **跨层混算干扰**：将生活作息/习惯（如「晚上 12:00 睡觉」，属 `behavior / structure`）与消费偏好（如「喜欢香水、护手霜」，属 `preference`）混在同一检索集或均值向量里，拉偏语义中心。
2. **跨领域偏好稀释**：即便同属 `preference`，把孤立的「喜欢吃土豆」与「喜欢香水、护手霜」直接求平均，也会稀释核心兴趣簇语义。
3. **无依据盲猜风险**：纯靠 LLM 自由发散推断潜在偏好，容易脱离证据或撞上雷区。

### 1.3 用户已拍板的三项核心决策（2026-12-11）

| 编号 | 决策项 | 定稿结论 |
|---|---|---|
| **R-A** | 推断结果存储定位 | **独立软建议表 `inferred_preferences`**（仅展示「推测可能喜欢 X，依据：…」，可忽略，**不进 `facts` 主表、不进 `vector_chunks`**）。只有用户实际送礼/互动得到对方反馈后，才经正常投喂沉淀为 `facts` |
| **R-B** | 分簇与推断技术路线 | **坚持基于 Embedding + RAG 落地**：用**层次凝聚聚类（Average Linkage）**替代单链连通分量防链式塌缩 → 计算衰减加权簇质心 → 走 `pgvector` 检索**内置礼赠/生活方式知识库（`scope='knowledge', source_type='gift_catalog', person_id IS NULL`）+ 原始对话上下文回溯（`source_type='raw_input'`）** → LLM 精排 + 禁忌与已忽略词双重拦截 |
| **R-C** | 分期节奏 | 拆为 **Phase A（Migration 0021 + RAG 全链路过滤 + 话术双轨注入）** 与 **Phase B（分簇质心 RAG 偏好推断引擎 + `inferred_preferences`）** 两阶段推进 |

---

## 2. Phase A · RAG 分层元数据、全链路过滤与话术双轨注入

> 目标：最小改动补齐 RAG 结构化过滤（含无向量降级路径），并立刻让提醒/话术享受到双轨防干扰收益。

### 2.1 数据层改造（Migration `0021`）

**只加当前有写入源的两列 `layer` 和 `category`，不预留空列 `domain`。**

```sql
-- Migration 0021: add layer and category to vector_chunks
ALTER TABLE vector_chunks
  ADD COLUMN layer VARCHAR(32) NULL,
  ADD COLUMN category VARCHAR(32) NULL;

-- 联合索引：加速按用户 + 人物 + 来源 + 类目/层级下推过滤（兼容 RLS）
CREATE INDEX ix_vector_chunks_person_filter
  ON vector_chunks (user_id, person_id, source_type, category, layer);

-- 历史 fact 切片零 Embedding 成本 SQL 回填（raw_input / summary 保持 NULL）
UPDATE vector_chunks vc
SET
  layer = f.layer,
  category = f.category
FROM facts f
WHERE vc.source_type = 'fact'
  AND vc.source_id = f.id
  AND vc.user_id = f.user_id;
```

**ORM 同步注意（踩坑提示 R3-02）**：
- `backend/app/models/vector.py` 的 `VectorChunk` 必须同步声明 `layer`、`category` 与 `Index("ix_vector_chunks_person_filter", ...)`，防止后续 `alembic revision --autogenerate` 误删索引。
- 同步更新 `docs/06-数据库设计.md` §5.16。

### 2.2 写入侧改造（`backend/app/services/rag.py`）

1. `index_source()` 新增可选参数：`layer: str | None = None`、`category: str | None = None`。
2. **必须更新 `same_shape` 幂等判断**（`rag.py` 当前第 132–136 行）：
   - 将 `row.layer == layer and row.category == category` 纳入 `same_shape`。
   - 否则当历史事实补齐了 `layer` 或 `category` 变化时，幂等短路会静默跳过更新。
   - **优化**：若仅 `layer`/`category` 变化而 `content` 与 `embedding` 均未变，可原位 `UPDATE` 元数据列而**不重调 Embedding 接口**。
3. `index_fact(session, fact)` 调用 `index_source()` 时透传 `layer=fact.layer, category=fact.category`。
4. 检查 `backend/scripts/reindex.py`：`index_fact` 走同一路径，无需额外改写，跑一次 `--dry-run` 确认兼容。

### 2.3 检索侧全链路过滤（含降级路径）

改造 `rag.search()`、`_hybrid_search()`、`_vector_search()`、**以及无向量降级路径 `_keyword_search()`**，全部统一接受以下可选过滤参数（默认 `None`，保持现有调用 100% 向后兼容）：

| 参数 | 类型 | 说明 |
|---|---|---|
| `person_id` | `int \| None` | 仅限某个人的记忆（单人画像/话术场景必填；跨人检索传 `None`） |
| `source_types` | `Sequence[str] \| None` | 如 `["fact"]` 隔离原始聊天切片，或 `["gift_catalog"]` 仅查知识库 |
| `layers` | `Sequence[str] \| None` | 如 `["attitude"]`、`["behavior"]` |
| `categories` | `Sequence[str] \| None` | 如 `["preference"]`、`["taboo"]` |
| `exclude_categories` | `Sequence[str] \| None` | 如 `["taboo"]`，正向召回时排除雷区（注意 SQL 处理 `NULL`：`category IS NULL OR category NOT IN (...)`，防止把 `raw_input`/`summary` 的 `NULL` 误过滤掉！） |
| `scopes` | `Sequence[str] \| None` | 如 `["memory"]` 或 `["knowledge"]` |

> **关键陷阱**：
> 1. SQL 中 `category NOT IN (...)` 会把 `category IS NULL` 的行过滤掉！`exclude_categories` 必须写成 `(category IS NULL OR NOT (category = ANY(:exclude_categories)))`。
> 2. `_vector_search()` 和 `_keyword_search()` **必须共享同一套过滤口径**，否则在未配 Embedding Key 降级纯关键词时，`taboo` 和 `raw_input` 会泄漏进检索结果。
> 3. `search()` 返回的 dict 增加 `layer` 与 `category` 字段。
> 4. 检索均在 RLS 会话下运行，SQL **禁止**出现 `where user_id`。

### 2.4 话术与提醒「双轨注入」（`backend/app/services/reminder.py`）

> 注意：`reminder.py` 面向 20 人核心圈，单人已确认事实仅几十条，直接由关系库 SQL 读取全量有效事实按双轨分区拼装 Prompt，**比走向量检索更准且零漏召回**。

1. 新建 `backend/prompts/v2_reminder.md`（不原地改 `v1_reminder.md`），并在 `reminder.py` 升 `PROMPT_VERSION = "v2"`，同步更新 `docs/prompts/README.md` 与 `GET /api/settings` 展示。
2. 在 `_render_prompt()` 中将事实上下文拆分为严格隔离的两个区块：

```text
【区块 A：偏好与话题切入点】（来源：已确认 preference 事实 + 近 60 天非忙事 situation + 已确认人设标签）
- 仅用于决定「聊什么 / 送什么方向」

【区块 B：行为习惯与硬边界约束】（来源：behavior / structure 类作息习惯 + relationships.taboo + facts(category='taboo') 全量）
- 作息/习惯：仅用于约束联系时机与场景切入（如晚睡可自然结合助眠/晚间放松，严禁当作消费偏好本身）
- 禁忌雷区：绝对硬约束，任何建议与话术不得触碰，冲突直接舍弃
```

3. 保持原有硬规则不变：`reasons` 为空时降级为只报日期，不编内容。

---

## 3. Phase B · 基于分簇质心 RAG 的抗干扰偏好推断引擎

> 目标：真正把 `pgvector` + `BAAI/bge-m3` 的 RAG 能力用在对的地方——**单人偏好去噪分簇 + 簇质心检索礼赠/生活方式知识库 + 原始对话语境回溯 + 禁忌/负反馈硬拦截**，产出可解释、可追溯的软建议。

### 3.1 为什么这样设计 RAG 才有效（解决核心算法盲区）

| 朴素做法的坑 | 本方案的解法 |
|---|---|
| 直接拿短句做单链连通分量（`cos >= 0.65`）：只要有一条桥接句（如「牛奶味护手霜」），「吃喝」和「个护」就会发生**链式塌缩**粘成一团 | 改用**层次凝聚聚类（Average Linkage，平均链）**：两簇合并要求簇间所有成员对的**平均**余弦相似度 `>= τ`，杜绝单桥塌缩 |
| 在 `bge-m3` 语义空间里，「巧克力/牛奶」往往离「土豆」更近，未必跟「香水/护手霜」聚成一簇 | 引入**内置礼赠与生活方式知识库（`scope='knowledge', source_type='gift_catalog', person_id IS NULL`）**：知识卡按**人群场景与组合特征**编写（如「无火香薰：适合喜欢香水、护手霜、注重居家仪式感与夜间放松的人群」）。个护簇质心召回香薰/护手礼盒，甜饮簇质心召回精品茶饮/热巧，孤立的「吃土豆」（`size=1`）不建质心不污染检索，多簇召回结果在融合层与行为轨（如「12点睡→助眠」）交叉加分 |
| 阈值 `τ` 拍脑袋写死 `0.65–0.75`，不同 Embedding 模型分布差异大 | 提供离线校准脚本 `backend/scripts/calibrate_cluster_tau.py`，先用当前 `BAAI/bge-m3` 对正负样本偏好句对实测余弦分布，再用轮廓系数 / F1 确定默认 `τ` |
| 用向量相似度过滤禁忌容易踩否定词陷阱（「闻不得浓香」vs「香薰」距离不近；「不吃香菜」vs「香菜」极近） | 禁忌拦截采用**全量禁忌注入 LLM 显式核查 + 规则关键词黑名单**；向量查重只用于**防止重复推荐已忽略的近义词**（如忽略「香薰」后拦截「无火香氛」，`cos >= 0.85`） |

### 3.2 内置知识库切片设计（复用 `vector_chunks` 既有 `knowledge` 域）

`models/vector.py` 与 `docs/06` §5.16 本就设计了 `person_id = NULL` + `scope = 'knowledge'` 用于存放无归属人的公共知识切片。

1. **知识卡源文件**：`backend/data/gift_catalog.json`（进 git，80–150 条轻量精选条目，覆盖私域高客单/主播哥姐常见礼赠与生活兴趣品类：茶饮、香氛个护、居家助眠、宠物、养生滋补、亲子文创、户外运动、商务伴手礼等）。每条结构：
   ```json
   {
     "code": "reed_diffuser",
     "label": "无火香薰",
     "scene_tags": ["居家仪式感", "夜间放松", "助眠"],
     "affinity_clues": "适合平时喜欢香水、护手霜、注重气味体验与居家氛围的人群",
     "budget_band": "150-500",
     "avoid_taboos": ["鼻炎", "花粉过敏", "对香味敏感", "养猫忌精油"]
   }
   ```
2. **入库与 RLS 兼容注意（非常关键！）**：
   - `vector_chunks` 开启了按 `user_id` 的 RLS！因此公共知识卡不能用 `user_id=NULL`（`user_id` 列是 `NOT NULL`）。
   - **两条可行路径（施工前需确认，推荐路径 1）**：
     - **路径 1（推荐，零改 RLS 风险）**：新建无 RLS 只读公共表 `catalog_chunks (id, code UNIQUE, label, content, meta JSONB, embedding vector(1024), updated_at)`，仅存公共品类词典（不含任何用户数据、无隐私风险），`GRANT SELECT ON catalog_chunks TO keeper_app`。由一次性幂等脚本 `backend/scripts/seed_catalog.py` 向量化写入。这样既绝对不触碰业务表 `vector_chunks` 的 RLS 策略，也避免每个用户重复存 150 份冗余向量！
     - **路径 2**：按用户拷贝写入 `vector_chunks(scope='knowledge', source_type='gift_catalog', person_id=NULL)`（多用户会有冗余，且新建用户需播种）。
   - **强烈建议采用路径 1（独立只读公共字典表 `catalog_chunks`）**，并在 `docs/06` 明确标注其为非用户数据的公共静态词典表（与 `users` 一样列入 `tests/test_rls_metadata.py` 白名单并注明理由）。

### 3.3 独立软建议表（Migration `0022`：`inferred_preferences`）

```sql
-- Migration 0022: inferred_preferences + catalog_chunks
CREATE TABLE inferred_preferences (
  id                SERIAL PRIMARY KEY,
  user_id           INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  person_id         INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
  label             VARCHAR(80) NOT NULL,           -- 如「无火香薰」
  reason            TEXT NOT NULL,                  -- 简短可读依据（禁止空）
  cluster_summary   VARCHAR(120) NULL,              -- 所属偏好簇摘要，如「气味与个护偏好」
  evidence_fact_ids JSONB NOT NULL DEFAULT '[]'::jsonb, -- 引用的已确认 facts.id 数组（必填非空）
  catalog_code      VARCHAR(64) NULL,               -- 命中的知识卡 code（可空）
  confidence        DOUBLE PRECISION NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
  status            VARCHAR(20) NOT NULL DEFAULT 'active'
                      CHECK (status IN ('active', 'dismissed')),
  dismissed_at      TIMESTAMPTZ NULL,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX ix_inferred_pref_person_status
  ON inferred_preferences (person_id, status);
CREATE UNIQUE INDEX uq_inferred_pref_person_label
  ON inferred_preferences (person_id, lower(label));

-- RLS + FORCE + keeper_app 授权（严格对齐 docs/06 §15）
ALTER TABLE inferred_preferences ENABLE ROW LEVEL SECURITY;
ALTER TABLE inferred_preferences FORCE ROW LEVEL SECURITY;
CREATE POLICY inferred_preferences_isolation ON inferred_preferences
  USING (user_id = current_setting('app.user_id', true)::int)
  WITH CHECK (user_id = current_setting('app.user_id', true)::int);
GRANT SELECT, INSERT, UPDATE, DELETE ON inferred_preferences TO keeper_app;
GRANT USAGE, SELECT ON SEQUENCE inferred_preferences_id_seq TO keeper_app;
```

### 3.4 四步确定性推断引擎（`backend/app/services/preference_inference.py`）

新增独立 Prompt `backend/prompts/v1_infer_preference.md`（不碰 `v5_extract.md`）。

- **步骤 1 · 精准取数与冷启动门控**
  - 查询目标 `person_id` 下 `facts(status='confirmed', category='preference')` 关联 `vector_chunks(source_type='fact', embedding IS NOT NULL)`。
  - 计算每条事实的有效衰减权重：`eff_weight = fact.weight * exp(-age_days / (fact.half_life_days or 180))`，过滤 `eff_weight < 0.15` 的陈旧记录。
  - **冷启动门控**：有效 `preference` 事实数 `< 3`（或无向量降级）时直接返回空，不编造猜测。
  - 并行拉取：① 行为/结构轨道 `facts(status='confirmed', layer='behavior' OR category='structure')`；② 全量禁忌 `relationships.taboo` + `facts(status='confirmed', category='taboo')`；③ 历史已忽略建议 `inferred_preferences(status='dismissed')`。

- **步骤 2 · 内存层次凝聚聚类（Average Linkage）与加权质心**
  - 对取出的 `N` 条向量计算 `N × N` 余弦相似度矩阵（`N` 通常在 3–50，纯 Python 毫秒级）。
  - 执行 **Average Linkage 凝聚聚类**：每轮合并簇间平均余弦相似度最大的两个簇，直到最大簇间均值 `< τ`（由 `calibrate_cluster_tau.py` 针对 `BAAI/bge-m3` 实测校准：**正样本 22 对中位数 0.6569 / 均值 0.6697，负样本 22 对中位数 0.5236 / 均值 0.5274**；抗干扰 F0.5 最优阈值 **`τ = 0.63`**，`F0.5 = 0.8511, P = 0.8889, R = 0.7273`）。
  - 筛选**高内聚子簇（`len(cluster) >= 2`）**；孤立节点（如「吃土豆」，`len == 1`）保留展示但不构建质心、不触发推断。
  - 对每个有效子簇 `C_k` 计算衰减加权归一化质心：
    `c_k = normalize(Σ_{i ∈ C_k} eff_weight_i · v_i)`。

- **步骤 3 · 双路 RAG 召回 + LLM 精排 + 禁忌与防重拦截**
  - **知识库 RAG**：用 `c_k` 查 `catalog_chunks` Top-5（余弦距离 `<=>`），得到结构化候选品类与避坑标签（如 `avoid_taboos`）。
  - **证据回溯 RAG**：用 `c_k` 调用 `rag.search(..., person_id=person_id, source_types=['raw_input'], limit=3)`，取回原始对话片段作为语境补充。
  - **LLM 精排生成**（`v1_infer_preference.md`）：输入按双轨组织：
    - 子簇已确认事实（附 `fact.id`）
    - RAG 召回的 Top-5 候选知识卡
    - 原始对话语境片段
    - 行为习惯（仅作场景参考，如晚睡→助眠加分）
    - 全量禁忌雷区（硬排除）
    - 历史已忽略词列表（硬排除，禁止推荐近义项）
    - 输出严格 JSON：每个子簇最多 1–2 条，单人活跃建议上限 5 条；**缺 `evidence_fact_ids` 或 `evidence_fact_ids` 不属于该子簇真实 `fact.id` 一律丢弃**。
  - **后置硬校验**：
    1. 规则拦截：命中 `relationships.taboo` / `facts(taboo)` / 知识卡 `avoid_taboos` 与用户事实冲突（例如档案有「养猫」而知识卡标注「养猫忌精油」）直接丢弃。
    2. 负反馈语义防重：对新建议 `label` 算向量，若与任何 `status='dismissed'` 项的余弦相似度 `>= 0.85`（防「香薰」被换壳成「无火香氛」），直接丢弃。

- **步骤 4 · 软建议入库与触发节流**
  - 写入 `inferred_preferences(status='active')`，按 `(person_id, lower(label))` 幂等去重；**绝不写入 `facts` 或 `vector_chunks`**。
  - **触发时机**：
    - 手动按需：`POST /api/persons/{id}/inferred-preferences/refresh`（带 5 分钟冷却节流）。
    - 增量异步：每次确认新的 `preference` 事实后，若该人距上次推断新增确认偏好 `>= 2` 条，异步触发刷新。
  - **API 契约（待补进 `docs/07` 与 `specs/`）**：
    - `GET /api/persons/{id}/inferred-preferences`（仅返回 `status='active'`）
    - `POST /api/persons/{id}/inferred-preferences/refresh`（手动触发重算）
    - `POST /api/inferred-preferences/{id}/dismiss`（标记忽略，写入 `dismissed_at`，后续防重）

---

## 4. 实施清单与分阶段验收标准

### Phase A 施工顺序

1. 文档更新：`docs/06`（§5.16 `vector_chunks` 新增 `layer`/`category` 与索引）、`ARCHITECTURE` §23.13、`specs/` 对应函数六问、`docs/prompts/README.md`。
2. 迁移 `0021`：`alembic` 建迁移 + 更新 `models/vector.py` + `alembic upgrade head` 验证历史 `fact` 切片回填。
3. 改 `backend/app/services/rag.py`：写入透传 + `same_shape` 更新 + `_vector_search` / `_keyword_search` / `_hybrid_search` / `search` 统一过滤（含 `person_id` 与 `exclude_categories` 的 `NULL` 安全处理）。
4. 改 `backend/app/services/reminder.py` + 新建 `backend/prompts/v2_reminder.md`：实现双轨注入，升 `PROMPT_VERSION`。
5. 单测与验证：
   - 构造测试人（香水 / 护手霜 / 土豆 / 12 点睡觉 / 禁忌不吃香菜），断言：
     - `rag.search(..., person_id=p.id, source_types=['fact'], categories=['preference'])` 召回不含「12 点睡觉」和 `raw_input`；
     - 无向量降级 `_keyword_search` 同样严格隔离 `taboo` 和 `raw_input`；
     - `exclude_categories=['taboo']` 不会误杀 `category IS NULL` 的 `raw_input`；
     - 双账号 RLS 交叉验证通过；
   - `uv run pytest -q`、`uv run ruff check .`、`uv run python scripts/check_api_docs.py` 全绿。

### Phase B 施工顺序

1. 离线校准：编写 `backend/scripts/calibrate_cluster_tau.py`，用 `BAAI/bge-m3` 实测 20 组正负中文偏好短句对，记录实测最优阈值 `τ` 并写进本方案与代码注释。
2. 知识库准备：编写 `backend/data/gift_catalog.json`（80–150 条）与幂等脚本 `backend/scripts/seed_catalog.py`。
3. 文档更新：`docs/06`（`inferred_preferences` + `catalog_chunks`）、`docs/07`（3 条端点）、`specs/` 函数六问、`tests/test_rls_metadata.py`（核验 `inferred_preferences` 有 RLS，`catalog_chunks` 列入公共字典白名单）。
4. 迁移 `0022` + `models/` + `services/preference_inference.py` + `prompts/v1_infer_preference.md` + `api/` 路由挂载。
5. 单测与验证：
   - 抗干扰测试：验证「12 点睡觉」不进偏好聚类、「吃土豆」单点不拉偏「香水/护手霜」质心、知识库 RAG 正确召回候选、命中禁忌被拦截、无 `evidence_fact_ids` 被丢弃、忽略某项后近义词被拦截、结果绝不写入 `facts` 表；
   - 双账号 RLS 交叉验证（B 账号无法读取或忽略 A 账号的 `inferred_preferences`）；
   - `uv run pytest -q`、`uv run ruff check .`、`uv run python scripts/check_api_docs.py` 全绿。

### 毕设论文消融实验建议（顺带产出答辩证据）

可在离线评估集上对比三组口径，直接作为论文实验章节支撑：
- **Baseline**：无过滤全量 `vector_chunks` 检索 + 单轨 Prompt
- **+ Phase A**：分层过滤（`layer`/`category` + 排除 `taboo`）+ 双轨 Prompt 注入
- **+ Phase B**：Average Linkage 分簇质心 + `catalog_chunks` 知识库 RAG + 禁忌/负反馈拦截
- 评估指标：跨层噪声侵入率、禁忌违规率、依据可溯源率（`evidence_fact_ids` 有效率）、人工盲评话术/选礼贴合度。

---

## 5. 给下一任后端 Agent 的接手提示词（可直接复制）

> 你正在接手 **Keeper**（`/Users/xamic/Customers_System`）的后端任务：**RAG 分层检索与抗干扰偏好推断**。
> 完整设计方案与分阶段约束已定稿于 `docs/63-RAG分层检索与偏好推断交接方案.md`。
>
> 请先按顺序阅读：`AGENTS.md` → `docs/CONSTITUTION.md` → `docs/63-RAG分层检索与偏好推断交接方案.md` → `backend/app/services/rag.py` / `backend/app/models/vector.py` / `backend/app/models/fact.py` / `backend/app/services/reminder.py`。
>
> 严格遵守文档先行纪律、RLS/不写 `where user_id`、最小必要封装（不预留空列 `domain`）、猜测不污染 `facts` 主表、改 Prompt 必新建 `vN` 等硬规则，**先完成 Phase A（Migration 0021 + RAG 全链路过滤含降级路径 + 话术双轨注入）并全量验收通过后，再推进 Phase B（`calibrate_cluster_tau.py` 实测校准 + `catalog_chunks` + `inferred_preferences` 独立软建议表与推断引擎）**。每阶段跑通 `uv run pytest -q`、`uv run ruff check .`、`uv run python scripts/check_api_docs.py` 及双账号 RLS 交叉验证后再汇报，未经我点头不要 commit / push。
