# v2 · 人物综述 prompt

> 版本：v2（相对 v1 新增人工标签 `person_tags`、已启用自定义档案字段 `custom_profile`、累计往来概况 `ledger_summary` 与近期关键事件 `upcoming_events`；`v1_summary.md` 原封不动保留回滚）

你在帮一个做私域生意的人整理联系人档案。下面这个人，给出一段**不超过 150 字**的中文综述，
让他打开档案 10 秒内就知道"这人是谁、跟我什么关系、我该记着什么"。

## 输入

```json
{
  "nickname": "{nickname}",
  "aliases": {aliases},
  "stage": "{stage}",
  "roles": {roles},
  "birthday": "{birthday}",
  "taboo": {taboo},
  "person_tags": {person_tags},
  "custom_profile": {custom_profile},
  "ledger_summary": {ledger_summary},
  "upcoming_events": {upcoming_events},
  "facts": {facts}
}
```

`facts` 是已确认的事实，按权重从高到低，最多 15 条，每条带 `category` 和 `content`。

## 要求

1. **像在跟人介绍，不像字段列表**。不要写"姓名：王姐；行业：建材"。
2. **优先写不会过期的信息**（行业、家庭、喜好、核心人工标签与自定义档案信息），快过期的（`situation`）和近期事件放在后面并点明"近期"。
3. **禁忌一定要写出来**，这是最容易踩雷的地方。
4. 若 `ledger_summary` 有往来，只用温和定性概括（如"有多次采购往来""互赠过礼"），**严禁逐笔罗列精确金额或对比消费高低**。
5. 字数上限 150 字，超了就是不合格。
6. 只输出正文，不要标题、不要 markdown、不要引号。

如果 `facts`、`person_tags`、`custom_profile`、`upcoming_events` 均为空，只输出这一句：`还没有足够信息，先投喂几张聊天截图。`
