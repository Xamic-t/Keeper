# Keeper Desktop Sync · 独立桌面只读同步小助手

> 对应设计：`docs/67-通用私域扩展与产品推荐PRD.md` §6、`docs/68-通用私域扩展开发排期与施工蓝图.md` Batch M6a & M6b

## 技术栈选型说明（`S-3`）

本宿主机未安装 Rust/Cargo 工具链，按既定预案 **`S-3`** 采用 **Python 系统托盘应用（`pystray` + 本地极简 3 屏 Web 配置页）** 实现：
- 与主仓库 `backend/`、`frontend/` **物理与代码彻底解耦**，仅通过 HTTPS 调用主服务最小权限网关的三个接口：
  - `GET /api/sync/whitelist`
  - `POST /api/sync/messages`
  - `POST /api/sync/ingest-quick`（剪贴板全局快捷键 `Cmd+Shift+K` / `Ctrl+Shift+K` 快速投喂微信多选复制文本）
- **绝对只读底线**：绝不模拟发消息、绝不向微信/企微窗口注入输入、绝不读取 SQLCipher 密钥或 Hook 微信内存、绝不写入任何客户端本地文件。

## 双采集模式

1. **模式 A（Win + Mac 双端通用基线）**：窗口只读 / 快捷键捕获。
   - macOS：通过只读辅助功能（Accessibility）读取当前前台微信/企微单聊窗口新增纯文本；无权限时托盘标黄并展示中文引导。
   - Windows：通过只读 UI Automation 接口读取前台单聊窗口文本。
2. **模式 B（Windows 增强，Batch M6b）**：明确授权后，以严格只读（SQLite `mode=ro` + 副本读取）按周期增量扫描单聊纯文本；内建**微信版本变化熔断器**，结构校验失败立即停止重试、托盘标黄提示切回模式 A 或改用手机投喂，绝不弹窗轰炸。

## 本地隐私与防重机制

- **本地黑名单**：命中「永不同步黑名单」的联系人直接在本地拦截，绝不离机。
- **默认禁群聊**：自动识别群聊会话（含 `@chatroom`、人数后缀等），默认拦截绝不上传。
- **确定性指纹防重 + 断网续传**：本地 SQLite 持久化每个会话的水位游标、已推送指纹和断网重试队列。

## 运行与测试

```bash
cd desktop-sync
uv sync --extra dev
uv run pytest -q
uv run ruff check .
uv run keeper-sync            # 启动托盘 + 本地 3 屏配置页 (http://127.0.0.1:18432)
uv run keeper-sync --headless # 无托盘纯配置页模式
```

## 桌面打包（macOS / Windows）

```bash
cd desktop-sync
uv run python build_package.py --dry-run                 # 预览当前平台打包命令
uv run --with pyinstaller python build_package.py        # 构建 dist/KeeperSync(.app / .exe)
```
