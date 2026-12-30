"""
Terminal CWD persistence store backed by SQLite.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from uuid import UUID

from kait_os_main.services.system import app_paths


class TerminalCWDStateStore:
    """Persist and recover terminal CWD per user/terminal."""

    def __init__(self, db_path: str | None = None) -> None:
        root = Path(app_paths.get_app_data_root()) / "terminal"
        root.mkdir(parents=True, exist_ok=True)
        self._db_path = str(Path(db_path) if db_path else (root / "cwd_state.sqlite3"))
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db_path, timeout=5.0, check_same_thread=False)

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS terminal_cwd_state (
                        user_id TEXT NOT NULL,
                        terminal_id TEXT NOT NULL,
                        last_cwd TEXT NOT NULL,
                        updated_at REAL NOT NULL,
                        PRIMARY KEY (user_id, terminal_id)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_terminal_cwd_state_user_updated
                    ON terminal_cwd_state(user_id, updated_at DESC)
                    """
                )
                conn.commit()
            finally:
                conn.close()

    def save_last_cwd(
        self,
        *,
        user_id: UUID,
        terminal_id: UUID,
        cwd: str,
    ) -> None:
        normalized_cwd = str(cwd or "").strip()
        if not normalized_cwd:
            return
        now = time.time()

        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO terminal_cwd_state (user_id, terminal_id, last_cwd, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(user_id, terminal_id)
                    DO UPDATE SET last_cwd=excluded.last_cwd, updated_at=excluded.updated_at
                    """,
                    (str(user_id), str(terminal_id), normalized_cwd, now),
                )
                conn.commit()
            finally:
                conn.close()

    def load_last_cwd(
        self,
        *,
        user_id: UUID,
        terminal_id: UUID | None = None,
    ) -> str | None:
        with self._lock:
            conn = self._connect()
            try:
                row = None
                if terminal_id is not None:
                    row = conn.execute(
                        """
                        SELECT last_cwd
                        FROM terminal_cwd_state
                        WHERE user_id = ? AND terminal_id = ?
                        ORDER BY updated_at DESC
                        LIMIT 1
                        """,
                        (str(user_id), str(terminal_id)),
                    ).fetchone()
                if row is None:
                    row = conn.execute(
                        """
                        SELECT last_cwd
                        FROM terminal_cwd_state
                        WHERE user_id = ?
                        ORDER BY updated_at DESC
                        LIMIT 1
                        """,
                        (str(user_id),),
                    ).fetchone()
                if not row:
                    return None
                value = str(row[0]).strip()
                return value or None
            finally:
                conn.close()
