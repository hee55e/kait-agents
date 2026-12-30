"""Canonical per-session execution override document.

One sparse document per personal session: which LLM connection the session
should run on (``model_id`` from the owner's usable connections), the reasoning
effort for that session, and the session approval mode.

A missing field means "inherit": the processor default model/effort and the
normal approval policy. The persisted processor config is never mutated; the
override is applied per execution only.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from uuid import UUID

from kait_os_main.core.llm_direct.utils.contracts.thinking_contract import (
    KNOWN_THINKING_EFFORTS,
    normalize_thinking_effort,
)

SESSION_EXECUTION_OVERRIDE_SCHEMA = "kait.session-execution-override.v1"
SESSION_EXECUTION_OVERRIDE_VERSION = 1

# Canonical display order for effort options (the contract set is unordered).
EFFORT_ORDER = ("none", "auto", "minimal", "low", "medium", "high", "xhigh")

# Session approval modes. ``None`` is the normal Owner policy. ``auto_approve``
# promotes an Owner-policy ``ask`` to ``allow`` for this session only; it never
# reverses a denial and never removes the connector/runtime/high-risk floors.
SESSION_APPROVAL_MODES = ("auto_approve",)

_MODEL_ID_PATTERN = re.compile(r"^[0-9a-f]{64}$")

_DOCUMENT_KEYS = frozenset(
    {
        "schema",
        "schema_version",
        "revision",
        "model_id",
        "effort",
        "approval_mode",
        "digest",
        "updated_at",
        "updated_by_user_id",
    }
)


class SessionExecutionOverrideDocumentError(ValueError):
    """Stable, input-free validation failure for the override document."""

    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(message or code)
        self.code = code


def _canonical_model_id(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SessionExecutionOverrideDocumentError("invalid_model_id", "model_id must be a string or null")
    normalized = value.strip().lower()
    if not normalized:
        return None
    if not _MODEL_ID_PATTERN.match(normalized):
        raise SessionExecutionOverrideDocumentError("invalid_model_id", "model_id must be an opaque model id")
    return normalized


def _canonical_effort(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SessionExecutionOverrideDocumentError("invalid_effort", "effort must be a string or null")
    normalized = normalize_thinking_effort(value, default="")
    if not normalized:
        return None
    if normalized not in KNOWN_THINKING_EFFORTS:
        raise SessionExecutionOverrideDocumentError("invalid_effort", "effort is not a supported reasoning level")
    return normalized


def _canonical_approval_mode(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SessionExecutionOverrideDocumentError("invalid_approval_mode", "approval_mode must be a string or null")
    normalized = value.strip().lower()
    if not normalized:
        return None
    if normalized not in SESSION_APPROVAL_MODES:
        raise SessionExecutionOverrideDocumentError(
            "invalid_approval_mode", "approval_mode is not a supported session approval mode"
        )
    return normalized


def _canonical_uuid(value: Any, *, field: str) -> str:
    try:
        return str(UUID(str(value).strip()))
    except (TypeError, ValueError, AttributeError) as exc:
        raise SessionExecutionOverrideDocumentError(f"invalid_{field}", f"{field} must be a UUID string") from exc


def _digest(document_without_digest: dict[str, Any]) -> str:
    payload = json.dumps(
        document_without_digest,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def normalize_session_execution_override_document(
    raw_document: Any,
    *,
    require_digest: bool = True,
) -> dict[str, Any]:
    if not isinstance(raw_document, dict):
        raise SessionExecutionOverrideDocumentError("invalid_document", "override document must be an object")
    unknown = sorted(set(raw_document) - _DOCUMENT_KEYS)
    if unknown:
        raise SessionExecutionOverrideDocumentError("unknown_document_field", ",".join(unknown))
    if raw_document.get("schema") != SESSION_EXECUTION_OVERRIDE_SCHEMA:
        raise SessionExecutionOverrideDocumentError("invalid_schema", SESSION_EXECUTION_OVERRIDE_SCHEMA)
    version = raw_document.get("schema_version")
    if isinstance(version, bool) or version != SESSION_EXECUTION_OVERRIDE_VERSION:
        raise SessionExecutionOverrideDocumentError("invalid_schema_version", str(version))
    revision = raw_document.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
        raise SessionExecutionOverrideDocumentError("invalid_revision", "revision must be a non-negative integer")

    normalized: dict[str, Any] = {
        "schema": SESSION_EXECUTION_OVERRIDE_SCHEMA,
        "schema_version": SESSION_EXECUTION_OVERRIDE_VERSION,
        "revision": revision,
        "model_id": _canonical_model_id(raw_document.get("model_id")),
        "effort": _canonical_effort(raw_document.get("effort")),
        "approval_mode": _canonical_approval_mode(raw_document.get("approval_mode")),
    }
    if "updated_at" in raw_document:
        updated_at = raw_document.get("updated_at")
        if updated_at is not None and (not isinstance(updated_at, str) or not updated_at.strip()):
            raise SessionExecutionOverrideDocumentError("invalid_updated_at", "updated_at must be a non-empty string or null")
        normalized["updated_at"] = updated_at.strip() if isinstance(updated_at, str) else None
    if "updated_by_user_id" in raw_document:
        updated_by = raw_document.get("updated_by_user_id")
        normalized["updated_by_user_id"] = (
            _canonical_uuid(updated_by, field="updated_by_user_id") if updated_by is not None else None
        )

    expected_digest = _digest(normalized)
    supplied_digest = raw_document.get("digest")
    if require_digest and supplied_digest != expected_digest:
        raise SessionExecutionOverrideDocumentError("digest_mismatch", "document digest does not match canonical content")
    normalized["digest"] = expected_digest
    return normalized


def build_empty_session_execution_override_document() -> dict[str, Any]:
    return normalize_session_execution_override_document(
        {
            "schema": SESSION_EXECUTION_OVERRIDE_SCHEMA,
            "schema_version": SESSION_EXECUTION_OVERRIDE_VERSION,
            "revision": 0,
            "model_id": None,
            "effort": None,
            "approval_mode": None,
            "updated_at": None,
            "updated_by_user_id": None,
        },
        require_digest=False,
    )


def resolve_processor_execution_defaults(processor_config: Any) -> dict[str, Any]:
    """Read the processor's own model/effort so the composer can show the default.

    Mirrors ``LLMFactory._build_reasoning_config``: an explicit OFF toggle wins
    and reports ``effort="none"``.
    """
    config = processor_config if isinstance(processor_config, dict) else {}
    model = config.get("model") or config.get("model_override")
    model = model.strip() if isinstance(model, str) and model.strip() else None
    provider = config.get("provider")
    provider = provider.strip().lower() if isinstance(provider, str) and provider.strip() else None

    reasoning = config.get("reasoning") if isinstance(config.get("reasoning"), dict) else {}
    toggle = None
    if isinstance(reasoning.get("enabled"), bool):
        toggle = reasoning["enabled"]
    elif isinstance(reasoning.get("show_reasoning"), bool):
        toggle = reasoning["show_reasoning"]
    elif isinstance(config.get("show_reasoning"), bool):
        toggle = config["show_reasoning"]

    raw_effort = reasoning.get("effort") or config.get("reasoning_effort") or config.get("effort")
    if toggle is False:
        effort = "none"
    else:
        effort = normalize_thinking_effort(raw_effort, default="medium") if (raw_effort or reasoning) else None
        if effort is not None and effort not in KNOWN_THINKING_EFFORTS:
            effort = "medium"

    return {
        "model": model,
        "provider": provider,
        "effort": effort,
        "show_reasoning": bool(toggle) if isinstance(toggle, bool) else None,
    }


def ordered_effort_options(manifest: Any) -> list[dict[str, str]]:
    """Effort choices for one provider manifest, in canonical order."""
    options = manifest.get("config_options") if isinstance(manifest, dict) else None
    found: dict[str, str] = {}
    for option in options or []:
        if not isinstance(option, dict) or option.get("key") != "reasoning":
            continue
        nested = option.get("nested_options")
        for child in nested if isinstance(nested, list) else []:
            if not isinstance(child, dict) or child.get("key") != "effort":
                continue
            for item in child.get("options") or []:
                if not isinstance(item, dict):
                    continue
                value = normalize_thinking_effort(item.get("value"), default="")
                label = item.get("label")
                if value in KNOWN_THINKING_EFFORTS and value not in found:
                    found[value] = label.strip() if isinstance(label, str) and label.strip() else value
    if not found:
        return [{"value": value, "label": value} for value in EFFORT_ORDER if value in KNOWN_THINKING_EFFORTS]
    return [{"value": value, "label": found[value]} for value in EFFORT_ORDER if value in found]


__all__ = [
    "EFFORT_ORDER",
    "SESSION_APPROVAL_MODES",
    "SESSION_EXECUTION_OVERRIDE_SCHEMA",
    "SESSION_EXECUTION_OVERRIDE_VERSION",
    "SessionExecutionOverrideDocumentError",
    "build_empty_session_execution_override_document",
    "normalize_session_execution_override_document",
    "ordered_effort_options",
    "resolve_processor_execution_defaults",
]
