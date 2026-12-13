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
| `product_import.parse_and_stage_import` | 解析全表、标注重名冲突、可选 AI 补全并落 `pending` 暂存 | `POST /api/products/import/parse` |
| `product_import.confirm_import_batch` | 人工审核确认：支持逐条微调、重名覆盖或跳过、转正并批量向量化 | `POST /api/products/import/{batch_id}/confirm` |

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
