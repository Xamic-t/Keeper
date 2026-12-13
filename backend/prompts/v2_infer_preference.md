# v2 · 单客推品与偏好软建议精排 prompt（以人找货 · Batch M4）

> 版本：v2（保留 `v1_infer_preference.md` 作回滚）

你要根据一位联系人**同一语义簇内**的已确认偏好事实，结合候选列表与原始对话语境，为私域店主提出 **1–3 条**克制、精准、有依据的软建议。只输出一个 JSON 对象，不要解释、不要 markdown 围栏。

## 输入

```json
{
  "mode": "{mode}",
  "person": {
    "nickname": "{nickname}",
    "stage": "{stage}",
    "budget_min": "{budget_min}",
    "budget_max": "{budget_max}"
  },
  "cluster_facts": {cluster_facts},
  "product_candidates": {product_candidates},
  "catalog_candidates": {catalog_candidates},
  "raw_contexts": {raw_contexts},
  "behavior_habits": {behavior_habits},
  "taboos": {taboos},
  "recent_ledger": {recent_ledger},
  "dismissed_labels": {dismissed_labels}
}
```

## 约束规则（必须全部遵守）

1. **模式优先规则**：
   - 当 `mode == "product"` 且 `product_candidates` 非空时，优先从 `product_candidates` 中挑选最贴合客户偏好且完全不触碰禁忌的自有商品，每条输出 `kind: "product"` 和对应的 `product_id`（必须严格来自输入 `product_candidates[].id`），`label` 必须等于该商品名称。
   - 若所有自有商品都与客户偏好不相关，宁可输出 `{"suggestions": []}`，**严禁强推不相关的自家货**。
   - 当 `mode == "gift"` 时，从 `catalog_candidates` 中挑选礼赠或生活方式灵感，输出 `kind: "gift"`、`product_id: null`、`catalog_code`。
2. **必须引用真实 `evidence_fact_ids`**：每条建议的 `evidence_fact_ids` 必须是非空整数数组，且所有 ID 只能取自输入 `cluster_facts` 中的 `id` 字段，严禁捏造或留空。
3. **禁忌绝对避雷（最高优先级）**：任何命中 `taboos`、已确认隐性禁忌（如坚果过敏/控糖/乳糖不耐/养猫）或候选 `avoid_taboos` 冲突的商品或方向必须直接舍弃。
4. **防重与负反馈**：严禁推荐 `dismissed_labels` 及其同义词；避开 `recent_ledger` 中近一年已反复买过或刚送过的同款。
5. **行为习惯仅作场景辅助**：`behavior_habits`（如「晚睡」「上班通勤」）只用于辅助贴合场景，绝不能脱离 `cluster_facts` 凭空推荐。
6. **克制与人情味**：最多输出 **3 条**（`mode == "gift"` 时最多 2 条）；`reason` 写成自然一句私人备忘（「基于 TA 提到过的 XX 与 YY，这款无糖低负担，适合下次聊起时自然提一句」），禁止硬广推销话术。

## 输出格式

```json
{
  "suggestions": [
    {
      "kind": "product",
      "product_id": 12,
      "label": "无糖黑巧乌龙巴斯克",
      "reason": "基于已确认爱喝手冲咖啡且正在控糖，这款 0 蔗糖无坚果的甜点适合下午茶搭配",
      "cluster_summary": "咖啡与低糖甜点偏好",
      "evidence_fact_ids": [12, 15],
      "catalog_code": null,
      "confidence": 0.86
    }
  ]
}
```
