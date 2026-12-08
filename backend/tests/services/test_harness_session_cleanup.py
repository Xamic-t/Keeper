"""D-10：dsh 会话文件清理——只删自己那一个。

对应 `docs/29` D-10（用户 2026-12-08 拍板 A）、`ARCHITECTURE` v3.6 §23。

**为什么只删自己**：`~/.dsh/sessions` 可能同时有别的 dsh 项目的会话（甚至另一个 Keeper 用户）。
按 mtime 批量清会误删；按 session_id 精确前缀匹配，一用户一进程，回收时机明确。
"""

import tempfile
from pathlib import Path

import pytest

from app.services import harness


@pytest.fixture
def sessions_dir(monkeypatch: pytest.MonkeyPatch) -> Path:
    # 这台机器上 pytest 的 tmp_path 会撞 FileExistsError（沙箱 shim），用 mkdtemp
    folder = Path(tempfile.mkdtemp(prefix="keeper-sessions-"))
    monkeypatch.setenv("DSH_SESSIONS_DIR", str(folder))
    yield folder
    for path in folder.iterdir():
        path.unlink(missing_ok=True)
    folder.rmdir()


async def test_stop_removes_only_own_session_files(sessions_dir: Path) -> None:
    runtime = harness._Runtime(user_id=7)
    own = sessions_dir / f"{runtime.session_id}.json"
    own.write_text("{}")
    own_log = sessions_dir / f"{runtime.session_id}.log"
    own_log.write_text("")
    other = sessions_dir / "keeper-8-1700000000.json"
    other.write_text("{}")
    unrelated = sessions_dir / "some-other-project.json"
    unrelated.write_text("{}")

    await runtime._stop()

    assert not own.exists(), "自己的会话文件应该被删"
    assert not own_log.exists()
    assert other.exists(), "别人的会话文件不许动"
    assert unrelated.exists()


async def test_missing_directory_is_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DSH_SESSIONS_DIR", "/nonexistent/keeper-sessions")
    runtime = harness._Runtime(user_id=7)
    # 目录不存在时不许抛：清理是收尾动作，不能影响进程回收
    await runtime._stop()


def test_prefix_match_does_not_hit_longer_user_id(sessions_dir: Path) -> None:
    """`keeper-1-<ts>` 不能误删 `keeper-11-<ts>`。"""
    runtime = harness._Runtime(user_id=1)
    longer = sessions_dir / f"keeper-11-{runtime.session_id.rsplit('-', 1)[-1]}.json"
    longer.write_text("{}")

    assert harness._cleanup_session_files(runtime.session_id) == 0
    assert longer.exists()
