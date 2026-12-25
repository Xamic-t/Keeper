"""本地 SQLite 持久化存储：配置、会话水位游标、已推指纹、断网重试队列与今日统计。"""

import json
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from keeper_sync.models import SyncConfig, SyncStats


def default_data_dir() -> Path:
    base = Path.home() / ".keeper-desktop-sync"
    base.mkdir(parents=True, exist_ok=True)
    return base


class LocalStore:
    """线程安全的本地 SQLite 存储（仅存小助手自身配置与同步状态，绝不触碰微信本地文件）。"""

    def __init__(self, db_path: Path | None = None) -> None:
        if db_path is None:
            db_path = default_data_dir() / "state.db"
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS kv_config (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS watermarks (
                    conv_key TEXT PRIMARY KEY,
                    cursor TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sent_fingerprints (
                    fingerprint TEXT PRIMARY KEY,
                    sent_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS retry_queue (
                    fingerprint TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    last_error TEXT
                );
                CREATE TABLE IF NOT EXISTS daily_stats (
                    day TEXT PRIMARY KEY,
                    scanned INTEGER NOT NULL DEFAULT 0,
                    duplicated INTEGER NOT NULL DEFAULT 0,
                    denoised INTEGER NOT NULL DEFAULT 0,
                    pending_created INTEGER NOT NULL DEFAULT 0,
                    blocked_local INTEGER NOT NULL DEFAULT 0,
                    queued_offline INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            conn.commit()

    # ---------- 配置 ----------

    def load_config(self) -> SyncConfig:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT v FROM kv_config WHERE k = 'sync_config'"
            ).fetchone()
            if row is None:
                return SyncConfig()
            try:
                return SyncConfig.from_dict(json.loads(row["v"]))
            except (ValueError, TypeError):
                return SyncConfig()

    def save_config(self, config: SyncConfig) -> None:
        payload = json.dumps(config.to_dict(), ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO kv_config (k, v) VALUES ('sync_config', ?) "
                "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                (payload,),
            )
            conn.commit()

    # ---------- 水位游标 ----------

    def get_watermark(self, conv_key: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT cursor FROM watermarks WHERE conv_key = ?", (conv_key,)
            ).fetchone()
            return str(row["cursor"]) if row is not None else None

    def set_watermark(self, conv_key: str, cursor: str) -> None:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO watermarks (conv_key, cursor, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(conv_key) DO UPDATE SET cursor = excluded.cursor, "
                "updated_at = excluded.updated_at",
                (conv_key, cursor, now),
            )
            conn.commit()

    def list_watermarks(self) -> dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT conv_key, cursor FROM watermarks").fetchall()
        return {str(row["conv_key"]): str(row["cursor"]) for row in rows}

    # ---------- 指纹防重 ----------

    def is_fingerprint_sent(self, fingerprint: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM sent_fingerprints WHERE fingerprint = ?", (fingerprint,)
            ).fetchone()
            return row is not None

    def mark_fingerprint_sent(self, fingerprint: str) -> None:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO sent_fingerprints (fingerprint, sent_at) VALUES (?, ?)",
                (fingerprint, now),
            )
            conn.commit()

    # ---------- 断网续传队列 ----------

    def enqueue_retry(self, fingerprint: str, payload: dict[str, Any], error: str) -> None:
        now = datetime.now(UTC).isoformat()
        raw = json.dumps(payload, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO retry_queue (fingerprint, payload_json, attempts, created_at, last_error)
                VALUES (?, ?, 1, ?, ?)
                ON CONFLICT(fingerprint) DO UPDATE SET
                    attempts = retry_queue.attempts + 1,
                    last_error = excluded.last_error
                """,
                (fingerprint, raw, now, error[:200]),
            )
            conn.commit()

    def list_retries(self, limit: int = 50) -> list[tuple[str, dict[str, Any]]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT fingerprint, payload_json FROM retry_queue "
                "ORDER BY created_at ASC LIMIT ?",
                (limit,),
            ).fetchall()
        out: list[tuple[str, dict[str, Any]]] = []
        for row in rows:
            try:
                out.append((str(row["fingerprint"]), json.loads(row["payload_json"])))
            except ValueError:
                continue
        return out

    def remove_retry(self, fingerprint: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM retry_queue WHERE fingerprint = ?", (fingerprint,))
            conn.commit()

    def retry_queue_size(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM retry_queue").fetchone()
            return int(row["cnt"]) if row else 0

    # ---------- 今日统计 ----------

    def get_today_stats(self, today: date | None = None) -> SyncStats:
        day = (today or date.today()).isoformat()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM daily_stats WHERE day = ?", (day,)).fetchone()
            if row is None:
                return SyncStats()
            return SyncStats(
                scanned=int(row["scanned"]),
                duplicated=int(row["duplicated"]),
                denoised=int(row["denoised"]),
                pending_created=int(row["pending_created"]),
                blocked_local=int(row["blocked_local"]),
                queued_offline=int(row["queued_offline"]),
            )

    def add_today_stats(
        self,
        *,
        scanned: int = 0,
        duplicated: int = 0,
        denoised: int = 0,
        pending_created: int = 0,
        blocked_local: int = 0,
        queued_offline: int = 0,
        today: date | None = None,
    ) -> SyncStats:
        day = (today or date.today()).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO daily_stats (
                    day, scanned, duplicated, denoised,
                    pending_created, blocked_local, queued_offline
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(day) DO UPDATE SET
                    scanned = daily_stats.scanned + excluded.scanned,
                    duplicated = daily_stats.duplicated + excluded.duplicated,
                    denoised = daily_stats.denoised + excluded.denoised,
                    pending_created = daily_stats.pending_created + excluded.pending_created,
                    blocked_local = daily_stats.blocked_local + excluded.blocked_local,
                    queued_offline = daily_stats.queued_offline + excluded.queued_offline
                """,
                (
                    day,
                    scanned,
                    duplicated,
                    denoised,
                    pending_created,
                    blocked_local,
                    queued_offline,
                ),
            )
            conn.commit()
        return self.get_today_stats(today=today)
