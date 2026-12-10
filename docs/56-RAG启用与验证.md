# 56 · RAG 启用与验证指南

> 适用版本：`ARCHITECTURE` §19.7.12 / §23.13 · `docs/06` §5.16  
> **设计原则**：RAG 是增强链路，不是主流程。未填 `EMBEDDING_API_KEY` 时所有业务照常运行，切片照常落库（`embedding IS NULL`），检索自动降级为关键词匹配；填好 Key 后跑一次 `reindex.py` 即可无缝切换为「向量 + 关键词混合检索」。

---

## 一、全流程链路一览

| 入库来源 | 触发时机 | `source_type` | `scope` | 说明 |
|---|---|---|---|---|
| **已确认事实** | 确认队列通过、改归属确认、档案手填、修改事实内容 | `fact` | `memory` | 待确认（`pending`）与已驳回（`rejected`）**绝不入索引** |
| **已投喂材料** | 截图 / 一句话抽取完成 | `raw_input` | `knowledge` | 依次取 `raw_text` → `ocr_text` → `chat_segments` 对话拼接 |
| **人物综述** | 综述自动/手动重写成功 | `summary` | `memory` | 附带人物昵称，方便语义召回整体画像 |

**混合检索排序口径（`ARCHITECTURE` §23.13）**：
- **向量可用**：合并 pgvector 余弦相似度 `vec`（`1 - (embedding <=> query_vec)`）与查询词命中占比 `kw`（`[0, 1]`），按 `score = 0.8 × max(0, vec) + 0.2 × kw` 降序排序（混合期未补向量的关键词命中记 `0.2 × kw`）。
- **无 Key / 向量失败**：自动降级为纯关键词 OR 匹配（最多取 4 个词），`score = 0.0`。
- **`RAG_ENABLED=false`**：检索直接返回空且不调外部向量接口，但切片照常写入（重新打开后无需重切）。

---

## 二、启用步骤（你只需要填 Key + 跑两行命令）

### 第 1 步：配置环境变量

在项目根目录 `.env` 填写硅基流动（SiliconFlow）API Key（不进 git，不要发到聊天里）：

```bash
RAG_ENABLED=true
EMBEDDING_BASE_URL=https://api.siliconflow.cn/v1
EMBEDDING_MODEL=BAAI/bge-m3
EMBEDDING_API_KEY=sk-你的硅基流动Key
# 维度固定 1024（BAAI/bge-m3 原生 1024 维，与 vector(1024) 完美匹配，无需迁移）
# EMBEDDING_DIM=1024
```

如后端正在运行，执行 `./start.sh restart`（或重启 `./dev.sh`）使配置生效。

### 第 2 步：先预览再幂等回填向量

```bash
cd /Users/xamic/Customers_System/backend

# 1. 先自检当前状态（只读，不打印密钥）
uv run python scripts/check_rag.py

# 2. 试跑预览（不改库，确认待索引条数）
uv run python scripts/reindex.py --dry-run

# 3. 正式回填（幂等：已有向量且原文未变会自动跳过，可按 --user 或 --person 缩小范围）
uv run python scripts/reindex.py

# 4. 再次自检，确认「带向量切片数 > 0」且状态变为「向量 + 关键词混合检索」
uv run python scripts/check_rag.py
```

### 第 3 步：验收判据（三项全过即生效）

1. **未填 Key 时**：`check_rag.py` 正常退出 0，明确报告 `EMBEDDING_API_KEY: 未填` 与 `降级中（纯关键词检索）`。
2. **填完 Key + 回填后**：`check_rag.py` 报告 `embedding IS NOT NULL` 数量 `> 0`（而非只看"检索有返回"，因为降级关键词也能返回结果）。
3. **语义召回实测**：在助理对话页问一句**不含原词但语义相近**的问题（例如档案写「只喝白茶」，问「谁平时偏好清淡茶叶」），助理能经 `keeper_search` 召回并引用正确出处。

---

## 三、常用参数与成本估算

| 命令 | 作用 |
|---|---|
| `uv run python scripts/check_rag.py` | 全库只读健康检查（按用户走 RLS） |
| `uv run python scripts/reindex.py --dry-run` | 预览待回填的事实 / 材料 / 综述数量，不写库 |
| `uv run python scripts/reindex.py --user <id>` | 只回填指定账号 |
| `uv run python scripts/reindex.py --person <id>` | 只回填指定联系人（可搭配 `--user`） |
| `uv run python scripts/reindex.py --force` | 无 Key 时强制补齐纯文本切片（**不会清空已有向量**，仅补缺失切片或变更内容） |

**成本估算**：硅基流动 `BAAI/bge-m3`（原生 1024 维、支持 8192 tokens，中英文语义检索效果极佳）当前免费 / 极低单价；20 人私域规模全量回填一次仅需数次批量请求（每批 ≤20 条），日常增量几乎零成本。
