# HANDOFF2 · 历史交接与排期（2026-11-01～03，已归档）

> ⚠️ **这是历史快照，不要按它开发**（2026-11-06 清理）。
> 它记录 W13–W16 时期的排期，当时助理形态是「dsh Web UI 侧车 + 3080 + 静态 service token」，
> 后被 V2 决策整体推翻；文中「助理已改为主服务原生对话」也被你明确否决。
>
> **现行事实来源（唯一）**：
> - 总纲与助理现状：`docs/ARCHITECTURE.md` **v3.3**（§6 拓扑 / §16.2 豁免 / §19.7.12）
> - 表与接口：`docs/06-数据库设计.md`、`docs/07-后端设计.md`
> - 待拍板 / 待操作：**`docs/29-待决策清单.md`**
> - 助理 V2 现状：`docs/38-V2功能清单.md`、`docs/40-V2代码评审报告.md`
> - 启动 / 信息架构：`docs/31-本地启动与使用.md`、`docs/36-信息架构.md`
>
> 本文只保留三类仍有价值的内容：**仍有效的待办、环境与代码约定、验收命令速查**。
> 历史排期细节、W16 接入步骤、当时的基线数字与「怎么起 3080 Web UI」已删除。

---

## 一、仍然有效的待办（与 `docs/29` 对齐）

| 项 | 状态 | 你要做什么 |
|---|---|---|
| W13-A · 30 张截图全量验收 | ⬜ | 补 30 张真实截图 → `scripts/test_extraction.py` → 事实准确率 ≥75%、金额/日期 ≥95% |
| W14-A · 提醒真机推送 | ⬜ | 设置页配企微 webhook / PushPlus token → 手机确认收到（见 `docs/29` A-2、A-7） |
| W14-B · 上线部署 | ⬜ | 域名 / 备案（**20 天，最长等待，越早启动越好**）/ 服务器（见 `docs/29` A-3、A-6） |
| W15 · 清债（可选） | 可选 | P3-2 `limit` 无上限 / P3-5 `ratelimit._hits` 只增不减 / P3-7 `avatar_path` 只出不进 |
| W17 · 论文对比实验 | 依赖 W13-A | 依赖真实准确率，且要先定 `docs/29` D-4 的分母口径 |

> 「没有被验证过的东西，等于不存在」——这句仍然成立。

---

## 二、决策轨迹（保留供追溯，**不是现状**）

| 时间 | 决策 | 现状 |
|---|---|---|
| 2026-11-02 | 「不等 W13-A 验收，先接 Harness，接了再测」 | 落地记录 `docs/22`（初版形态，已过时） |
| 2026-11-02 | 架构审计 D1–D5 全选 A | 落地 `docs/27-决策落地记录.md` |
| 2026-11-03 凌晨 | 助理整合成一级菜单、主服务原生对话 | **被你推翻** |
| 2026-11-03 晚 | 「我就要 Deepseek Harness，我不要主服务原生对话」 | V2 回归：`dsh --profile sdk` 常驻 stdio 子进程（ARCHITECTURE 19.7.11 / 19.7.12） |
| 2026-11-06 | V2 评审 H1：删静态 token / 3080 Web UI 越权路径 | `docs/40`，已执行；D-7 关闭 |

---

## 三、已知的坑（仍然有效）

### 环境

- **装了新前端依赖后必须重启 vite**：dev server 会对新包返回 `504 (Outdated Optimize Dep)`、白屏，
  刷新没用，要 `Ctrl+C` 重开或 `npx vite --force`
- **pytest 的 `tmp_path` 在这台机器会撞 `FileExistsError`**（沙箱 shim）→ 用 `tempfile.mkdtemp()`
- **沙箱读不了 `~/Downloads`**（macOS 保护）→ 拖进聊天让 WorkBuddy 落到 `~/.workbuddy/blobs/`，
  或拖进 `~/testdata/screenshots/`
- **用户明确要求：不要读 `.env`**。要看配置状态，让脚本自己读并只打印「已填 / 未填」
- 本地启动：`./dev.sh`（后端 8000 / 前端 5173 / 数据库 5432）
- 推送要带代理：`git -c http.proxy=http://127.0.0.1:7897 -c https.proxy=http://127.0.0.1:7897 push`
- ~~`dsh web` 401 / 粘 `?token=` 地址~~ → **已废弃**：V2 没有 3080 Web UI、不需要粘 token

### 代码约定（违反会立刻出问题）

- 列表页操作后不要 `await load()`（本地更新视图，否则排序一抖屏幕就跳）
- **查询不许写 `where user_id`**（RLS 自动加）
- **services 层不许 import fastapi**
- **改 prompt 必须新建 `vN` 文件 + 升 `PROMPT_VERSION`**，不原地改
- **prompt 里的字段必须写清取值规则**，否则模型一律给 null 且不报错（v1 的 `said_at` 就是这么废的）
- `roles` 只有 `ge_jie` / `customer` 两个合法值（库里没 CHECK，写错不报错）
- 六条铁律（`api/` 不写业务逻辑 / ≤30 行 / `models/` 不写查询 / 业务错误用 `AppError` /
  加封装前答三问）见 `docs/ARCHITECTURE.md` §11.2、§15、§19.6

### 设计上的硬规则

- **AI 判不出归属就丢，不许猜**（要让它判对，得先有人 → 见 `docs/29` D-11）
- **抽错比不抽更糟**：没 evidence 就丢，没 reasons 就降级，Key 没配宁可 failed 也不编
- 提醒幂等靠唯一约束，不靠应用层判断

---

## 四、验收命令速查（现行）

```bash
cd backend && uv run pytest -q                      # 502 passed
cd backend && uv run ruff check .                   # All checks passed
cd backend && uv run alembic current                # 0010 (head)
cd backend && uv run python scripts/check_api_docs.py   # 70/70 无漂移
cd frontend && npm run test && npm run build       # 46 passed / build 成功
cd e2e && E2E_BASE_URL=http://127.0.0.1:5173 node run.mjs   # 10/10
# ⚠️ e2e 跑完必须清场，否则 pytest 的 daily 幂等会红 2 条（docs/29 D-9 共库串扰）
cd backend && uv run python scripts/seed_e2e.py --purge
```

> 历史基线（88 → 105 → 131 → 267 → 480 → 502）只作追溯，**以当前实跑为准**。

---

## 五、待拍板 / 待操作

全部集中在 **`docs/29-待决策清单.md`**：D-1～D-12（决策）、A-1～A-8（需要你动手）。
本文不再留副本，避免两处口径打架。
