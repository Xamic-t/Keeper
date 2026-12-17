"""Keeper Desktop Sync 跨平台打包辅助脚本（PyInstaller，支持 macOS .app / Windows .exe）。

用法：
  cd desktop-sync && uv run python build_package.py --dry-run
  cd desktop-sync && uv run --with pyinstaller python build_package.py
"""

from __future__ import annotations

import argparse
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENTRY = ROOT / "keeper_sync" / "main.py"


def build_pyinstaller_cmd(target_os: str | None = None) -> list[str]:
    """按目标平台组装无控制台窗口的单目录/应用包 PyInstaller 参数。"""
    system = (target_os or platform.system()).lower()
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--name",
        "KeeperSync",
        "--windowed",
        "--hidden-import",
        "pystray",
        "--hidden-import",
        "PIL",
    ]
    if system == "darwin":
        cmd.extend(["--osx-bundle-identifier", "com.keeper.desktopsync"])
    elif system == "windows":
        cmd.append("--onefile")
    cmd.append(str(ENTRY))
    return cmd


def main() -> int:
    parser = argparse.ArgumentParser(description="构建 KeeperSync 桌面可执行包")
    parser.add_argument("--dry-run", action="store_true", help="仅打印打包命令，不执行构建")
    parser.add_argument("--target", choices=("darwin", "windows", "linux"), default=None)
    args = parser.parse_args()

    if not ENTRY.exists():
        print(f"入口文件不存在：{ENTRY}", file=sys.stderr)
        return 1

    cmd = build_pyinstaller_cmd(args.target)
    print("打包命令：", " ".join(cmd))
    if args.dry_run:
        return 0
    return subprocess.run(cmd, cwd=str(ROOT), check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
