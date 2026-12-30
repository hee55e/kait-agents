from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

logger = logging.getLogger(__name__)


class TokenLedgerRepositoryLifecycleMixin:
    """Token ledger repository lifecycle and table-availability helpers."""

    _table_available_cache: bool | None
    _missing_table_warning_emitted: bool

    @staticmethod
    def _is_undefined_table_error(exc: Exception) -> bool:
        candidates = [exc]
        seen: set[int] = set()
        while candidates:
            candidate = candidates.pop(0)
            if candidate is None:
                continue
            marker = id(candidate)
            if marker in seen:
                continue
            seen.add(marker)
            if candidate.__class__.__name__ == "UndefinedTableError":
                return True
            sqlstate = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
            if sqlstate == "42P01":
                return True
            nested = getattr(candidate, "orig", None)
            cause = getattr(candidate, "__cause__", None)
            context = getattr(candidate, "__context__", None)
            if nested is not None:
                candidates.append(nested)
            if cause is not None:
                candidates.append(cause)
            if context is not None:
                candidates.append(context)
        msg = str(exc).lower()
        return "undefinedtableerror" in msg or ("token_ledger" in msg and ("does not exist" in msg or "없습니다" in msg))

    async def _safe_rollback(self) -> bool:
        rollback = getattr(self.db, "rollback", None)
        if not callable(rollback):
            return False
        try:
            await rollback()
            return True
        except Exception as rollback_exc:
            logger.warning("[TokenLedgerRepository] rollback failed during fallback recovery: %s", rollback_exc)
            return False

    @classmethod
    def _is_table_unavailable(cls) -> bool:
        return cls._table_available_cache is False

    @classmethod
    def _mark_table_unavailable(cls) -> None:
        cls._table_available_cache = False
        if cls._missing_table_warning_emitted:
            return
        cls._missing_table_warning_emitted = True
        logger.warning(
            "[TokenLedgerRepository] token_ledger table unavailable; using chat_messages fallback until process restart"
        )

    @asynccontextmanager
    async def _isolated_ledger_operation(self) -> AsyncIterator[None]:
        begin_nested = getattr(self.db, "begin_nested", None)
        if callable(begin_nested):
            async with begin_nested():
                yield
            return
        yield

    @staticmethod
    def _ensure_int(value: Any) -> int:
        if isinstance(value, bool) or value is None:
            return 0
        try:
            return max(int(value), 0)
        except Exception:
            return 0
