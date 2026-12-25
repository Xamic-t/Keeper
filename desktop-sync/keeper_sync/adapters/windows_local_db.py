"""Batch M6b · Windows 增强：模式 B 本地聊天库严格只读增量扫描与微信版本变化熔断器。

安全底线：
  ① 先将源文件以只读拷贝到临时快照，再用 SQLite `file:...?mode=ro` 只读 URI 打开——
     绝不锁住客户端原库，绝不执行任何写入；
  ② 仅扫描纯文本单聊（Type=1 且非 @chatroom 群聊），按本地水位游标只取新增消息；
  ③ 任何表结构/字段/文件格式校验失败立即抛出 SchemaVersionMismatchError 触发熔断，
     停止重试并标黄提示切换模式 A 或暂用手机投喂，绝不弹窗轰炸。
"""

import shutil
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from keeper_sync.models import CapturedConversation, ChatMessage

CIRCUIT_BREAKER_NOTICE = (
    "检测到微信版本变化，自动同步已暂停，请切回模式 A 快捷捕获或暂用手机投喂"
)

_REQUIRED_MSG_COLUMNS = frozenset(
    {"localId", "Type", "CreateTime", "StrTalker", "StrContent", "IsSender"}
)


def _is_group_talker(talker: str) -> bool:
    return talker.lower().endswith(("@chatroom", "@im.chatroom"))


class SchemaVersionMismatchError(Exception):
    """本地聊天库表结构或版本校验失败，触发熔断。"""


class WindowsLocalDbScanner:
    """Windows 本地聊天库只读增量扫描器（跨平台可在 mock SQLite 夹具上单测）。"""

    def __init__(self, db_path: str | Path, *, platform: str = "wechat") -> None:
        self.db_path = Path(db_path)
        self.platform = platform

    def _open_readonly_snapshot(self) -> tuple[sqlite3.Connection, Path]:
        if not self.db_path.exists() or not self.db_path.is_file():
            raise SchemaVersionMismatchError(CIRCUIT_BREAKER_NOTICE)
        tmp_dir = Path(tempfile.mkdtemp(prefix="keeper_modeb_ro_"))
        snap = tmp_dir / "snapshot.db"
        try:
            shutil.copy2(self.db_path, snap)
            conn = sqlite3.connect(f"file:{snap}?mode=ro", uri=True, timeout=5.0)
            conn.row_factory = sqlite3.Row
            return conn, tmp_dir
        except (OSError, sqlite3.DatabaseError) as exc:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise SchemaVersionMismatchError(CIRCUIT_BREAKER_NOTICE) from exc

    def _validate_schema(self, conn: sqlite3.Connection) -> bool:
        """校验必需的 MSG 表和字段；返回是否存在可选 Contact 表。"""
        try:
            tables = {
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "MSG" not in tables:
                raise SchemaVersionMismatchError(CIRCUIT_BREAKER_NOTICE)
            cols = {
                str(r["name"]) for r in conn.execute("PRAGMA table_info(MSG)").fetchall()
            }
            if not _REQUIRED_MSG_COLUMNS.issubset(cols):
                raise SchemaVersionMismatchError(CIRCUIT_BREAKER_NOTICE)
            return "Contact" in tables
        except sqlite3.DatabaseError as exc:
            raise SchemaVersionMismatchError(CIRCUIT_BREAKER_NOTICE) from exc

    def scan_incremental(
        self,
        *,
        watermarks: dict[str, int] | None = None,
        max_rows: int = 500,
    ) -> list[CapturedConversation]:
        """严格只读扫描新增纯文本单聊消息，按会话分组返回 CapturedConversation 列表。"""
        conn, tmp_dir = self._open_readonly_snapshot()
        try:
            has_contact = self._validate_schema(conn)
            contact_names: dict[str, str] = {}
            if has_contact:
                try:
                    for row in conn.execute(
                        "SELECT UserName, Remark, NickName FROM Contact"
                    ).fetchall():
                        uname = str(row["UserName"] or "").strip()
                        display = (
                            str(row["Remark"] or "").strip()
                            or str(row["NickName"] or "").strip()
                            or uname
                        )
                        if uname:
                            contact_names[uname] = display
                except sqlite3.DatabaseError:
                    contact_names = {}

            try:
                cursor = conn.execute(
                    """
                    SELECT localId, Type, CreateTime, StrTalker, StrContent, IsSender
                    FROM MSG
                    WHERE Type = 1
                    ORDER BY localId ASC
                    """
                )
            except sqlite3.DatabaseError as exc:
                raise SchemaVersionMismatchError(CIRCUIT_BREAKER_NOTICE) from exc

            wm = watermarks or {}
            grouped: dict[str, list[ChatMessage]] = {}
            emitted = 0
            for row in cursor:
                talker = str(row["StrTalker"] or "").strip()
                content = str(row["StrContent"] or "").strip()
                if not talker or not content:
                    continue
                local_id = int(row["localId"])
                conv_key = f"{self.platform}:{talker.lower()}"
                if local_id <= int(wm.get(conv_key, 0)):
                    continue

                is_sender = int(row["IsSender"] or 0) == 1
                display_name = contact_names.get(talker, talker)
                speaker = "我" if is_sender else display_name
                ts_val = row["CreateTime"]
                said_at: str | None = None
                if isinstance(ts_val, (int, float)) and ts_val > 0:
                    said_at = datetime.fromtimestamp(float(ts_val), tz=UTC).isoformat()

                is_group = _is_group_talker(talker)
                grouped.setdefault(talker, []).append(
                    ChatMessage(
                        speaker=speaker,
                        content=content,
                        said_at=said_at,
                        msg_id=str(local_id),
                    )
                )
                if not is_group:
                    emitted += 1
                    if emitted >= max_rows:
                        break

            conversations: list[CapturedConversation] = []
            for talker, msgs in grouped.items():
                display_name = contact_names.get(talker, talker)
                is_group = _is_group_talker(talker)
                conversations.append(
                    CapturedConversation(
                        platform=self.platform,
                        external_id=talker,
                        display_name=display_name,
                        messages=msgs,
                        is_group=is_group,
                    )
                )
            return conversations
        finally:
            conn.close()
            shutil.rmtree(tmp_dir, ignore_errors=True)
