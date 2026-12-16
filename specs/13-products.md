# 13 · 轻量产品库与 Excel 批量导入 Spec

> 对应文件：`models/product.py`、`services/product.py`、`services/product_import.py`、`api/products.py`、`prompts/v1_product_enrich.md`
> 对应设计：`docs/67` §1.2 / §2 / §5.1–5.3 / §5.6、`docs/68` Batch M3、`docs/06` `products`
> 依赖：`products`（ENABLE + FORCE RLS）、`openpyxl`

---

## 1. 这个板块解决什么问题

**一句话**：让个体店主 10 分钟导入自己的在售商品并维护卖点/禁忌标签；当用户产品库为空（0 件在售/限定）时，全站所有推品区块自动隐身。

三条红线：
1. **空库自隐**：`active_count == 0`（无 `active`/`seasonal` 商品）时全站零空白推品框，与 v1.0 体验完全一致。
2. **人工确认闸门**：Excel 导入与 AI 补全结果只写 `status='pending'`，经用户审核确认后才转正并向量化；AI 超时/无 Key 绝不阻断导入。
3. **重名安全与租户隔离**：非 `pending` 同名（忽略大小写）由部分唯一索引防重；所有业务查询不写 `where user_id`，由 PostgreSQL RLS 强制隔离。

---

## 2. 函数清单

| 函数 | 一句话 | 被谁调用 |
|---|---|---|
| `product.count_active_products` | 统计当前用户在售/季节限定商品数（空库自隐依据） | `GET /api/products`、M4 推品引擎 |
| `product.list_products` | 按状态/分类/关键词查商品列表（默认不含 pending） | `GET /api/products` |
| `product.create_product` | 手动新建单品（直接生效并向量化） | `POST /api/products` |
| `product.update_product` | 修改单品字段或一键切换状态，文本变更时自动重算向量 | `PATCH /api/products/{product_id}` |
| `product.delete_product` | 删除单品（越权/不存在 404） | `DELETE /api/products/{product_id}` |
| `product_import.build_template_xlsx` | 生成 3 行示例标准 `.xlsx` 模板 | `GET /api/products/import/template` |
| `product_import.preview_import` | 校验并读取 `.xlsx`/`.csv` 表头、前 5 行样本与列映射建议 | `POST /api/products/import/preview` |
| `product_import.parse_and_stage_import` | 解析全表、标注重名冲突、可选 AI 补全并落 `pending` 暂存 | `POST /api/products/import/parse`、`conversation` |
| `product_import.get_staged_import_batch` | 按 `batch_id` 读取当前用户待审核暂存批次并重算重名冲突 | `GET /api/products/import/{batch_id}` |
| `product_import.stage_products_from_text` | 解析对话中发送的商品清单文本（LLM 抽取 + 正则行降级）并落 `pending` 暂存 | `conversation`、`assistant_stream` |
| `product_import.confirm_import_batch` | 人工审核确认：支持逐条微调、重名覆盖或跳过、转正并批量向量化 | `POST /api/products/import/{batch_id}/confirm` |
| `chat_intent.classify_chat_intent` | 显式识别对话输入意图（聊天投喂 / 产品表格 / 商品清单文本 / 查人查品 / 选礼推品 / 写动作 / 纯应答） | `conversation`、`assistant_stream` |

---

## 3. 逐函数六问

#### `product.list_products(session, *, status=None, category=None, q=None, include_pending=False) -> list[Product]`
1) **WHAT** —— 按可选状态/分类/关键词查询当前用户的商品列表。
2) **WHO** —— `GET /api/products`、助理工具 `keeper_products`（M4）。
3) **INPUT** —— `session`（带 RLS）、`status`/`category`/`q`/`include_pending`。
4) **OUTPUT** —— 按 `updated_at DESC, id DESC` 排序的 `Product` 列表。
5) **HAPPY** —— 默认过滤 `status != 'pending'`；按条件拼接 `status`/`category`/`ILIKE`；RLS 自动隔离。
6) **EDGE** —— 空库返回 `[]`（200）。

#### `product.create_product(session, user_id, **fields) -> Product`
1) **WHAT** —— 手动新增单品并立即生效（`active`/`seasonal`），自动计算检索向量。
2) **WHO** —— `POST /api/products`。
3) **INPUT** —— `session`、`user_id`、名称（必填）、分类/价格区间/状态/卖点/场景/人群/禁忌标签。
4) **OUTPUT** —— 新建的 `Product`。
5) **HAPPY** —— 校验重名（同用户下 `lower(name)` 非 pending 唯一，冲突报 409 `CONFLICT`）→ 校验 `price_min <= price_max` → 计算 embedding（失败降级 `None`）→ 写库 commit。
6) **EDGE** —— 无 `EMBEDDING_API_KEY` 时正常入库，`embedding=None`。

#### `product.update_product(session, product_id: int, changes: dict) -> Product`
1) **WHAT** —— 修改单品字段或一键上下架，卖点/场景/人群/禁忌变化时自动刷新向量。
2) **WHO** —— `PATCH /api/products/{product_id}`。
3) **INPUT** —— `session`、`product_id`、PATCH 变更字典。
4) **OUTPUT** —— 更新后的 `Product`。
5) **HAPPY** —— 查商品（不存在/跨用户 404）→ 改名时查重（409）→ 校验价格区间 → 若语义字段变化则刷新 `embedding` → commit。
6) **EDGE** —— 空 PATCH 原样返回；下架（`archived`）立即退出推荐候选。

#### `product.delete_product(session, product_id: int) -> None`
1) **WHAT** —— 删除单品。
2) **WHO** —— `DELETE /api/products/{product_id}`。
3) **INPUT** —— `session`、`product_id`。
4) **OUTPUT** —— 无（204）。
5) **HAPPY** —— 查商品（404）→ `session.delete` → commit（M4 阶段外键 `ON DELETE CASCADE` 自动清理软建议）。
6) **EDGE** —— 越权删除返回 404。

#### `product_import.preview_import(filename: str, content: bytes) -> ImportPreview`
1) **WHAT** —— 读取 `.xlsx` 或 `.csv` 表头与前 5 行样本，自动猜测列映射。
2) **WHO** —— `POST /api/products/import/preview`。
3) **INPUT** —— 文件名与二进制内容（上限 5MB、500 行）。
4) **OUTPUT** —— `{headers, sample_rows, total_rows, suggested_mapping}`。
5) **HAPPY** —— 校验扩展名与 5MB 大小 → `openpyxl(read_only=True)` 或 `csv` 解析 → 校验行数 ≤ 500 → 返回映射建议。
6) **EDGE** —— 超 5MB 返回 413 `FILE_TOO_LARGE`；超 500 行或空表返回 400 `VALIDATION_ERROR`。

#### `product_import.parse_and_stage_import(session, user_id, filename, content, mapping, *, ai_enrich=True) -> ImportStageResult`
1) **WHAT** —— 按确认列映射解析全表、标注重名冲突、可选调 `v1_product_enrich.md` 补全标签，并全部暂存为 `status='pending'`。
2) **WHO** —— `POST /api/products/import/parse`。
3) **INPUT** —— 文件、列映射、是否开启 AI 补全。
4) **OUTPUT** —— `{batch_id, ai_degraded, items[]}`（每条附 `conflict_product_id`）。
5) **HAPPY** —— 解析每行价格区间/状态 → 查库里已有非 pending 重名商品 → 开启 `ai_enrich` 时分批调模型补全 `scene_tags`/`target_audience`/`avoid_taboos` → 落 `products(status='pending', import_batch_id=batch_id)` → commit。
6) **EDGE** —— 模型超时/无 Key/返回异常时置 `ai_degraded=True`，保留 Excel 原始字段照常进入审核页，绝不阻断导入。

#### `product_import.confirm_import_batch(session, user_id, batch_id: str, decisions: list[dict]) -> ImportConfirmResult`
1) **WHAT** —— 人工审核确认导入批次：转正新商品、覆盖更新重名商品或跳过丢弃，并批量计算向量。
2) **WHO** —— `POST /api/products/import/{batch_id}/confirm`。
3) **INPUT** —— `batch_id` 与逐条决策（`confirm`/`overwrite`/`skip` 及编辑后字段）。
4) **OUTPUT** —— `{created, updated, skipped}`。
5) **HAPPY** —— 按 `import_batch_id` 查 `pending` 行 → 逐条应用微调字段 → `confirm` 转正为 `active`/`seasonal`、`overwrite` 覆盖原商品并删 pending 行、`skip` 删 pending 行 → 批量补齐向量 → commit。
6) **EDGE** —— 批次不存在或非当前用户 → 404；未列入 decisions 的同批次残余 pending 行一并清理，不留脏数据。

#### `product_import.get_staged_import_batch(session, batch_id: str) -> ImportStageResult`
1) **WHAT** —— 按 `batch_id` 查询当前用户仍处于 `status='pending'` 的暂存商品批次，并实时计算与在售/下架商品的重名冲突。
2) **WHO** —— `GET /api/products/import/{batch_id}`（供前端从对话待审核卡片一键跳转 `/products?review_batch=<batch_id>` 打开第 3 步审核抽屉）。
3) **INPUT** —— `session`（带 RLS）、`batch_id`（长度 1..64）。
4) **OUTPUT** —— `ImportStageResult(batch_id, ai_degraded=False, items[])`（每条含 `conflict_product_id` / `conflict_name`）。
5) **HAPPY** —— 按 `import_batch_id == batch_id AND status == 'pending'` 升序查行 → 查当前用户所有非 pending 商品名映射 → 组装 `StagedProductItem` 列表返回。
6) **EDGE** —— 批次不存在、已确认完毕或属于其他用户（RLS 隔离）一律返回 404 `NOT_FOUND`。

#### `product_import.stage_products_from_text(session, user_id: int, text: str, *, ai_enrich: bool = True) -> ImportStageResult`
1) **WHAT** —— 从用户在对话中发送的商品清单文本抽取商品条目（优先 `v1_product_text_parse.md`，无 Key/超时自动降级正则行解析），可选补全标签并统一暂存为 `products(status='pending')`。
2) **WHO** —— `services/conversation.py`、`services/assistant_stream.py`（当 `chat_intent` 判为 `ingest_product_text` 时调用）。
3) **INPUT** —— `session`、`user_id`、用户原始文本、`ai_enrich`。
4) **OUTPUT** —— `ImportStageResult(batch_id, ai_degraded, items[])`。
5) **HAPPY** —— 调 `v1_product_text_parse.md` 解析商品名称/分类/价格/状态/卖点/禁忌；失败时走正则行解析兜底 → 若需补全且缺失标签则复用 `_enrich_batch` → 查库重名冲突 → 全部落 `status='pending', import_batch_id=batch_id` → commit。
6) **EDGE** —— 无法解析出任何有效商品名称时抛 400 `VALIDATION_ERROR`（上层回退或温和提示用户检查格式）；绝不直接落 `active` 跳过人工禁忌核对。

#### `chat_intent.classify_chat_intent(text: str, *, filename: str | None = None, content_type: str | None = None) -> ChatIntentDecision`
1) **WHAT** —— 对对话入口的文本和可选附件执行确定性显式意图识别，稳定区分四类核心场景及纯应答词。
2) **WHO** —— `services/conversation.py`、`services/assistant_stream.py`。
3) **INPUT** —— `text`（用户话术）、可选 `filename` 与 `content_type`。
4) **OUTPUT** —— `ChatIntentDecision(intent, sub_intent, reason)`：`intent` 取值 `ingest_product_file` / `ingest_product_text` / `ingest_chat_material` / `recommend_product` / `query` / `write_action` / `ack`。
5) **HAPPY** ——
   - 附件为 `.xlsx`/`.csv` 或表格 MIME → `ingest_product_file`；
   - 附件为图片 → `ingest_chat_material`；
   - 纯应答词（`_ACK_WORDS`）→ `ack`；
   - 显式导入/上架新品指令或具备多行「品名+价格/卖点」清单结构且不含客户问询/记账词 → `ingest_product_text`；
   - 含明确聊天记录格式（多行「人名/时间戳：内容」或显式「归档/投喂这段聊天」）→ `ingest_chat_material`；
   - 含选礼/推品/送什么/推荐产品词 → `recommend_product`；
   - 含建待办/建事件/记事实/记往来动作词 → `write_action`；其余归 `query`。
6) **EDGE** —— 陈述客户偏好（如「王姐喜欢无糖核桃欧包」）或记一笔买单往来（如「王姐今天买欧包转了 38 元」）绝不误判为 `ingest_product_text`。
