"""本地极简 3 屏 Web 配置页（绑定 127.0.0.1，零外部 CDN 依赖）。

三屏收口（docs/67 §6.4）：
  ① 主面板：连接状态灯（绿/灰/黄/红）、当前模式、今日统计、立即同步、暂停开关
  ② 名单设置：同步范围只读展示、本地「永不同步黑名单」增删、默认禁群聊开关
  ③ 连接设置：服务器地址、设备配对令牌、开机自启开关、测试连接
"""

import json
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from keeper_sync.client import NetworkSyncError, TokenRevokedError
from keeper_sync.clipboard_catcher import ClipboardCatcher
from keeper_sync.engine import SyncEngine
from keeper_sync.models import SyncConfig

_HTML_PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Keeper 桌面只读同步助手</title>
<style>
  :root {
    --bg: #f6f3ec; --surface: #fcfaf5; --ink: #1e1c1a; --ink2: #5a554e;
    --line: #e2dcd0; --seal: #a83228; --moss: #3e6b48; --ochre: #9a6b1f;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font: 14px/1.6 -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif;
         background: var(--bg); color: var(--ink); }
  .wrap { max-width: 560px; margin: 24px auto; padding: 0 16px; }
  h1 { font-size: 18px; font-weight: 600; margin: 0 0 4px; }
  .sub { font-size: 12.5px; color: var(--ink2); margin: 0 0 16px; }
  .tabs { display: flex; gap: 6px; border-bottom: 1px solid var(--line); margin-bottom: 16px; }
  .tab { background: none; border: none; padding: 8px 12px; cursor: pointer;
         color: var(--ink2); border-bottom: 2px solid transparent; font-size: 13.5px; }
  .tab.active { color: var(--ink); font-weight: 600; border-bottom-color: var(--ink); }
  .panel { display: none; background: var(--surface); border: 1px solid var(--line); padding: 18px; }
  .panel.active { display: block; }
  .row { display: flex; align-items: center; justify-content: space-between; gap: 12px;
         padding: 10px 0; border-bottom: 1px solid var(--line); }
  .row:last-child { border-bottom: none; }
  .dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 6px; }
  .dot.green { background: var(--moss); } .dot.gray { background: #9c958a; }
  .dot.yellow { background: var(--ochre); } .dot.red { background: var(--seal); }
  .notice { margin: 10px 0; padding: 10px 12px; border-left: 3px solid var(--ochre);
            background: #f5ecd7; font-size: 13px; color: #5c4010; }
  .notice.red { border-left-color: var(--seal); background: #f8e5e3; color: var(--seal); }
  button.btn { height: 34px; padding: 0 14px; border: 1px solid var(--line); background: #fff;
               color: var(--ink); cursor: pointer; font-size: 13px; }
  button.btn.primary { background: var(--ink); color: #fff; border-color: var(--ink); }
  input[type=text], input[type=password] {
    width: 100%; height: 34px; padding: 0 10px; border: 1px solid var(--line);
    background: #fff; color: var(--ink); font-size: 13px;
  }
  .label { font-size: 12px; color: var(--ink2); margin: 10px 0 4px; }
  .tags { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
  .tag { display: inline-flex; align-items: center; gap: 6px; padding: 2px 8px;
         border: 1px solid var(--line); font-size: 12.5px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>Keeper 桌面只读同步助手</h1>
  <p class="sub">严格只读单聊纯文本并推送至云端降噪，绝不代发消息。</p>
  <div class="tabs">
    <button class="tab active" onclick="showTab('main', this)">主面板</button>
    <button class="tab" onclick="showTab('list', this)">名单设置</button>
    <button class="tab" onclick="showTab('conn', this)">连接设置</button>
  </div>

  <section id="tab-main" class="panel active">
    <div class="row">
      <div><span id="dot" class="dot gray"></span><strong id="status-text">未配对</strong></div>
      <div id="mode-text" style="font-size:12.5px;color:var(--ink2)">模式 A · 窗口只读</div>
    </div>
    <div id="notice-box" class="notice" style="display:none"></div>
    <div class="row">
      <span>今日统计</span>
      <span id="stats-text">已扫描 0 段 · 过滤水话 0 段 · 新增 0 条待确认</span>
    </div>
    <div class="row">
      <span>离线待续传队列</span>
      <span id="queue-text">0 批</span>
    </div>
    <div class="row">
      <button class="btn primary" onclick="syncNow()">立即捕获同步</button>
      <button class="btn" id="clip-btn" onclick="syncClipboard()">同步剪贴板</button>
      <button class="btn" id="pause-btn" onclick="togglePause()">暂停同步</button>
    </div>
  </section>

  <section id="tab-list" class="panel">
    <div class="row">
      <span>云端同步范围</span>
      <span id="scope-text">仅核心圈</span>
    </div>
    <div class="row">
      <label><input type="checkbox" id="block-groups" checked /> 默认禁止同步微信/企微群聊</label>
    </div>
    <div class="label">本地「永不同步黑名单」（命中绝不离机，支持备注名或 wxid）</div>
    <div style="display:flex;gap:6px">
      <input type="text" id="bl-input" placeholder="输入亲友或内部人备注名" />
      <button class="btn" onclick="addBlacklist()">添加</button>
    </div>
    <div id="bl-tags" class="tags"></div>
    <div style="margin-top:14px"><button class="btn primary" onclick="saveList()">保存名单设置</button></div>
  </section>

  <section id="tab-conn" class="panel">
    <div class="label">Keeper 服务器地址</div>
    <input type="text" id="server-url" placeholder="https://your-keeper.example.com" />
    <div class="label">设备配对令牌（X-Sync-Token，手机端「设置 → 集成与同步」生成）</div>
    <input type="password" id="device-token" placeholder="粘贴新令牌（留空则保留当前已配对令牌）" />
    <div id="token-hint" style="font-size:12px;color:var(--ink2);margin-top:4px"></div>
    <div class="label">我的微信昵称（多选复制聊天记录时识别本人发言，多个用逗号分隔）</div>
    <input type="text" id="self-names" placeholder="例如：小张, 张三" />
    <div class="label">剪贴板全局快捷键</div>
    <input type="text" id="hotkey-input" placeholder="Cmd+Shift+K 或 Ctrl+Shift+K" />
    <div class="row" style="margin-top:8px">
      <label><input type="checkbox" id="autostart" /> 开机自动启动</label>
    </div>
    <div style="margin-top:12px;display:flex;gap:8px">
      <button class="btn primary" onclick="saveConn()">保存并测试连接</button>
    </div>
    <div id="conn-msg" style="font-size:12.5px;margin-top:8px;color:var(--ink2)"></div>
  </section>
</div>
<script>
let state = null, blacklist = [];
function showTab(name, btn) {
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
  document.getElementById('tab-' + name).classList.add('active');
  btn.classList.add('active');
}
async function loadState() {
  const res = await fetch('/api/state'); state = await res.json();
  const dot = document.getElementById('dot');
  dot.className = 'dot ' + state.tray_status;
  const map = { green: '已连接', gray: state.config.paused ? '已暂停' : '未配对', yellow: '需关注', red: '令牌已失效' };
  document.getElementById('status-text').textContent = map[state.tray_status] || state.tray_status;
  document.getElementById('mode-text').textContent = state.config.mode === 'mode_b' ? '模式 B · 本地库只读增量' : '模式 A · 窗口只读';
  const nb = document.getElementById('notice-box');
  if (state.notice) {
    nb.style.display = 'block';
    nb.className = 'notice' + (state.tray_status === 'red' ? ' red' : '');
    nb.textContent = state.notice;
  } else { nb.style.display = 'none'; }
  const s = state.stats;
  document.getElementById('stats-text').textContent = `已扫描 ${s.scanned} 段 · 过滤水话 ${s.denoised} 段 · 新增 ${s.pending_created} 条待确认`;
  document.getElementById('queue-text').textContent = `${state.retry_queue_size} 批`;
  document.getElementById('pause-btn').textContent = state.config.paused ? '恢复同步' : '暂停同步';
  document.getElementById('clip-btn').textContent = `同步剪贴板 (${state.config.hotkey || 'Ctrl+Shift+K'})`;
  document.getElementById('scope-text').textContent = state.whitelist_scope === 'all' ? '全量联系人' : '仅核心圈';
  document.getElementById('block-groups').checked = !!state.config.block_group_chats;
  blacklist = [...(state.config.blacklist || [])]; renderBlacklist();
  document.getElementById('server-url').value = state.config.server_url || '';
  document.getElementById('self-names').value = (state.config.self_names || []).join(', ');
  document.getElementById('hotkey-input').value = state.config.hotkey || '';
  document.getElementById('autostart').checked = !!state.config.autostart;
  document.getElementById('token-hint').textContent = state.config.has_token ? `当前已配对：${state.config.device_token_prefix}…` : '尚未配对';
}
function renderBlacklist() {
  const box = document.getElementById('bl-tags'); box.innerHTML = '';
  blacklist.forEach((item, idx) => {
    const el = document.createElement('span'); el.className = 'tag';
    el.innerHTML = `<span>${item}</span><button style="border:none;background:none;cursor:pointer" onclick="removeBl(${idx})">×</button>`;
    box.appendChild(el);
  });
}
function addBlacklist() {
  const inp = document.getElementById('bl-input'); const v = inp.value.trim();
  if (v && !blacklist.includes(v)) { blacklist.push(v); renderBlacklist(); }
  inp.value = '';
}
function removeBl(idx) { blacklist.splice(idx, 1); renderBlacklist(); }
async function syncNow() { await fetch('/api/sync-now', { method: 'POST' }); await loadState(); }
async function syncClipboard() { await fetch('/api/sync-clipboard', { method: 'POST' }); await loadState(); }
async function togglePause() { await fetch('/api/toggle-pause', { method: 'POST' }); await loadState(); }
async function saveList() {
  await fetch('/api/config', { method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ block_group_chats: document.getElementById('block-groups').checked, blacklist }) });
  await loadState();
}
async function saveConn() {
  const selfNamesRaw = document.getElementById('self-names').value.trim();
  const selfNames = selfNamesRaw ? selfNamesRaw.replace(/，/g, ',').split(',').map(s => s.trim()).filter(Boolean) : [];
  const body = {
    server_url: document.getElementById('server-url').value.trim(),
    autostart: document.getElementById('autostart').checked,
    self_names: selfNames,
    hotkey: document.getElementById('hotkey-input').value.trim(),
  };
  const tok = document.getElementById('device-token').value.trim();
  if (tok) body.device_token = tok;
  const r = await fetch('/api/config', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body) });
  const data = await r.json();
  document.getElementById('device-token').value = '';
  document.getElementById('conn-msg').textContent = data.message || '已保存';
  await loadState();
}
loadState();
</script>
</body>
</html>
"""


_MAX_DEFAULT_BODY_BYTES = 65536
_MAX_CLIPBOARD_BODY_BYTES = 512 * 1024


def start_ui_server(
    engine: SyncEngine,
    *,
    host: str = "127.0.0.1",
    port: int = 18432,
    catcher: ClipboardCatcher | None = None,
) -> tuple[ThreadingHTTPServer, threading.Thread]:
    """在本地环回地址启动极简 3 屏配置服务，仅允许本机访问。"""
    active_catcher = catcher or ClipboardCatcher(engine)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # 静默标准日志，防止污染终端

        def _send_json(self, payload: dict[str, Any], code: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/" or self.path.startswith("/?"):
                raw = _HTML_PAGE.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if self.path == "/api/state":
                self._send_json(engine.snapshot_state())
                return
            self._send_json({"error": "not_found"}, code=404)

        def do_POST(self) -> None:
            raw_len = self.headers.get("Content-Length", "0") or "0"
            try:
                length = int(raw_len)
            except ValueError:
                self._send_json({"error": "invalid_content_length"}, code=400)
                return
            if length < 0:
                self._send_json({"error": "invalid_content_length"}, code=400)
                return

            max_body = (
                _MAX_CLIPBOARD_BODY_BYTES
                if self.path == "/api/sync-clipboard"
                else _MAX_DEFAULT_BODY_BYTES
            )
            if length > max_body:
                self._send_json({"error": "payload_too_large"}, code=413)
                return

            body_raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(body_raw.decode("utf-8")) if body_raw else {}
            except (UnicodeDecodeError, ValueError):
                self._send_json({"error": "invalid_json"}, code=400)
                return
            if not isinstance(body, dict):
                self._send_json({"error": "invalid_json"}, code=400)
                return

            if self.path == "/api/toggle-pause":
                paused = engine.toggle_pause()
                self._send_json({"paused": paused})
                return
            if self.path == "/api/sync-now":
                if engine.config.mode == "mode_b":
                    outs = engine.run_mode_b_scan_once()
                    first = outs[0] if outs else None
                    self._send_json(
                        {
                            "status": first.status if first else "idle",
                            "reason": first.reason if first else "",
                            "count": len(outs),
                        }
                    )
                else:
                    out = engine.capture_and_sync_once()
                    self._send_json({"status": out.status, "reason": out.reason})
                return
            if self.path == "/api/sync-clipboard":
                override_text = body.get("text")
                person_id = body.get("person_id")
                parsed_person_id: int | None = None
                if person_id is not None and person_id != "":
                    if isinstance(person_id, bool):
                        self._send_json({"error": "invalid_person_id"}, code=400)
                        return
                    try:
                        parsed_person_id = int(person_id)
                    except (TypeError, ValueError):
                        self._send_json({"error": "invalid_person_id"}, code=400)
                        return
                    if parsed_person_id <= 0:
                        self._send_json({"error": "invalid_person_id"}, code=400)
                        return
                res = active_catcher.capture_and_push(
                    text=str(override_text) if override_text is not None else None,
                    person_id=parsed_person_id,
                )
                self._send_json(res.to_dict())
                return
            if self.path == "/api/config":
                prev_hotkey = engine.config.hotkey
                prev_hk_enabled = engine.config.clipboard_hotkey_enabled
                merged = engine.config.to_dict()
                for key in (
                    "server_url",
                    "device_token",
                    "mode",
                    "block_group_chats",
                    "blacklist",
                    "autostart",
                    "hotkey",
                    "clipboard_hotkey_enabled",
                    "self_names",
                    "mode_b_db_path",
                ):
                    if key in body:
                        merged[key] = body[key]
                engine.update_config(SyncConfig.from_dict(merged))
                if (
                    active_catcher.hotkey_active
                    or prev_hotkey != engine.config.hotkey
                    or prev_hk_enabled != engine.config.clipboard_hotkey_enabled
                ) and catcher is not None:
                    active_catcher.start_hotkey()
                msg = "配置已保存"
                if "server_url" in body or "device_token" in body:
                    try:
                        wl = engine.refresh_whitelist()
                        msg = f"连接成功，已拉取白名单 {len(wl.items)} 人"
                    except (TokenRevokedError, NetworkSyncError) as exc:
                        msg = str(exc)
                self._send_json({"ok": True, "message": msg})
                return
            self._send_json({"error": "not_found"}, code=404)

    server = ThreadingHTTPServer((host, port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread
