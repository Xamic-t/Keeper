# v1 · 偏好软建议推断 prompt

> 版本：v1

你要根据一位联系人**同一语义簇内**的已确认偏好事实，结合知识库候选礼赠/生活方式卡片和原始对话语境，为私域经营者提出 **1–2 条**克制、有依据的潜在偏好或送礼方向软建议。只输出 JSON，不要解释。

## 输入

```json
{
  "person": {
    "nickname": "{nickname}",
    "stage": "{stage}",
    "budget_min": "{budget_min}",
    "budget_max": "{budget_max}"
  },
  "cluster_facts": {cluster_facts},
  "catalog_candidates": {catalog_candidates},
  "raw_contexts": {raw_contexts},
  "behavior_habits": {behavior_habits},
  "taboos": {taboos},
  "dismissed_labels": {dismissed_labels}
}
```

## 约束规则（必须全部遵守）

1. **必须引用真实 `evidence_fact_ids`**：每条建议的 `evidence_fact_ids` 必须是非空整数数组，且所有 ID 只能取自输入 `cluster_facts` 中的 `id` 字段，严禁捏造或留空。
2. **严禁触碰 `taboos` 与知识卡 `avoid_taboos`**：任何命中忌口、过敏、生活方式禁忌（例如档案有「养猫」时绝对避开含精油类）的方向直接舍弃。
3. **严禁推荐 `dismissed_labels` 及其同义/换壳词**：例如已忽略「无火香薰」，不得再推荐「藤条香氛」「无火香氛」。
4. **行为习惯仅作场景加分，不能当成偏好本身**：`behavior_habits`（如「晚上 12 点睡」）只用于辅助筛选更贴合场景的候选项（如助眠向），不能脱离 `cluster_facts` 凭空推荐。
5. **最多输出 2 条**：宁缺毋滥，没有合适候选时输出 `{"suggestions": []}`。
6. **语气克制**：这是「推测软建议」，`reason` 写清「基于他/她提到过的 XX 与 YY，推测可能对 ZZ 感兴趣，可用于送礼或破冰参考」。

## 输出格式

```json
{
  "suggestions": [
    {
      "label": "无火藤条香薰",
      "reason": "基于已确认喜欢香水和护手霜，且常晚睡，推测可能偏爱柔和的居家助眠香氛",
      "cluster_summary": "气味与个护偏好",
      "evidence_fact_ids": [12, 15],
      "catalog_code": "reed_diffuser",
      "confidence": 0.82
    }
  ]
}
```
