from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.config import Settings

SCHEMA_VERSION = 2

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entities (
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    updated_at INTEGER NOT NULL DEFAULT 0,
    deleted_at INTEGER,
    PRIMARY KEY (kind, id)
);

CREATE INDEX IF NOT EXISTS idx_entities_kind_deleted
    ON entities(kind, deleted_at);

CREATE TABLE IF NOT EXISTS habit_days (
    habit_id TEXT NOT NULL,
    day_key TEXT NOT NULL,
    completion_json TEXT,
    updated_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (habit_id, day_key)
);

CREATE TABLE IF NOT EXISTS habit_cleared (
    habit_id TEXT PRIMARY KEY,
    cleared_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS mcp_idempotency (
    scope TEXT NOT NULL,
    key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    PRIMARY KEY (scope, key)
);

CREATE INDEX IF NOT EXISTS idx_mcp_idempotency_expiry
    ON mcp_idempotency(expires_at);

CREATE TABLE IF NOT EXISTS digest_log (
    day_key TEXT PRIMARY KEY,
    sent_at INTEGER NOT NULL,
    hub_episode_id TEXT,
    summary_chars INTEGER NOT NULL DEFAULT 0
);
"""

class Database:
    """SQLite WAL persistence layer with a process-wide write lock."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.RLock()
        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings.backups_dir.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.settings.db_path),
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_schema(self) -> None:
        with self.write_transaction() as conn:
            current = self._schema_version(conn)
            if current > SCHEMA_VERSION:
                raise RuntimeError(
                    "Database schema is newer than this server supports "
                    f"({current} > {SCHEMA_VERSION}); refusing to downgrade."
                )
            for stmt in SCHEMA_SQL.strip().split(";"):
                sql = stmt.strip()
                if sql:
                    conn.execute(sql)
            conn.execute(
                "INSERT INTO meta(key, value) VALUES ('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(SCHEMA_VERSION),),
            )
            conn.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES ('revision', '0')"
            )

    @staticmethod
    def _schema_version(conn: sqlite3.Connection) -> int:
        try:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()
        except sqlite3.OperationalError:
            return 0
        return int(row["value"]) if row else 0

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write_transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                if conn.in_transaction:
                    conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def get_revision(self, conn: sqlite3.Connection | None = None) -> int:
        if conn is not None:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'revision'"
            ).fetchone()
            return int(row["value"]) if row else 0
        with self.read_connection() as c:
            return self.get_revision(c)

    def bump_revision(self, conn: sqlite3.Connection) -> int:
        current = self.get_revision(conn)
        nxt = current + 1
        conn.execute(
            "INSERT INTO meta(key, value) VALUES ('revision', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(nxt),),
        )
        return nxt

    def write_json_backup(self, snapshot: dict[str, Any]) -> Path:
        """Write a native Streak-compatible JSON backup and prune expired ones."""
        self.settings.backups_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S")
        target = (
            self.settings.backups_dir
            / f"streak_backup_{stamp}_{self.settings.server_device_id}.json"
        )
        tmp = target.with_suffix(".json.part")
        tmp.write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(target)
        self.prune_backups()
        return target

    def prune_backups(self) -> None:
        cutoff = time.time() - self.settings.backup_keep_days * 86400
        files = sorted(
            self.settings.backups_dir.glob("streak_backup_*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for path in files[3:]:
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except OSError:
                pass

    IDEMPOTENCY_SCOPE = "default"
    IDEMPOTENCY_TTL_MS = 30 * 24 * 60 * 60 * 1000

    def claim_idempotency(
        self,
        conn: sqlite3.Connection,
        key: str,
        request_hash: str,
        now: int,
    ) -> tuple[str, Any | None]:
        """Reserve a key inside the caller's transaction.

        Returns ("new", None), ("replay", saved payload) or ("conflict", None).
        A "new" reservation is only durable if the caller commits the same
        transaction that creates the entity, so a crash cannot strand a key.
        """
        self.prune_idempotency(conn, now)
        row = conn.execute(
            "SELECT request_hash, response_json FROM mcp_idempotency "
            "WHERE scope = ? AND key = ?",
            (self.IDEMPOTENCY_SCOPE, key),
        ).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO mcp_idempotency"
                "(scope, key, request_hash, response_json, created_at, expires_at) "
                "VALUES (?, ?, ?, '{}', ?, ?)",
                (
                    self.IDEMPOTENCY_SCOPE,
                    key,
                    request_hash,
                    now,
                    now + self.IDEMPOTENCY_TTL_MS,
                ),
            )
            return "new", None
        if row["request_hash"] != request_hash:
            return "conflict", None
        try:
            saved = json.loads(row["response_json"])
        except json.JSONDecodeError:
            return "conflict", None
        if not saved:
            # Reservation from an older failed attempt: let this call proceed.
            return "new", None
        return "replay", saved

    def store_idempotency(
        self,
        conn: sqlite3.Connection,
        key: str,
        request_hash: str,
        payload: Any,
        now: int,
    ) -> None:
        conn.execute(
            "UPDATE mcp_idempotency SET request_hash = ?, response_json = ?, "
            "created_at = ?, expires_at = ? WHERE scope = ? AND key = ?",
            (
                request_hash,
                json.dumps(payload, ensure_ascii=False),
                now,
                now + self.IDEMPOTENCY_TTL_MS,
                self.IDEMPOTENCY_SCOPE,
                key,
            ),
        )

    def prune_idempotency(self, conn: sqlite3.Connection, now: int) -> int:
        cur = conn.execute(
            "DELETE FROM mcp_idempotency WHERE expires_at < ?", (now,)
        )
        return int(cur.rowcount or 0)
