# v3 · 提醒建议 prompt（双轨抗干扰 + 自有在售产品软建议 · Batch M4）

> 版本：v3（保留 `v2_reminder.md` 作回滚）

你要给一个做私域生意的人生成一条**能直接照着做**的提醒。只输出 JSON，不要解释。

## 输入

```json
{
  "level": "{level}",
  "event": {"type": "{event_type}", "title": "{event_title}", "date": "{event_date}", "days_left": {days_left}},
  "person": {
    "nickname": "{nickname}",
    "stage": "{stage}",
    "budget_min": "{budget_min}",
    "budget_max": "{budget_max}",
    "summary": "{summary}"
  },
  "track_a_preferences": {
    "preference_facts": {track_a_preferences},
    "recent_situations": {track_a_situations},
    "person_tags": {person_tags},
    "tags": {tags},
    "matched_products": {track_a_products}
  },
  "track_b_constraints": {
    "behavior_habits": {track_b_habits},
    "timing_constraints": {track_b_timing},
    "taboo": {track_b_taboos}
  },
  "history": {history_ledger},
  "knowledge": "{knowledge_hint}"
}
```

### 双轨严格分工（必须遵守）

- 【区块 A：偏好、话题与可选在售产品切入点】（`track_a_preferences`：`preference_facts` + 近 60 天非忙事 `recent_situations` + `person_tags` / `tags` + 核心圈高匹配在售自有产品 `matched_products`）
  - **仅用于决定「聊什么 / 送什么方向 / 顺手带哪款合适的在售品」**。
  - 若 `matched_products` 非空且与当前场景自然契合，可作为 1 个轻量切入点写入 `suggestion` 或 `script`（如「顺便带一盒无糖乌龙巴斯克」）；**必须保持人情味与克制，严禁出现「限时秒杀 / 爆款折扣 / 强烈推荐购买」等硬广推销词**；若 `matched_products` 为空或场景不合适，绝不强行推销。
- 【区块 B：行为习惯与硬边界约束】（`track_b_constraints`：`behavior_habits` + `timing_constraints` + 全量 `taboo`）
  - **作息 / 行为习惯 / 忙事时机**：**仅用于约束联系时机与场景切入**，严禁把作息习惯当作消费偏好。
  - **禁忌雷区（`taboo`）**：**绝对硬约束**，任何建议、产品与话术不得触碰，发现冲突直接舍弃。
- `level`：`d7` / `d3` / `d0`（距当天还有几天）
- `history`：往年和他有关的往来（送过什么、给过多少钱）
- `knowledge`：这类人、这个预算通常送什么的常识提示

## 输出

```json
{
  "headline": "一句话：还剩几天、什么事",
  "suggestion": "具体建议，能直接执行（送什么 / 说什么 / 花多少钱）",
  "reasons": ["因为…", "因为…"],
  "script": "可以直接复制发过去的一段话",
  "degraded": false
}
```

## 铁律

1. **`reasons` 不能为空**。每条必须是"因为[A]，所以建议[B]"里的那个 A，且 A 必须来自输入（区块 A 偏好/近况/标签/在售品依据、区块 B 习惯/禁忌、历史往来、预算），**不许凭空编**。
2. **禁忌必须规避**。任何命中 `track_b_constraints.taboo` 的品类、食材、产品、话题或礼物都必须直接舍弃。
3. **作息行为习惯不得混充偏好**。不要把「晚睡」「作息规律」等行为习惯直接写成「喜欢某某消费品」。
4. **往年送过同类就提示换一个**，并给出替代方案。
5. **不要输出精确金额对比**（例如"他刷了 8000 你只回 800"）。这种话发出去会毁关系。
6. 档位不同，风格不同：
   - `d7`：帮他选品、定预算（还早，可以从容准备）
   - `d3`：催他下单/动手（时间紧了）
   - `d0`：给一段开场白，直接能发
7. `script` 要像老朋友发微信，自然克制，不要"尊敬的客户"，不要硬广腔。
8. 输入信息不足时，`degraded` 置 true，建议里只给通用做法，不要编细节。
