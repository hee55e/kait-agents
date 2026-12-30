"""Persisted analytics projection for ``chat_messages`` rows.

WHY THIS EXISTS
---------------
The dashboard's turn/client classification is derived from ``message_metadata``, a
jsonb column whose values routinely exceed the TOAST threshold (measured on the live
database: 44% of user rows over 2 KB, largest 3.1 MB). jsonb has no partial read, so
reading one 20-byte key decompresses the whole datum. Deriving the classification at
read time therefore cost 2.1-3.3 s per aggregate; reading it from small columns costs
3-39 ms — a 156x difference measured on the same rows, with identical answers.

THE DRIFT PROBLEM, AND THE GUARD
--------------------------------
A stored classification is only as good as the rules that produced it, and these rules
DO change (the turn vocabulary changed on 2026-07-29). A row written under older rules
keeps the older answer forever, which is exactly the class of silent skew the dashboard
already suffered once.

So every projected row carries ``ANALYTICS_PROJECTION_RULES_VERSION``, a fingerprint of
the vocabulary itself — edit any vocabulary constant and the fingerprint changes, which
marks every previously-written row stale. Readers must therefore never trust the columns
blindly: they count stale rows in the SAME pass that reads the values and fall back to
deriving from metadata when that count is non-zero. See
``dashboard_metrics_service`` for the reader side and
``scripts/backfill_message_analytics_projection.py`` for the repair side.
"""

from __future__ import annotations

import json
from hashlib import blake2b
from typing import Any, Final

from kait_os_main.core.common.request_analytics import (
    ANALYTICS_CLIENT_BUCKETS,
    CONVERSATION_TURN_ACTOR_ORIGINS,
    RUNTIME_CARRIER_ACTOR_KINDS,
    RUNTIME_CARRIER_ACTOR_ORIGINS,
    RUNTIME_CONTINUATION_CANONICAL_HINTS,
    RUNTIME_CONTINUATION_PROJECTION_KINDS,
    RUNTIME_CONTINUATION_REQUEST_SOURCES,
    RUNTIME_CONTINUATION_SOURCE_PREFIX,
    classify_request_analytics_client,
    is_conversation_turn_metadata,
)

TURN_SENDER_TYPES: Final[frozenset[str]] = frozenset({"user"})
MODEL_RESPONSE_SENDER_TYPES: Final[frozenset[str]] = frozenset({"assistant", "ai"})


def _fingerprint_vocabulary() -> str:
    """Short, deterministic fingerprint of every vocabulary the projection depends on.

    Sorted before hashing so it does not depend on set iteration order, and short
    enough to store per row. Adding, removing or renaming a single vocabulary entry
    changes this value, which is what makes previously-projected rows detectably stale
    instead of silently wrong.
    """

    payload = json.dumps(
        {
            "client_buckets": sorted(ANALYTICS_CLIENT_BUCKETS),
            "turn_actor_origins": sorted(CONVERSATION_TURN_ACTOR_ORIGINS),
            "carrier_actor_kinds": sorted(RUNTIME_CARRIER_ACTOR_KINDS),
            "carrier_actor_origins": sorted(RUNTIME_CARRIER_ACTOR_ORIGINS),
            "continuation_hints": sorted(RUNTIME_CONTINUATION_CANONICAL_HINTS),
            "continuation_projection_kinds": sorted(RUNTIME_CONTINUATION_PROJECTION_KINDS),
            "continuation_request_sources": sorted(RUNTIME_CONTINUATION_REQUEST_SOURCES),
            "continuation_source_prefix": RUNTIME_CONTINUATION_SOURCE_PREFIX,
        },
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    )
    return blake2b(payload.encode("utf-8"), digest_size=6).hexdigest()


ANALYTICS_PROJECTION_RULES_VERSION: Final[str] = _fingerprint_vocabulary()


def _witnessed_tokens(metadata: Any) -> tuple[int | None, int | None]:
    """Provider-reported totals still present in metadata, or ``(None, None)``.

    This mirrors ``build_witnessed_usage_tokens_sql``: persistence prunes ``token_usage``
    from most rows once the ledger has recorded them, so an absent value means "nothing
    left to witness" and must stay NULL rather than becoming a zero that reads as a
    measurement.
    """

    if not isinstance(metadata, dict):
        return None, None
    token_usage = metadata.get("token_usage")
    if not isinstance(token_usage, dict):
        return None, None
    totals = token_usage.get("totals")
    if not isinstance(totals, dict):
        return None, None

    def _coerce(value: Any) -> int | None:
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return None
        try:
            coerced = int(value)
        except (TypeError, ValueError):
            return None
        # A reported zero collapses to NULL, matching the backfill's NULLIF(...,0). The
        # two are already indistinguishable to every consumer — the SQL mirror wraps the
        # extraction in COALESCE(..., 0), so an absent value and a reported zero produce
        # the same aggregate — and keeping one representation is what lets the parity
        # check guard the classification drift it exists for.
        return coerced or None

    return _coerce(totals.get("input_tokens")), _coerce(totals.get("output_tokens"))


def build_message_analytics_projection(
    *,
    sender_type: Any,
    metadata: Any,
) -> dict[str, Any]:
    """Derive the persisted analytics columns for one row.

    Only the fields that apply to the row's role are populated: turn/client for the
    request side, witnessed usage for the model-response side. Everything else stays
    NULL so no reader can mistake an inapplicable field for a measured zero.
    """

    role = str(sender_type or "").strip().lower()
    projection: dict[str, Any] = {
        "is_conversation_turn": None,
        "analytics_client": None,
        "witnessed_input_tokens": None,
        "witnessed_output_tokens": None,
        "analytics_rules_version": ANALYTICS_PROJECTION_RULES_VERSION,
    }

    if role in TURN_SENDER_TYPES:
        projection["is_conversation_turn"] = bool(is_conversation_turn_metadata(metadata))
        bucket = classify_request_analytics_client(metadata if isinstance(metadata, dict) else None)
        projection["analytics_client"] = bucket if bucket in ANALYTICS_CLIENT_BUCKETS else "unknown"
    elif role in MODEL_RESPONSE_SENDER_TYPES:
        witnessed_input, witnessed_output = _witnessed_tokens(metadata)
        projection["witnessed_input_tokens"] = witnessed_input
        projection["witnessed_output_tokens"] = witnessed_output

    return projection


__all__ = [
    "ANALYTICS_PROJECTION_RULES_VERSION",
    "MODEL_RESPONSE_SENDER_TYPES",
    "TURN_SENDER_TYPES",
    "build_message_analytics_projection",
]
