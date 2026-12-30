"""Versioned compact coverage proof for terminal projection journal payloads."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from kait_os_main.core.common.payload_sanitizer import sanitize_multimodal_payload

from kait_os_main.core.common.repositories.message_repository_parts.execution.canonical_turn_reconciliation import (
    require_verified_projection_coverage,
)
from kait_os_main.utils.json_utils import clone_json_value

TERMINAL_PROJECTION_COVERAGE_V2_SCHEMA = "kait.terminal_projection_coverage.v2"
_V1_PROJECTION_COVERAGE_SCHEMA = "kait.canonical_turn_projection_coverage.v1"
_TRANSCRIPT_SHA256_KEY = "canonical_turn_transcript_sha256"
_TRANSCRIPT_UTF8_BYTES_KEY = "canonical_turn_transcript_utf8_bytes"
_COVERAGE_PACKET_SHA256_KEY = "coverage_packet_sha256"
_COVERAGE_PACKET_COUNT_KEY = "coverage_packet_count"
_REQUIRED_EMPTY_COVERAGE_KEYS = (
    "missing_durable_row_indexes",
    "missing_incoming_row_indexes",
    "unresolved_tool_call_ids",
    "orphan_tool_result_ids",
    "incoming_unresolved_tool_call_ids",
    "incoming_orphan_tool_result_ids",
)
_REQUIRED_COUNT_KEYS = (
    "durable_row_count",
    "incoming_row_count",
    "persisted_row_count",
)


def _canonical_json_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _canonical_transcript_fingerprint(
    canonical_turn_transcript: list[dict[str, Any]],
) -> tuple[str, int]:
    journal_canonical_transcript = sanitize_multimodal_payload(
        canonical_turn_transcript,
        preserve_semantic_text=True,
    )
    encoded = _canonical_json_bytes(journal_canonical_transcript)
    return hashlib.sha256(encoded).hexdigest(), len(encoded)


def _compact_projection_coverage_receipt(
    receipt: Mapping[str, Any],
) -> dict[str, Any]:
    receipt_copy = clone_json_value(dict(receipt))
    require_verified_projection_coverage(
        receipt_copy,
        require_persisted_rows=True,
    )
    transcript = receipt_copy.pop("canonical_turn_transcript", None)
    if not isinstance(transcript, list):
        raise ValueError(
            "Terminal projection V1 coverage receipt requires canonical transcript"
        )
    transcript_digest, transcript_bytes = _canonical_transcript_fingerprint(transcript)
    receipt_copy["schema"] = TERMINAL_PROJECTION_COVERAGE_V2_SCHEMA
    receipt_copy[_TRANSCRIPT_SHA256_KEY] = transcript_digest
    receipt_copy[_TRANSCRIPT_UTF8_BYTES_KEY] = transcript_bytes
    return receipt_copy


def _require_verified_compact_projection_coverage(
    receipt: Mapping[str, Any],
) -> dict[str, Any]:
    compact = clone_json_value(dict(receipt))
    if compact.get("schema") != TERMINAL_PROJECTION_COVERAGE_V2_SCHEMA:
        raise ValueError(
            "Canonical turn projection coverage verification failed: "
            f"schema={compact.get('schema')}"
        )
    if "canonical_turn_transcript" in compact:
        raise ValueError(
            "Terminal projection compact coverage receipt must not embed canonical transcript"
        )
    if compact.get("coverage_verified") is not True:
        raise ValueError(
            "Canonical turn projection coverage verification failed: coverage_verified=False"
        )
    for key in _REQUIRED_EMPTY_COVERAGE_KEYS:
        value = compact.get(key)
        if not isinstance(value, list) or value:
            raise ValueError(
                "Canonical turn projection coverage verification failed: "
                f"{key}={value}"
            )
    for key in _REQUIRED_COUNT_KEYS:
        value = compact.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(
                "Canonical turn projection coverage verification failed: "
                f"{key}={value}"
            )
    transcript_digest = compact.get(_TRANSCRIPT_SHA256_KEY)
    transcript_bytes = compact.get(_TRANSCRIPT_UTF8_BYTES_KEY)
    if (
        not isinstance(transcript_digest, str)
        or len(transcript_digest) != 64
        or any(char not in "0123456789abcdef" for char in transcript_digest)
        or not isinstance(transcript_bytes, int)
        or transcript_bytes < 0
    ):
        raise ValueError(
            "Canonical turn projection coverage verification failed: invalid transcript fingerprint"
        )
    v1_verifier_shape = clone_json_value(compact)
    v1_verifier_shape["schema"] = _V1_PROJECTION_COVERAGE_SCHEMA
    v1_verifier_shape["canonical_turn_transcript"] = []
    v1_verifier_shape.pop(_TRANSCRIPT_SHA256_KEY, None)
    v1_verifier_shape.pop(_TRANSCRIPT_UTF8_BYTES_KEY, None)
    require_verified_projection_coverage(
        v1_verifier_shape,
        require_persisted_rows=True,
    )
    return compact


def build_compact_terminal_projection_coverage_fields(
    projection_coverage_receipts: list[dict[str, Any]],
    *,
    canonical_turn_transcript: list[dict[str, Any]],
) -> dict[str, Any]:
    if not projection_coverage_receipts:
        raise ValueError("Terminal projection requires at least one coverage receipt")
    if not isinstance(canonical_turn_transcript, list):
        raise ValueError("Terminal projection requires canonical transcript")

    compact_receipts = [
        _compact_projection_coverage_receipt(receipt)
        for receipt in projection_coverage_receipts
    ]
    packet_digest = hashlib.sha256(_canonical_json_bytes(compact_receipts)).hexdigest()
    compact_receipts[-1][_COVERAGE_PACKET_SHA256_KEY] = packet_digest
    compact_receipts[-1][_COVERAGE_PACKET_COUNT_KEY] = len(compact_receipts)
    top_level_digest, top_level_bytes = _canonical_transcript_fingerprint(
        canonical_turn_transcript
    )
    final_receipt = compact_receipts[-1]
    if (
        final_receipt.get(_TRANSCRIPT_SHA256_KEY) != top_level_digest
        or final_receipt.get(_TRANSCRIPT_UTF8_BYTES_KEY) != top_level_bytes
    ):
        raise ValueError(
            "Terminal projection final coverage receipt transcript digest mismatch"
        )

    fields: dict[str, Any] = {
        "projection_coverage_receipt": clone_json_value(final_receipt),
    }
    if len(compact_receipts) > 1:
        fields["projection_coverage_receipts"] = clone_json_value(compact_receipts)
    return fields


def require_normalized_terminal_projection_coverage_receipts(
    marker_data: Mapping[str, Any],
) -> list[dict[str, Any]]:
    canonical_turn_transcript = marker_data.get("canonical_turn_transcript")
    if not isinstance(canonical_turn_transcript, list):
        raise ValueError(
            "Personal execution completion marker canonical transcript is missing"
        )

    raw_final_receipt = marker_data.get("projection_coverage_receipt")
    raw_receipts = marker_data.get("projection_coverage_receipts")
    if not isinstance(raw_final_receipt, Mapping):
        raise ValueError(
            "Personal execution completion marker receipt packet final/list mismatch"
        )
    if raw_receipts is None:
        if raw_final_receipt.get("schema") != TERMINAL_PROJECTION_COVERAGE_V2_SCHEMA:
            raise ValueError(
                "Personal execution completion marker receipt packet final/list mismatch"
            )
        receipt_candidates: list[Mapping[str, Any]] = [raw_final_receipt]
    elif isinstance(raw_receipts, list) and raw_receipts:
        if not all(isinstance(receipt, Mapping) for receipt in raw_receipts):
            raise ValueError(
                "Personal execution completion marker receipt packet final/list mismatch"
            )
        receipt_candidates = list(raw_receipts)
        if dict(raw_final_receipt) != dict(receipt_candidates[-1]):
            raise ValueError(
                "Personal execution completion marker receipt packet final/list mismatch"
            )
    else:
        raise ValueError(
            "Personal execution completion marker receipt packet final/list mismatch"
        )

    normalized: list[dict[str, Any]] = []
    top_level_digest, top_level_bytes = _canonical_transcript_fingerprint(
        canonical_turn_transcript
    )
    for index, candidate in enumerate(receipt_candidates):
        schema = candidate.get("schema")
        if schema == _V1_PROJECTION_COVERAGE_SCHEMA:
            receipt = clone_json_value(dict(candidate))
            require_verified_projection_coverage(
                receipt,
                require_persisted_rows=True,
            )
        elif schema == TERMINAL_PROJECTION_COVERAGE_V2_SCHEMA:
            receipt = _require_verified_compact_projection_coverage(candidate)
        else:
            raise ValueError(
                "Canonical turn projection coverage verification failed: "
                f"schema={schema}"
            )
        if index == len(receipt_candidates) - 1:
            if schema == _V1_PROJECTION_COVERAGE_SCHEMA:
                if receipt.get("canonical_turn_transcript") != canonical_turn_transcript:
                    raise ValueError(
                        "Personal execution completion marker transcript/receipt mismatch"
                    )
            elif (
                receipt.get(_TRANSCRIPT_SHA256_KEY) != top_level_digest
                or receipt.get(_TRANSCRIPT_UTF8_BYTES_KEY) != top_level_bytes
            ):
                raise ValueError(
                    "Terminal projection final coverage receipt transcript digest mismatch"
                )
        normalized.append(receipt)

    if all(
        receipt.get("schema") == TERMINAL_PROJECTION_COVERAGE_V2_SCHEMA
        for receipt in normalized
    ):
        final_packet_receipt = normalized[-1]
        packet_count = final_packet_receipt.get(_COVERAGE_PACKET_COUNT_KEY)
        packet_digest = final_packet_receipt.get(_COVERAGE_PACKET_SHA256_KEY)
        if packet_count != len(normalized) or not isinstance(packet_digest, str):
            raise ValueError(
                "Terminal projection compact coverage packet metadata mismatch"
            )
        packet_body = clone_json_value(normalized)
        packet_body[-1].pop(_COVERAGE_PACKET_COUNT_KEY, None)
        packet_body[-1].pop(_COVERAGE_PACKET_SHA256_KEY, None)
        expected_packet_digest = hashlib.sha256(
            _canonical_json_bytes(packet_body)
        ).hexdigest()
        if packet_digest != expected_packet_digest:
            raise ValueError(
                "Terminal projection compact coverage packet digest mismatch"
            )
    elif any(
        receipt.get("schema") == TERMINAL_PROJECTION_COVERAGE_V2_SCHEMA
        for receipt in normalized
    ):
        raise ValueError(
            "Terminal projection coverage packet must not mix V1 and V2 receipts"
        )
    return normalized



def require_terminal_projection_coverage_packet_binding(
    marker_data: Mapping[str, Any],
) -> tuple[str, int] | None:
    """Return the independently bindable ordered V2 packet identity, if present."""

    raw_final_receipt = marker_data.get("projection_coverage_receipt")
    if (
        not isinstance(raw_final_receipt, Mapping)
        or raw_final_receipt.get("schema") != TERMINAL_PROJECTION_COVERAGE_V2_SCHEMA
    ):
        return None
    normalized = require_normalized_terminal_projection_coverage_receipts(marker_data)
    final_receipt = normalized[-1]
    packet_digest = final_receipt.get(_COVERAGE_PACKET_SHA256_KEY)
    packet_count = final_receipt.get(_COVERAGE_PACKET_COUNT_KEY)
    if not isinstance(packet_digest, str) or not isinstance(packet_count, int):
        raise ValueError("Terminal projection compact coverage packet binding is invalid")
    return packet_digest, packet_count
