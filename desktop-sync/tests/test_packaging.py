"""打包辅助脚本单测：验证 macOS / Windows 打包命令构造且入口存在。"""

from build_package import ENTRY, build_pyinstaller_cmd


def test_build_pyinstaller_cmd_for_macos_and_windows() -> None:
    assert ENTRY.exists()

    mac_cmd = build_pyinstaller_cmd("darwin")
    assert "--windowed" in mac_cmd
    assert "--osx-bundle-identifier" in mac_cmd
    assert str(ENTRY) == mac_cmd[-1]

    win_cmd = build_pyinstaller_cmd("windows")
    assert "--windowed" in win_cmd
    assert "--onefile" in win_cmd
    assert str(ENTRY) == win_cmd[-1]
