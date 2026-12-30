"""Minimal WAL writer used by validation and runtime optional logging."""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from kait_os_main.utils.json_utils import safe_json_dumps

logger = logging.getLogger(__name__)


class WALWriter:
    """NDJSON 기반 WAL writer.

    계약:
    - append(record): `_wal_record` 라인 기록
    - finalize(delete_on_success=...): footer 기록 및 필요 시 파일 삭제
    - write/close: 레거시 호환 메서드
    """

    def __init__(
        self,
        *,
        session_id: str,
        wal_path: str | None = None,
        audit_hook: Callable[[str, str, tuple[Any, ...], dict[str, Any]], None] | None = None,
        sync_on_write: bool = False,
    ) -> None:
        self.session_id = str(session_id)
        self.sync_on_write = bool(sync_on_write)
        self._audit_hook = audit_hook

        base_path = Path(wal_path) if wal_path else Path("storage") / "wal"
        base_path.mkdir(parents=True, exist_ok=True)
        self.file_path = base_path / f"{self.session_id}_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}.ndjson"

        self._fp = None
        self._header_written = False
        self._closed = False

    def _audit(self, op: str, *args: Any, **kwargs: Any) -> None:
        if not self._audit_hook:
            return
        try:
            self._audit_hook("wal", op, args, kwargs)
        except Exception:
            logger.debug("[WALWriter] audit hook failed", exc_info=True)

    def _open_if_needed(self) -> None:
        if self._fp is not None:
            return
        self._audit("open_write", str(self.file_path))
        self._fp = self.file_path.open("a", encoding="utf-8")

    def _write_line(self, payload: dict[str, Any]) -> None:
        self._open_if_needed()
        assert self._fp is not None
        self._fp.write(safe_json_dumps(payload, ensure_ascii=False) + "\n")
        self._fp.flush()
        if self.sync_on_write:
            os.fsync(self._fp.fileno())

    async def append(self, record: dict[str, Any]) -> None:
        if self._closed:
            return
        if not self._header_written:
            self._write_line(
                {
                    "_wal_header": {
                        "session_id": self.session_id,
                        "created_at": datetime.now(UTC).isoformat(),
                    }
                }
            )
            self._header_written = True

        self._write_line(
            {
                "_wal_record": record,
                "timestamp": datetime.now(UTC).isoformat(),
            }
        )

    async def write(self, record: dict[str, Any]) -> None:
        """레거시 API 호환."""
        await self.append(record)

    async def finalize(self, *, delete_on_success: bool = True, success: bool = True) -> None:
        if self._closed:
            return

        if self._header_written:
            self._write_line(
                {
                    "_wal_footer": {
                        "status": "success" if success else "failed",
                        "closed_at": datetime.now(UTC).isoformat(),
                    }
                }
            )

        await self.close()

        if delete_on_success and success and self.file_path.exists():
            self._audit("delete", str(self.file_path))
            try:
                self.file_path.unlink()
            except Exception:
                logger.warning("[WALWriter] failed to delete WAL file: %s", self.file_path, exc_info=True)

    async def close(self) -> None:
        if self._fp is not None and not self._fp.closed:
            self._fp.close()
        self._closed = True
