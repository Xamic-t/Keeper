"""系统托盘图标与菜单（pystray + Pillow 动态状态灯：绿/灰/黄/红）。"""

import webbrowser

from PIL import Image, ImageDraw

from keeper_sync.engine import SyncEngine
from keeper_sync.models import TrayStatus

_STATUS_COLORS = {
    TrayStatus.GREEN: (62, 107, 72, 255),
    TrayStatus.GRAY: (156, 149, 138, 255),
    TrayStatus.YELLOW: (184, 134, 34, 255),
    TrayStatus.RED: (168, 50, 40, 255),
}


def make_status_icon(status: TrayStatus) -> Image.Image:
    """绘制 64x64 宣纸底印章色点托盘图标。"""
    img = Image.new("RGBA", (64, 64), (246, 243, 236, 255))
    draw = ImageDraw.Draw(img)
    color = _STATUS_COLORS.get(status, _STATUS_COLORS[TrayStatus.GRAY])
    draw.ellipse((12, 12, 52, 52), fill=color)
    return img


def run_tray(engine: SyncEngine, ui_url: str) -> None:
    """启动系统托盘主循环（支持打开 3 屏配置页、立即同步、暂停/恢复、退出）。"""
    import pystray

    def _open_ui(icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        webbrowser.open(ui_url)

    def _sync_now(icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        engine.capture_and_sync_once()
        icon.icon = make_status_icon(engine.tray_status)

    def _toggle_pause(icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        engine.toggle_pause()
        icon.icon = make_status_icon(engine.tray_status)

    def _quit(icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("打开控制面板", _open_ui, default=True),
        pystray.MenuItem("立即捕获同步", _sync_now),
        pystray.MenuItem(
            lambda _item: "恢复同步" if engine.config.paused else "暂停同步",
            _toggle_pause,
        ),
        pystray.MenuItem("退出", _quit),
    )
    icon = pystray.Icon(
        "keeper-desktop-sync",
        make_status_icon(engine.tray_status),
        "Keeper 只读同步助手",
        menu,
    )
    icon.run()
