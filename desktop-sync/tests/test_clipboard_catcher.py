"""剪贴板捕手与全局快捷键单测：OS 原生剪贴板读取、降级兜底、POST /api/sync/ingest-quick 推送与热键回调。"""

import builtins
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path
from typing import Any

import httpx
import pytest

from keeper_sync.client import SyncApiClient
from keeper_sync.clipboard_catcher import (
    ClipboardCaptureResult,
    ClipboardCatcher,
    ClipboardReadError,
    GlobalHotkeyListener,
    read_clipboard_text,
    to_pynput_hotkey,
)
from keeper_sync.engine import SyncEngine
from keeper_sync.models import SyncConfig, TrayStatus, default_hotkey
from keeper_sync.store import LocalStore
from keeper_sync.ui_server import start_ui_server


def _make_engine(
    handler: Any,
    *,
    device_token: str = "ks_1_" + "f" * 48,
    paused: bool = False,
    self_names: list[str] | None = None,
    hotkey: str = "Cmd+Shift+K",
) -> tuple[SyncEngine, LocalStore, Path]:
    tmp = Path(tempfile.mkdtemp(prefix="keeper_sync_clip_"))
    store = LocalStore(tmp / "state.db")
    store.save_config(
        SyncConfig(
            server_url="http://mock.keeper",
            device_token=device_token,
            paused=paused,
            self_names=self_names or [],
            hotkey=hotkey,
        )
    )
    transport = httpx.MockTransport(handler)
    engine = SyncEngine(
        store,
        client_factory=lambda u, t: SyncApiClient(u, t, transport=transport),
    )
    return engine, store, tmp


def test_default_hotkey_and_pynput_normalization() -> None:
    assert default_hotkey("darwin") == "Cmd+Shift+K"
    assert default_hotkey("win32") == "Ctrl+Shift+K"
    assert default_hotkey("linux") == "Ctrl+Shift+K"

    assert to_pynput_hotkey("Cmd+Shift+K") == "<cmd>+<shift>+k"
    assert to_pynput_hotkey("Ctrl+Shift+K") == "<ctrl>+<shift>+k"
    assert to_pynput_hotkey("Control+Option+K") == "<ctrl>+<alt>+k"
    assert to_pynput_hotkey("<cmd>+<shift>+k") == "<cmd>+<shift>+k"
    assert to_pynput_hotkey("", platform="darwin") == "<cmd>+<shift>+k"


def test_read_clipboard_macos_pbpaste_and_appkit_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    sample = "王姐 2026-12-25 14:20:00\n下周团建要30份低糖巴斯克"

    def fake_run_ok(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert cmd == ["pbpaste"]
        return subprocess.CompletedProcess(cmd, 0, stdout=sample, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run_ok)
    assert read_clipboard_text(platform="darwin") == sample

    # pbpaste 缺失时自动回退至 AppKit.NSPasteboard
    def fake_run_missing(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(subprocess, "run", fake_run_missing)

    fake_appkit = types.SimpleNamespace(
        NSPasteboardTypeString="public.utf8-plain-text",
        NSPasteboard=types.SimpleNamespace(
            generalPasteboard=lambda: types.SimpleNamespace(
                stringForType_=lambda _t: "AppKit 剪贴板内容"
            )
        ),
    )
    monkeypatch.setitem(sys.modules, "AppKit", fake_appkit)
    assert read_clipboard_text(platform="darwin") == "AppKit 剪贴板内容"


def test_read_clipboard_windows_win32_and_powershell_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = {"flag": False}

    fake_win32 = types.SimpleNamespace(
        CF_UNICODETEXT=13,
        OpenClipboard=lambda: None,
        IsClipboardFormatAvailable=lambda fmt: fmt == 13,
        GetClipboardData=lambda _fmt: "Windows 微信多选文本",
        CloseClipboard=lambda: closed.__setitem__("flag", True),
    )
    monkeypatch.setitem(sys.modules, "win32clipboard", fake_win32)
    assert read_clipboard_text(platform="win32") == "Windows 微信多选文本"
    assert closed["flag"] is True

    # 无文本格式时安全返回空串且仍释放剪贴板句柄
    closed["flag"] = False
    fake_win32_empty = types.SimpleNamespace(
        CF_UNICODETEXT=13,
        OpenClipboard=lambda: None,
        IsClipboardFormatAvailable=lambda _fmt: False,
        GetClipboardData=lambda _fmt: "",
        CloseClipboard=lambda: closed.__setitem__("flag", True),
    )
    monkeypatch.setitem(sys.modules, "win32clipboard", fake_win32_empty)
    assert read_clipboard_text(platform="win32") == ""
    assert closed["flag"] is True

    # win32clipboard 与 tkinter 均不可用时回退至 PowerShell Get-Clipboard
    monkeypatch.setitem(sys.modules, "win32clipboard", None)
    monkeypatch.setitem(sys.modules, "tkinter", None)

    def fake_ps(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert cmd[0] == "powershell"
        return subprocess.CompletedProcess(cmd, 0, stdout="PS clipboard text\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_ps)
    assert read_clipboard_text(platform="win32") == "PS clipboard text\n"


def test_read_clipboard_linux_wl_paste_xclip_and_all_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_linux_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[0] == "wl-paste":
            raise FileNotFoundError("wl-paste")
        if cmd[0] == "xclip":
            return subprocess.CompletedProcess(cmd, 0, stdout="Linux xclip chat text", stderr="")
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(subprocess, "run", fake_linux_run)
    assert read_clipboard_text(platform="linux") == "Linux xclip chat text"
    assert calls[0][0] == "wl-paste" and calls[1][0] == "xclip"

    # wl-paste 剪贴板为空（stderr: Nothing is copied）应返回 "" 而非报错
    def fake_wl_empty(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Nothing is copied\n")

    monkeypatch.setattr(subprocess, "run", fake_wl_empty)
    assert read_clipboard_text(platform="linux") == ""

    # 全部后端均不可用时抛出 ClipboardReadError
    def fake_all_missing(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(subprocess, "run", fake_all_missing)
    monkeypatch.setitem(sys.modules, "tkinter", None)
    with pytest.raises(ClipboardReadError):
        read_clipboard_text(platform="linux")


def test_global_hotkey_listener_graceful_degradation_and_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. pynput 缺失或无图形界面时绝不崩溃，优雅降级返回 False
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "pynput" or name.startswith("pynput."):
            raise ImportError("No module named 'pynput'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    degraded = GlobalHotkeyListener("Cmd+Shift+K", lambda: None)
    assert degraded.start() is False
    assert degraded.active is False
    assert "ImportError" in degraded.unavailable_reason
    degraded.stop()  # 幂等安全

    # 2. 后端启动失败（例如无 DISPLAY）同样优雅降级
    def broken_backend(_mapping: dict[str, Any]) -> Any:
        raise RuntimeError("No X11 DISPLAY available")

    headless = GlobalHotkeyListener("Ctrl+Shift+K", lambda: None, backend_factory=broken_backend)
    assert headless.start() is False
    assert headless.active is False
    assert "No X11 DISPLAY" in headless.unavailable_reason

    # 3. 正常后端：触发热键执行回调，防抖拦截极短连击，回调异常不击穿监听线程
    triggered: list[int] = []
    registered_mapping: dict[str, Any] = {}
    stopped = {"flag": False}

    class FakeBackend:
        def __init__(self, mapping: dict[str, Any]) -> None:
            registered_mapping.update(mapping)

        def start(self) -> None:
            return None

        def stop(self) -> None:
            stopped["flag"] = True

    def flaky_callback() -> None:
        triggered.append(1)
        if len(triggered) == 1:
            raise RuntimeError("simulated callback error")

    listener = GlobalHotkeyListener(
        "Cmd+Shift+K",
        flaky_callback,
        debounce_seconds=10.0,
        backend_factory=FakeBackend,
    )
    assert listener.start() is True
    assert listener.active is True
    assert "<cmd>+<shift>+k" in registered_mapping

    # 连续两次触发：第 1 次在后台线程执行（内部异常被捕获），第 2 次在防抖窗口内被忽略
    registered_mapping["<cmd>+<shift>+k"]()
    registered_mapping["<cmd>+<shift>+k"]()
    assert listener._last_worker is not None
    listener._last_worker.join(timeout=2.0)
    assert len(triggered) == 1

    listener.stop()
    assert listener.active is False
    assert stopped["flag"] is True


def test_clipboard_catcher_pushes_to_ingest_quick_and_handles_hotkey_callback() -> None:
    seen_requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(
            (
                request.url.path,
                dict(request.headers),
                json.loads(request.content.decode("utf-8")),
            )
        )
        return httpx.Response(
            200,
            json={
                "data": {
                    "raw_input_id": 42,
                    "raw_input_ids": [42],
                    "status": "accepted",
                    "message_count": 2,
                },
                "meta": {},
            },
        )

    engine, store, tmp = _make_engine(handler, self_names=["小张"], hotkey="Cmd+Shift+K")
    try:
        copied_chat = (
            "王姐 2026-12-25 14:20:00\n"
            "下周五公司团建要30份低糖巴斯克\n"
            "小张 2026-12-25 14:21:00\n"
            "好的王姐，记下了"
        )
        results: list[ClipboardCaptureResult] = []
        registered: dict[str, Any] = {}

        class FakeHotkeyBackend:
            def __init__(self, mapping: dict[str, Any]) -> None:
                registered.update(mapping)

            def start(self) -> None:
                return None

            def stop(self) -> None:
                return None

        catcher = ClipboardCatcher(
            engine,
            clipboard_reader=lambda: copied_chat,
            on_result=results.append,
            hotkey_backend_factory=FakeHotkeyBackend,
            debounce_seconds=0.0,
        )
        assert catcher.start_hotkey() is True
        assert catcher.hotkey_active is True
        assert "<cmd>+<shift>+k" in registered

        # 模拟用户按下 Cmd+Shift+K 触发全局快捷键回调（异步派发至后台线程）
        done_event = threading.Event()
        catcher.set_on_result(lambda res: (results.append(res), done_event.set()))
        registered["<cmd>+<shift>+k"]()
        assert done_event.wait(timeout=2.0)

        assert len(seen_requests) == 1
        path, headers, body = seen_requests[0]
        assert path == "/api/sync/ingest-quick"
        assert headers.get("x-sync-token") == "ks_1_" + "f" * 48
        assert body == {
            "text": copied_chat,
            "source": "desktop_hotkey",
            "self_names": ["小张"],
        }
        assert len(results) == 1
        assert results[0].status == "synced"
        assert results[0].raw_input_id == 42
        assert results[0].raw_input_ids == [42]
        assert results[0].message_count == 2
        assert engine.tray_status == TrayStatus.GREEN
        assert store.get_today_stats().scanned == 1

        catcher.stop_hotkey()
        assert catcher.hotkey_active is False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_clipboard_catcher_empty_paused_unpaired_and_error_handling() -> None:
    calls = {"count": 0}
    mode = {"status_code": 200}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if mode["status_code"] == 401:
            return httpx.Response(401, json={"error": {"code": "UNAUTHENTICATED"}})
        if mode["status_code"] == 503:
            return httpx.Response(503, json={"error": {"code": "SERVICE_UNAVAILABLE"}})
        return httpx.Response(
            200,
            json={"data": {"raw_input_id": 1, "raw_input_ids": [1], "status": "ok", "message_count": 1}},
        )

    engine, _store, tmp = _make_engine(handler)
    try:
        # 1. 空剪贴板 → status="empty"，0 HTTP 请求
        empty_catcher = ClipboardCatcher(engine, clipboard_reader=lambda: "   \n\t ")
        res_empty = empty_catcher.capture_and_push()
        assert res_empty.status == "empty"
        assert res_empty.reason == "empty_clipboard"
        assert calls["count"] == 0

        # 2. 剪贴板读取异常 → status="error" 且标黄，0 HTTP 请求
        def boom_reader() -> str:
            raise ClipboardReadError("pbpaste failed")

        err_catcher = ClipboardCatcher(engine, clipboard_reader=boom_reader)
        res_read_err = err_catcher.capture_and_push()
        assert res_read_err.status == "error"
        assert "pbpaste failed" in res_read_err.reason
        assert engine.tray_status == TrayStatus.YELLOW
        assert calls["count"] == 0

        # 3. 暂停态 → status="idle" (paused)
        engine.toggle_pause()
        ok_catcher = ClipboardCatcher(engine, clipboard_reader=lambda: "王姐: 你好")
        res_paused = ok_catcher.capture_and_push()
        assert res_paused.status == "idle" and res_paused.reason == "paused"
        assert calls["count"] == 0
        engine.toggle_pause()

        # 4. 503 网络错误 → status="error" 且标黄
        mode["status_code"] = 503
        res_503 = ok_catcher.capture_and_push()
        assert res_503.status == "error"
        assert engine.tray_status == TrayStatus.YELLOW
        assert calls["count"] == 1

        # 5. 401 令牌吊销 → status="error" 且标红
        mode["status_code"] = 401
        res_401 = ok_catcher.capture_and_push()
        assert res_401.status == "error"
        assert engine.tray_status == TrayStatus.RED
        assert "吊销" in engine.notice

        # 6. 未配对（空 token）→ status="idle" (unpaired) 且标灰
        cfg = engine.config
        cfg.device_token = ""
        engine.update_config(cfg)
        res_unpaired = ok_catcher.capture_and_push()
        assert res_unpaired.status == "idle" and res_unpaired.reason == "unpaired"
        assert engine.tray_status == TrayStatus.GRAY
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_ui_server_sync_clipboard_and_config_self_names() -> None:
    pushed: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/sync/ingest-quick":
            pushed.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "data": {
                        "raw_input_id": 77,
                        "raw_input_ids": [77],
                        "status": "accepted",
                        "message_count": 3,
                    }
                },
            )
        return httpx.Response(404)

    engine, _store, tmp = _make_engine(handler)
    catcher = ClipboardCatcher(
        engine,
        clipboard_reader=lambda: "陈总 10:00\n明天上午确认合同",
    )
    server, _ = start_ui_server(engine, host="127.0.0.1", port=0, catcher=catcher)
    try:
        port = server.server_address[1]
        with httpx.Client(timeout=5.0) as http:
            cfg_resp = http.post(
                f"http://127.0.0.1:{port}/api/config",
                json={"self_names": ["小张", "张经理"], "hotkey": "Ctrl+Shift+K"},
            )
            assert cfg_resp.status_code == 200
            assert engine.config.self_names == ["小张", "张经理"]
            assert engine.config.hotkey == "Ctrl+Shift+K"

            clip_resp = http.post(f"http://127.0.0.1:{port}/api/sync-clipboard", json={})
            assert clip_resp.status_code == 200
            body = clip_resp.json()
            assert body["status"] == "synced"
            assert body["raw_input_id"] == 77
            assert body["message_count"] == 3
            assert pushed[0]["self_names"] == ["小张", "张经理"]
            assert pushed[0]["source"] == "desktop_hotkey"

            # P2-6 回归：非法 person_id 返回 400（不掉线），>64KB 文本（如 120KB）允许通过
            bad_pid_resp = http.post(
                f"http://127.0.0.1:{port}/api/sync-clipboard",
                json={"text": "王姐: 测试", "person_id": "not-an-int"},
            )
            assert bad_pid_resp.status_code == 400
            assert bad_pid_resp.json()["error"] == "invalid_person_id"

            neg_pid_resp = http.post(
                f"http://127.0.0.1:{port}/api/sync-clipboard",
                json={"text": "王姐: 测试", "person_id": -5},
            )
            assert neg_pid_resp.status_code == 400
            assert neg_pid_resp.json()["error"] == "invalid_person_id"

            big_text = "王姐 10:00\n" + ("长消息内容" * 10000)  # > 120KB UTF-8
            big_resp = http.post(
                f"http://127.0.0.1:{port}/api/sync-clipboard",
                json={"text": big_text},
            )
            assert big_resp.status_code == 200
            assert big_resp.json()["status"] == "synced"
            assert len(pushed) == 2
            assert pushed[1]["text"] == big_text
    finally:
        server.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


def test_hotkey_dispatches_off_hook_thread_and_drops_overlapping_triggers() -> None:
    """P1-6 回归：热键回调必须在后台 daemon 线程执行、绝不阻塞键盘钩子线程，且并发重入安全丢弃。"""
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    callback_threads: list[int] = []
    registered: dict[str, Any] = {}

    class FakeBackend:
        def __init__(self, mapping: dict[str, Any]) -> None:
            registered.update(mapping)

        def start(self) -> None:
            return None

        def stop(self) -> None:
            return None

    def slow_callback() -> None:
        callback_threads.append(threading.get_ident())
        started.set()
        release.wait(timeout=2.0)
        finished.set()

    listener = GlobalHotkeyListener(
        "Cmd+Shift+K",
        slow_callback,
        debounce_seconds=0.0,
        backend_factory=FakeBackend,
    )
    assert listener.start() is True
    hook_thread_id = threading.get_ident()

    t0 = time.monotonic()
    registered["<cmd>+<shift>+k"]()
    elapsed = time.monotonic() - t0
    assert elapsed < 0.1, f"hotkey handler blocked hook thread for {elapsed:.3f}s"
    assert started.wait(timeout=1.0)

    # 回调执行期间再次触发应被非阻塞锁直接丢弃，不重复执行
    registered["<cmd>+<shift>+k"]()
    release.set()
    assert finished.wait(timeout=1.0)
    if listener._last_worker is not None:
        listener._last_worker.join(timeout=1.0)

    assert len(callback_threads) == 1
    assert callback_threads[0] != hook_thread_id
    listener.stop()

    # ClipboardCatcher.capture_and_push 并发重入时第二次立即返回 idle/busy
    in_flight = threading.Event()
    allow_finish = threading.Event()
    http_calls = 0

    def slow_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        in_flight.set()
        allow_finish.wait(timeout=2.0)
        return httpx.Response(
            200,
            json={"data": {"raw_input_id": 9, "raw_input_ids": [9], "status": "ok", "message_count": 1}},
        )

    engine, _store, tmp = _make_engine(slow_handler)
    try:
        catcher = ClipboardCatcher(engine, clipboard_reader=lambda: "王姐: 并发测试")
        first_res: list[ClipboardCaptureResult] = []
        t1 = threading.Thread(target=lambda: first_res.append(catcher.capture_and_push()))
        t1.start()
        assert in_flight.wait(timeout=1.0)

        overlap = catcher.capture_and_push()
        assert overlap.status == "idle"
        assert overlap.reason == "busy"

        allow_finish.set()
        t1.join(timeout=2.0)
        assert http_calls == 1
        assert first_res[0].status == "synced"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
