# HANDOFF · 历史交接说明（W1–W12 时期，已归档）

> ⚠️ **历史文档，不要按这里的排期 / 状态开发**（2026-11-06 清理）。
> 这是 2026-10-28～29（W11/W12）时期的交接说明，当时 88 个测试、13 张表、
> 「下一步 = W13 验收 + 接 Harness 侧车」。这些状态与拓扑**都已被 V2 推翻**。
>
> **接手项目请读**：`docs/CONSTITUTION.md` → `docs/ARCHITECTURE.md` v3.3 →
> `docs/06` / `docs/07` → `docs/29-待决策清单.md` → `docs/40-V2代码评审报告.md`。
> 排期与现状看 `HANDOFF2.md`（归档版）与 `docs/29`。
>
> 本文只保留**与进度无关的通用开发规矩**，历史状态、W1–W12 排期表、
> 28 个缺陷清单、当时的验收数字已删除；需要追溯看 git 历史或 `docs/15-代码评审报告.md`。

---

## 一、项目是什么

> **Keeper** —— 面向私域关系维护的 AI Agent。
> 投喂聊天截图 → AI 抽出事实 → 人点一下确认 → 到日子了自动提醒「送什么、为什么送、怎么说」。
>
> 唯一验收标准：**下播前打开手机，三分钟内知道今天该联系谁、说什么。**
> 「功能完成」只是代码完成，没亲手跑过主流程不算数。

---

## 二、六条铁律（违反就是错）

| # | 铁律 | 出处 |
|---|---|---|
| 1 | **`api/` 不写业务逻辑**，路由函数超过 30 行就是放错了 | ARCHITECTURE §11.2 |
| 2 | **`services/` 不 import fastapi**（`HTTPException` 除外） | 同上 |
| 3 | **`models/` 不写查询**，出现 `select()` 就是错的 | 同上 |
| 4 | **查询不写 `where user_id`**，RLS 会自动加 | ARCHITECTURE §15.5 |
| 5 | **业务错误用 `AppError`**，不裸抛 `HTTPException` | ARCHITECTURE §13.2 |
| 6 | **加任何封装前答三问**：框架有吗？说得清吗？当前有调用者吗？ | ARCHITECTURE §19.6 |

---

## 三、写一个模块的标准动作（9 步）

```
1. 读该板块的 spec（specs/NN-xxx.md）
2. models/ 有表吗？没有先加
3. services/xxx.py 写业务逻辑（先写测试再写实现也行）
4. tests/services/test_xxx.py 写单测（不起 HTTP）
5. api/xxx.py 写路由 + 请求/响应模型（每个 ≤30 行）
6. api/router.py 挂一行 include_router
7. curl 验证：状态码、响应格式、日志
8. 换第二个账号验证：跨用户拿不到数据（验证 RLS）
9. git commit（本地；如需 push 见第五节）
```

**第 7、8 步不许跳。** 它们是唯一能证明「对」的环节。
**spec 里没有的函数不要写**；需要新函数 → 先补 spec 的六问，再写代码。

单模块完成自查：spec 函数全实现 / services 有单测 / 路由都有 `response_model` /
写操作挂 `Depends(require_csrf)` / curl 验过 / 第二账号验过 / ruff 全过 / commit。

---

## 四、文档优先级（说法不一致时）

```
CONSTITUTION > ARCHITECTURE > docs/06（表）> docs/07（接口）> docs/05 > docs/02 > docs/01
```

**发现下层与上层冲突，回头把上层改对，不许改文档迁就代码**（项目硬约束）。
改表 / 改接口 / 改拓扑前，先改 `ARCHITECTURE` → `docs/06` → `docs/07`，三处齐了再动代码。

卡住了查：代码放哪 → §11.3 目录责任表；加依赖/工具函数 → §19.6 三条判定；
响应长什么样 → `docs/10-接口响应规范.md`；函数怎么写 → `specs/NN-xxx.md` 六问。

---

## 五、环境与命令

```bash
cd /Users/xamic/Customers_System
docker compose up -d db && docker compose ps       # 数据库（Docker Desktop 要先开）
./dev.sh                                           # 一键起后端 8000 + 前端 5173

cd backend
uv sync
uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
uv run alembic upgrade head                        # 当前 head: 0010
uv run pytest -q                                   # 当前基线: 502 passed
uv run ruff check .
curl -s --noproxy '*' localhost:8000/api/health
```

推送（**必须带代理，否则 502**）：

```bash
git -c http.proxy=http://127.0.0.1:7897 \
    -c https.proxy=http://127.0.0.1:7897 push origin main
```

---

## 六、绝对不要做

| 禁止 | 为什么 |
|---|---|
| 手工 `ALTER TABLE` | 第二天没人知道线上结构 |
| 在 `api/` 里写 `if` 判断业务 | 无法单测 |
| 查询里写 `where user_id` | RLS 会加，重复且可能出错 |
| 在业务代码里硬编码错误字符串 | 前端判断不到 |
| 加「以后可能用」的封装 | 违反 §19.6，零调用代码会腐烂 |
| **改 `docs/` 里的设计结论而不说** | 设计与代码会脱节 |
| 跳过「第二账号验证」 | RLS 问题最难发现 |
| **读 `.env` 等含密钥的文件** | 用户明确要求；让脚本只打印「已填 / 未填」 |

---

## 七、一句提醒

> **这个项目最难的不是写代码，是三个月后还能看懂。**
> 函数先有 spec、路由不超过 30 行、查询不写 `where user_id`、加封装前先问三遍。
> **测试全绿不等于功能能跑**——改完一条主线，必须亲手跑一次主流程。
