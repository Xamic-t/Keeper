"""Keeper 独立桌面只读同步小助手入口。"""

import argparse
import logging
import time

from keeper_sync.engine import SyncEngine
from keeper_sync.store import LocalStore
from keeper_sync.tray import run_tray
from keeper_sync.ui_server import start_ui_server

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)


def main() -> None:
    parser = argparse.ArgumentParser(description="Keeper 桌面只读同步助手")
    parser.add_argument("--port", type=int, default=18432, help="本地配置页端口")
    parser.add_argument("--headless", action="store_true", help="无托盘模式（仅运行本地配置页）")
    args = parser.parse_args()

    store = LocalStore()
    engine = SyncEngine(store)
    server, _thread = start_ui_server(engine, host="127.0.0.1", port=args.port)
    ui_url = f"http://127.0.0.1:{args.port}"
    logger.info("Keeper desktop sync UI listening at %s", ui_url)

    try:
        if args.headless:
            while True:
                time.sleep(1.0)
        else:
            run_tray(engine, ui_url)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
