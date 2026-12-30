from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy import Select, desc, select

from kait_os_main.core.common.db_error_utils import is_failed_transaction_error
from kait_os_main.core.common.token_billing import (
    build_session_billing_summary,
    build_token_billing_payload,
)
from kait_os_main.core.common.token_ledger_pricing_projection import (
    build_token_ledger_pricing_projection,
)
from kait_os_main.core.common.token_usage import (
    normalize_observed_usage_payload,
    normalize_usage_payload,
    usage_has_observed_io,
)
from kait_os_main.db_models.token_ledger import TokenLedgerEntry
from kait_os_main.utils.json_utils import clone_json_value

logger = logging.getLogger(__name__)


class TokenLedgerRepositoryLedgerMixin:
    """Token ledger write/list/summary execution behaviors."""

    @staticmethod
    def _build_entry_key(
        *,
        session_id: UUID,
        message_id: UUID | None,
        turn_index: int | None,
        iteration: int | None,
    ) -> str:
        message_component = str(message_id) if message_id is not None else f"turn:{turn_index if turn_index is not None else 'na'}"
        normalized_iteration = int(iteration) if isinstance(iteration, int) else 0
        return f"{session_id}:{message_component}:{normalized_iteration}"

    @staticmethod
    def _serialize_entry(entry: TokenLedgerEntry) -> dict[str, Any]:
        token_usage = clone_json_value(entry.token_usage) if isinstance(entry.token_usage, dict) else None
        usage_payload = {
            "input_tokens": entry.input_tokens or 0,
            "output_tokens": entry.output_tokens or 0,
            "total_tokens": entry.total_tokens or 0,
            "cached_tokens": entry.cached_tokens or 0,
            "reasoning_tokens": entry.reasoning_tokens or 0,
        }
        if token_usage:
            token_usage_totals = token_usage.get("totals")
            token_usage_usage = token_usage.get("usage")
            source = token_usage_totals if isinstance(token_usage_totals, dict) else token_usage_usage
            normalized_from_token_usage = normalize_usage_payload(source if isinstance(source, dict) else {})
            if normalized_from_token_usage:
                usage_payload["input_tokens"] = int(
                    normalized_from_token_usage.get("input_tokens", usage_payload["input_tokens"])
                )
                usage_payload["output_tokens"] = int(
                    normalized_from_token_usage.get("output_tokens", usage_payload["output_tokens"])
                )
                usage_payload["total_tokens"] = int(
                    normalized_from_token_usage.get("total_tokens", usage_payload["total_tokens"])
                )
                if "cached_tokens" in normalized_from_token_usage:
                    usage_payload["cached_tokens"] = int(normalized_from_token_usage["cached_tokens"])
                if "reasoning_tokens" in normalized_from_token_usage:
                    usage_payload["reasoning_tokens"] = int(normalized_from_token_usage["reasoning_tokens"])
                io_sum = int(usage_payload["input_tokens"] + usage_payload["output_tokens"])
                usage_payload["total_tokens"] = max(int(usage_payload["total_tokens"]), io_sum)

        billing = build_token_billing_payload(
            usage=usage_payload,
            token_usage=token_usage,
            scope="entry",
            # Price the entry on the day it was recorded. Without this, an entry from
            # August read back in September would silently pick up September's rate
            # for a model whose card schedules a change (Claude Sonnet 5).
            as_of=entry.created_at,
        )
        return {
            "ledger_id": str(entry.ledger_id) if entry.ledger_id else None,
            "session_id": str(entry.session_id) if entry.session_id else None,
            "user_id": str(entry.user_id) if entry.user_id else None,
            "ai_instance_id": str(entry.ai_instance_id) if entry.ai_instance_id else None,
            "message_id": str(entry.message_id) if entry.message_id else None,
            "sender_type": entry.sender_type,
            "message_order": entry.message_order,
            "turn_index": entry.turn_index,
            "iteration": entry.iteration,
            "input_tokens": usage_payload["input_tokens"],
            "output_tokens": usage_payload["output_tokens"],
            "total_tokens": usage_payload["total_tokens"],
            "cached_tokens": usage_payload["cached_tokens"],
            "reasoning_tokens": usage_payload["reasoning_tokens"],
            "cumulative_input_tokens": entry.cumulative_input_tokens or 0,
            "cumulative_output_tokens": entry.cumulative_output_tokens or 0,
            "cumulative_total_tokens": entry.cumulative_total_tokens or 0,
            # cumulative_cached_/cumulative_reasoning_tokens are NOT stored columns:
            # _recompute_cumulative_rows derives them from each row's own counters on
            # every list/summary read. Cache and reasoning are SUBSET counters of
            # input/output (never additive), so they are accumulated beside the
            # totals — that is what lets a session view report its real cache-hit
            # ratio instead of only the current streaming turn.
            "token_usage": token_usage,
            "token_grid": clone_json_value(entry.token_grid) if isinstance(entry.token_grid, dict) else None,
            "billing": billing if isinstance(billing, dict) else None,
            "created_at": entry.created_at.isoformat() if entry.created_at else None,
            "source": "token_ledger",
        }

    @staticmethod
    def _latest_cumulative_from_rows(rows: list[dict[str, Any]]) -> dict[str, int]:
        if not rows:
            return {
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "cached_tokens": 0,
                "reasoning_tokens": 0,
            }
        last = rows[-1]
        return {
            "input_tokens": int(last.get("cumulative_input_tokens", 0)),
            "output_tokens": int(last.get("cumulative_output_tokens", 0)),
            "total_tokens": int(last.get("cumulative_total_tokens", 0)),
            "cached_tokens": int(last.get("cumulative_cached_tokens", 0)),
            "reasoning_tokens": int(last.get("cumulative_reasoning_tokens", 0)),
        }

    @classmethod
    def _recompute_cumulative_rows(cls, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cumulative_input = 0
        cumulative_output = 0
        cumulative_total = 0
        cumulative_cached = 0
        cumulative_reasoning = 0

        recalculated: list[dict[str, Any]] = []
        for row in rows:
            normalized = dict(row)
            current_input = cls._ensure_int(normalized.get("input_tokens"))
            current_output = cls._ensure_int(normalized.get("output_tokens"))
            current_total = cls._ensure_int(normalized.get("total_tokens", current_input + current_output))
            current_cached = cls._ensure_int(normalized.get("cached_tokens"))
            current_reasoning = cls._ensure_int(normalized.get("reasoning_tokens"))
            cumulative_input += current_input
            cumulative_output += current_output
            cumulative_total += current_total
            cumulative_cached += current_cached
            cumulative_reasoning += current_reasoning
            normalized["input_tokens"] = current_input
            normalized["output_tokens"] = current_output
            normalized["total_tokens"] = current_total
            normalized["cumulative_input_tokens"] = cumulative_input
            normalized["cumulative_output_tokens"] = cumulative_output
            normalized["cumulative_total_tokens"] = cumulative_total
            normalized["cumulative_cached_tokens"] = cumulative_cached
            normalized["cumulative_reasoning_tokens"] = cumulative_reasoning
            recalculated.append(normalized)
        return recalculated

    async def _get_latest_entry(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
    ) -> TokenLedgerEntry | None:
        stmt: Select = (
            select(TokenLedgerEntry)
            .where(
                TokenLedgerEntry.session_id == session_id,
                TokenLedgerEntry.user_id == user_id,
            )
            .order_by(desc(TokenLedgerEntry.created_at), desc(TokenLedgerEntry.ledger_id))
            .limit(1)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def _get_entry_by_key(self, *, entry_key: str) -> TokenLedgerEntry | None:
        stmt: Select = select(TokenLedgerEntry).where(TokenLedgerEntry.entry_key == entry_key).limit(1)
        result = await self.db.execute(stmt)
        row = result.scalar_one_or_none()
        return row if getattr(row, "entry_key", None) == entry_key else None

    async def upsert_entry(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        ai_instance_id: UUID | None,
        sender_type: str,
        message_id: UUID | None,
        message_order: int | None,
        turn_index: int | None,
        iteration: int | None,
        usage: dict[str, Any] | None,
        token_usage: dict[str, Any] | None,
        token_grid: dict[str, Any] | None,
    ) -> TokenLedgerEntry | None:
        """토큰 원장 엔트리 upsert (동일 owner 재저장 시 duplicate 금지)."""
        if self._is_table_unavailable():
            return None

        normalized = normalize_observed_usage_payload(usage if isinstance(usage, dict) else {})
        normalized_total = self._ensure_int(
            normalized.get("total_tokens", normalized.get("input_tokens", 0) + normalized.get("output_tokens", 0))
        )
        if not usage_has_observed_io(normalized):
            return None

        entry_key = self._build_entry_key(
            session_id=session_id,
            message_id=message_id,
            turn_index=turn_index,
            iteration=iteration,
        )
        # Pricing projection (usage_model / cache_creation / long-context partition):
        # computed once here so INSERT and UPDATE can never stamp different answers.
        pricing_projection = build_token_ledger_pricing_projection(
            usage=normalized,
            token_usage=token_usage if isinstance(token_usage, dict) else None,
        )

        try:
            async with self._isolated_ledger_operation():
                existing = await self._get_entry_by_key(entry_key=entry_key)
                if existing is None:
                    latest = await self._get_latest_entry(session_id=session_id, user_id=user_id)
                    prev_input = self._ensure_int(getattr(latest, "cumulative_input_tokens", 0)) if latest else 0
                    prev_output = self._ensure_int(getattr(latest, "cumulative_output_tokens", 0)) if latest else 0
                    prev_total = self._ensure_int(getattr(latest, "cumulative_total_tokens", 0)) if latest else 0

                    entry = TokenLedgerEntry(
                        entry_key=entry_key,
                        session_id=session_id,
                        user_id=user_id,
                        ai_instance_id=ai_instance_id,
                        message_id=message_id,
                        sender_type=sender_type,
                        message_order=message_order,
                        turn_index=turn_index,
                        iteration=iteration,
                        input_tokens=self._ensure_int(normalized.get("input_tokens")),
                        output_tokens=self._ensure_int(normalized.get("output_tokens")),
                        total_tokens=normalized_total,
                        cached_tokens=self._ensure_int(normalized.get("cached_tokens")),
                        reasoning_tokens=self._ensure_int(normalized.get("reasoning_tokens")),
                        cumulative_input_tokens=prev_input + self._ensure_int(normalized.get("input_tokens")),
                        cumulative_output_tokens=prev_output + self._ensure_int(normalized.get("output_tokens")),
                        cumulative_total_tokens=prev_total + normalized_total,
                        token_usage=clone_json_value(token_usage) if isinstance(token_usage, dict) else None,
                        token_grid=clone_json_value(token_grid) if isinstance(token_grid, dict) else None,
                        **pricing_projection,
                    )
                    self.db.add(entry)
                else:
                    existing.ai_instance_id = ai_instance_id
                    existing.message_id = message_id
                    existing.sender_type = sender_type
                    existing.message_order = message_order
                    existing.turn_index = turn_index
                    existing.iteration = iteration
                    existing.input_tokens = self._ensure_int(normalized.get("input_tokens"))
                    existing.output_tokens = self._ensure_int(normalized.get("output_tokens"))
                    existing.total_tokens = normalized_total
                    existing.cached_tokens = self._ensure_int(normalized.get("cached_tokens"))
                    existing.reasoning_tokens = self._ensure_int(normalized.get("reasoning_tokens"))
                    existing.token_usage = clone_json_value(token_usage) if isinstance(token_usage, dict) else None
                    existing.token_grid = clone_json_value(token_grid) if isinstance(token_grid, dict) else None
                    for column_name, column_value in pricing_projection.items():
                        setattr(existing, column_name, column_value)
                    entry = existing
                await self.db.flush()
                return entry
        except Exception as exc:
            if self._is_undefined_table_error(exc):
                self._mark_table_unavailable()
            logger.warning("[TokenLedgerRepository] append_entry failed (fail-open): %s", exc)
            return None

    async def append_entry(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        ai_instance_id: UUID | None,
        sender_type: str,
        message_id: UUID | None,
        message_order: int | None,
        turn_index: int | None,
        iteration: int | None,
        usage: dict[str, Any] | None,
        token_usage: dict[str, Any] | None,
        token_grid: dict[str, Any] | None,
    ) -> TokenLedgerEntry | None:
        return await self.upsert_entry(
            session_id=session_id,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            sender_type=sender_type,
            message_id=message_id,
            message_order=message_order,
            turn_index=turn_index,
            iteration=iteration,
            usage=usage,
            token_usage=token_usage,
            token_grid=token_grid,
        )

    async def list_session_entries(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        limit: int | None = 200,
    ) -> list[dict[str, Any]]:
        if self._is_table_unavailable():
            return await self._build_fallback_entries_from_chat_messages(
                session_id=session_id,
                user_id=user_id,
                limit=limit,
            )

        try:
            stmt: Select = (
                select(TokenLedgerEntry)
                .where(
                    TokenLedgerEntry.session_id == session_id,
                    TokenLedgerEntry.user_id == user_id,
                )
                .order_by(desc(TokenLedgerEntry.created_at), desc(TokenLedgerEntry.ledger_id))
            )
            if limit is not None:
                stmt = stmt.limit(max(limit, 1))
            async with self._isolated_ledger_operation():
                result = await self.db.execute(stmt)
                rows = list(reversed(result.scalars().all()))
            if rows:
                serialized = [self._serialize_entry(row) for row in rows]
                return self._recompute_cumulative_rows(serialized)
        except Exception as exc:
            if self._is_undefined_table_error(exc):
                self._mark_table_unavailable()
                if is_failed_transaction_error(exc):
                    await self._safe_rollback()
            else:
                logger.warning("[TokenLedgerRepository] list_session_entries failed, fallback to chat_messages: %s", exc)
                if is_failed_transaction_error(exc):
                    await self._safe_rollback()

        return await self._build_fallback_entries_from_chat_messages(
            session_id=session_id,
            user_id=user_id,
            limit=limit,
        )

    async def get_session_summary(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        limit: int = 200,
    ) -> dict[str, Any]:
        # Summary is a session aggregate, not a projection of the requested page.
        # Studio intentionally asks for the newest entry with limit=1; applying
        # that pagination to the aggregate shrank the session total to one row.
        entries = await self.list_session_entries(session_id=session_id, user_id=user_id, limit=None)
        cumulative = self._latest_cumulative_from_rows(entries)
        billing_summary = build_session_billing_summary(entries)
        return {
            "entries": len(entries),
            "turns": len([row for row in entries if row.get("turn_index") is not None]),
            "cumulative_input_tokens": cumulative["input_tokens"],
            "cumulative_output_tokens": cumulative["output_tokens"],
            "cumulative_total_tokens": cumulative["total_tokens"],
            # A session aggregate must expose the cache counters it already holds.
            # They are a SUBSET of input/output, so they are reported beside the
            # totals, never added to them. Omitting them forced every client to
            # reconstruct cache cost from a paged entry window or show zero.
            "cumulative_cached_tokens": cumulative["cached_tokens"],
            "cumulative_reasoning_tokens": cumulative["reasoning_tokens"],
            "billing": billing_summary,
            "source": entries[-1].get("source") if entries else "token_ledger",
        }
