from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy import Select, select

from kait_os_main.core.common.db_error_utils import is_failed_transaction_error
from kait_os_main.core.common.token_billing import build_token_billing_payload
from kait_os_main.core.common.token_usage import (
    build_token_grid_payload,
    build_token_usage_payload,
    extract_observed_usage_from_metadata,
    normalize_observed_usage_payload,
    usage_has_observed_io,
)
from kait_os_main.db_models.chat_memory import ChatMessage
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)

_AI_SENDER_TYPES = {"ai", "assistant"}


class TokenLedgerRepositoryFallbackMixin:
    """Fallback token ledger reconstruction from chat_messages."""

    async def _load_fallback_chat_rows(self, stmt: Select) -> list[Any]:
        async with self._isolated_ledger_operation():
            result = await self.db.execute(stmt)
            return list(reversed(result.scalars().all()))

    async def _query_fallback_chat_rows_with_recovery(self, stmt: Select) -> list[Any]:
        try:
            return await self._load_fallback_chat_rows(stmt)
        except Exception as exc:
            recovered = False
            if is_failed_transaction_error(exc):
                recovered = await self._safe_rollback()
            if recovered:
                try:
                    rows = await self._load_fallback_chat_rows(stmt)
                except Exception as retry_exc:
                    logger.warning("[TokenLedgerRepository] fallback chat_messages retry failed: %s", retry_exc)
                    return []
                logger.info("[TokenLedgerRepository] recovered aborted transaction and used fallback chat_messages rows")
                return rows

            logger.warning("[TokenLedgerRepository] fallback chat_messages query failed: %s", exc)
            return []

    def _build_fallback_entry_from_message(
        self,
        *,
        msg: Any,
        cumulative: dict[str, int],
    ) -> dict[str, Any] | None:
        sender_type = getattr(msg, "sender_type", None)
        if sender_type not in _AI_SENDER_TYPES:
            return None

        metadata = getattr(msg, "message_metadata", None)
        metadata = metadata if isinstance(metadata, dict) else {}
        usage = extract_observed_usage_from_metadata(metadata)
        token_usage = None
        if not isinstance(token_usage, dict):
            token_usage = metadata.get("token_usage")
        if not isinstance(token_usage, dict):
            token_usage = build_token_usage_payload(usage=usage or None)
        if not usage_has_observed_io(usage):
            return None

        normalized = normalize_observed_usage_payload(usage if isinstance(usage, dict) else {})
        current_input = self._ensure_int(normalized.get("input_tokens"))
        current_output = self._ensure_int(normalized.get("output_tokens"))
        current_total = self._ensure_int(normalized.get("total_tokens", current_input + current_output))
        cumulative["input"] += current_input
        cumulative["output"] += current_output
        cumulative["total"] += current_total
        message_order = getattr(msg, "message_order", None)
        timestamp = getattr(msg, "timestamp", None)
        billing_payload = build_token_billing_payload(
            usage=normalized,
            token_usage=token_usage if isinstance(token_usage, dict) else None,
            scope="entry",
            # Price the message on the day it happened, so a model with a dated rate
            # is not re-priced by today's row when this entry is read back later.
            as_of=timestamp,
        )
        return {
            "ledger_id": None,
            "session_id": str(msg.session_id) if getattr(msg, "session_id", None) else None,
            "user_id": str(msg.user_id) if getattr(msg, "user_id", None) else None,
            "ai_instance_id": str(msg.ai_instance_id) if getattr(msg, "ai_instance_id", None) else None,
            "message_id": str(msg.message_id) if getattr(msg, "message_id", None) else None,
            "sender_type": sender_type,
            "message_order": message_order,
            "turn_index": ((message_order // 2) + 1) if message_order is not None else None,
            "iteration": token_usage.get("iteration") if isinstance(token_usage, dict) else None,
            "input_tokens": current_input,
            "output_tokens": current_output,
            "total_tokens": current_total,
            "cached_tokens": self._ensure_int(normalized.get("cached_tokens")),
            "reasoning_tokens": self._ensure_int(normalized.get("reasoning_tokens")),
            "cumulative_input_tokens": cumulative["input"],
            "cumulative_output_tokens": cumulative["output"],
            "cumulative_total_tokens": cumulative["total"],
            "token_usage": clone_json_value(token_usage) if isinstance(token_usage, dict) else None,
            "token_grid": build_token_grid_payload(token_usage) if isinstance(token_usage, dict) else None,
            "billing": billing_payload if isinstance(billing_payload, dict) else None,
            "created_at": timestamp.isoformat() if timestamp else None,
            "source": "fallback_chat_messages",
        }

    async def _build_fallback_entries_from_chat_messages(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        limit: int | None,
    ) -> list[dict[str, Any]]:
        """
        TokenLedger 테이블이 없거나 조회 실패 시, chat_messages 메타데이터로 복원.
        """
        stmt: Select = (
            select(ChatMessage)
            .where(
                ChatMessage.session_id == session_id,
                ChatMessage.user_id == user_id,
            )
            .order_by(ChatMessage.message_order.desc())
        )
        if limit is not None:
            stmt = stmt.limit(max(limit, 1))

        rows = await self._query_fallback_chat_rows_with_recovery(stmt)
        if not rows:
            return []

        cumulative = {"input": 0, "output": 0, "total": 0}
        entries: list[dict[str, Any]] = []

        for msg in rows:
            entry = self._build_fallback_entry_from_message(msg=msg, cumulative=cumulative)
            if entry is None:
                continue
            entries.append(entry)

        return self._recompute_cumulative_rows(entries)
