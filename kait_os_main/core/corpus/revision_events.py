from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from difflib import unified_diff
from typing import Any
from uuid import UUID

from kait_os_main.core.corpus.context_projection import normalize_context_projection
from kait_os_main.core.corpus.revision_state import try_bump_corpus_content_revision
from kait_os_main.core.corpus.utils.vfs_paths import (
    fallback_imprint_vfs_path,
    infer_kind_from_imprint_type,
    infer_kind_from_path,
    is_folder_imprint,
)
from kait_os_main.db_models.corpus import CorpusRevisionEvent
from sqlalchemy.ext.asyncio import AsyncSession

MUTATION_DIFF_SCHEMA = "kait.corpus.mutation_diff.v1"
VERSION_ALGORITHM = "sha256:c14n:v1"
_VERSION_LENGTH = 16
_AUDIT_METADATA_KEYS = {"_audit_history", "_audit_last"}
_FIELD_DIFF_KEYS = (
    "path",
    "name",
    "kind",
    "imprint_type",
    "node_type",
    "is_dir",
    "context_projection",
    "embed_enabled",
    "embed_inherited",
    "imprint_metadata",
)
_VERSION_KEYS = (
    "imprint_id",
    "path",
    "name",
    "content",
    "context_projection",
    "node_type",
    "imprint_type",
    "embed_enabled",
    "embed_inherited",
    "imprint_metadata",
)


def _get_value(source: Any, key: str, default: Any = None) -> Any:
    if isinstance(source, dict):
        return source.get(key, default)
    return getattr(source, key, default)


def _jsonable(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in sorted(value.items(), key=lambda item: str(item[0]))}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, set):
        return [_jsonable(item) for item in sorted(value, key=lambda item: str(item))]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def sanitize_revision_metadata(metadata: Any) -> dict[str, Any]:
    if not isinstance(metadata, dict):
        return {}
    return {
        str(key): _jsonable(value)
        for key, value in sorted(metadata.items(), key=lambda item: str(item[0]))
        if str(key) not in _AUDIT_METADATA_KEYS
    }


def normalize_changed_fields(changed_fields: Any) -> list[str] | None:
    if not isinstance(changed_fields, (list, tuple, set)):
        return None
    normalized = sorted({str(field).strip() for field in changed_fields if str(field).strip()})
    return normalized or None


def normalize_change_reason(reason: Any) -> str | None:
    if reason is None:
        return None
    text = str(reason).strip()
    return text or None


def capture_imprint_revision_state(imprint: Any | None) -> dict[str, Any] | None:
    if imprint is None:
        return None

    imprint_id = _get_value(imprint, "imprint_id")
    processor_id = _get_value(imprint, "processor_id")
    user_id = _get_value(imprint, "user_id")
    imprint_type = str(_get_value(imprint, "imprint_type", "") or "")
    metadata = sanitize_revision_metadata(_get_value(imprint, "imprint_metadata", {}) or {})

    path = _get_value(imprint, "path")
    if isinstance(path, str) and path.strip():
        resolved_path = path
    else:
        try:
            resolved_path = fallback_imprint_vfs_path(imprint)
        except Exception:
            resolved_path = None
        if not resolved_path and isinstance(metadata.get("path"), str):
            resolved_path = str(metadata.get("path"))

    kind = str(_get_value(imprint, "kind", "") or "").strip().lower()
    if not kind:
        kind = infer_kind_from_path(resolved_path, infer_kind_from_imprint_type(imprint_type))

    if isinstance(imprint, dict) and "is_dir" in imprint:
        is_dir = bool(imprint.get("is_dir"))
    else:
        try:
            is_dir = is_folder_imprint(imprint)
        except Exception:
            is_dir = bool(metadata.get("is_dir", False))

    content = _get_value(imprint, "content", None)
    if content is not None and not isinstance(content, str):
        content = str(content)

    state = {
        "imprint_id": str(imprint_id) if imprint_id is not None else None,
        "user_id": str(user_id) if user_id is not None else None,
        "processor_id": str(processor_id) if processor_id is not None else None,
        "path": str(resolved_path) if resolved_path else None,
        "kind": kind or None,
        "name": _jsonable(_get_value(imprint, "name", "")),
        "content": content,
        "context_projection": normalize_context_projection(_get_value(imprint, "context_projection", None), is_on=_get_value(imprint, "is_on", False)),
        "node_type": _jsonable(_get_value(imprint, "node_type", "")),
        "imprint_type": imprint_type,
        "embed_enabled": bool(_get_value(imprint, "embed_enabled", True)),
        "embed_inherited": bool(_get_value(imprint, "embed_inherited", True)),
        "is_dir": bool(is_dir),
        "imprint_metadata": metadata,
    }
    return _jsonable(state)


def legacy_corpus_canonical_json_dumps(value: Any) -> str:
    """Corpus revision hash input only (stored version hashes depend on it); new callers use core.common.canonical_json."""
    return json.dumps(_jsonable(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _encode_revision_hash_input(value: str) -> bytes:
    """Preserve every Python string code point in revision identities.

    Corpus mutation evidence must not silently drop lone surrogates: doing so
    would make distinct persisted inputs share one version/content hash.  The
    surrogatepass handler is deterministic and leaves ordinary UTF-8 unchanged.
    """

    return value.encode("utf-8", errors="surrogatepass")


def canonical_imprint_version(imprint_or_state: Any | None) -> str | None:
    state = imprint_or_state if isinstance(imprint_or_state, dict) else capture_imprint_revision_state(imprint_or_state)
    if not state or not state.get("imprint_id"):
        return None
    source = {key: state.get(key) for key in _VERSION_KEYS}
    digest = hashlib.sha256(_encode_revision_hash_input(legacy_corpus_canonical_json_dumps(source))).hexdigest()
    return digest[:_VERSION_LENGTH]


def content_sha256_from_state(state: dict[str, Any] | None) -> str | None:
    if state is None:
        return None
    content = state.get("content")
    if content is None:
        return None
    if not isinstance(content, str):
        content = str(content)
    return hashlib.sha256(_encode_revision_hash_input(content)).hexdigest()


def _diff_file_label(state: dict[str, Any] | None, null_label: str) -> str:
    if state is None:
        return null_label
    path = state.get("path")
    return str(path or null_label)


def build_unified_text_diff(
    before_text: str,
    after_text: str,
    *,
    fromfile: str,
    tofile: str,
) -> str | None:
    """Build a lossless unified diff, including standard missing-EOF-newline markers."""
    if before_text == after_text:
        return None

    sentinel = "\x00__KAIT_CORPUS_NO_EOF_NEWLINE__\x00"
    while sentinel in before_text or sentinel in after_text:
        sentinel += "_"

    def _prepared_lines(text: str) -> list[str]:
        lines = text.splitlines(keepends=True)
        if text and not text.endswith(("\n", "\r")):
            lines[-1] = f"{lines[-1]}{sentinel}\n"
        return lines

    patch = "".join(
        unified_diff(
            _prepared_lines(before_text),
            _prepared_lines(after_text),
            fromfile=fromfile,
            tofile=tofile,
            lineterm="\n",
        )
    )
    return patch.replace(
        f"{sentinel}\n",
        "\n\\ No newline at end of file\n",
    )


def build_unified_content_diff(
    before_state: dict[str, Any] | None,
    after_state: dict[str, Any] | None,
) -> str | None:
    before_content = "" if before_state is None else before_state.get("content")
    after_content = "" if after_state is None else after_state.get("content")
    before_text = before_content if isinstance(before_content, str) else ("" if before_content is None else str(before_content))
    after_text = after_content if isinstance(after_content, str) else ("" if after_content is None else str(after_content))
    return build_unified_text_diff(
        before_text,
        after_text,
        fromfile=_diff_file_label(before_state, "/dev/null"),
        tofile=_diff_file_label(after_state, "/dev/null"),
    )


def build_field_diff(
    before_state: dict[str, Any] | None,
    after_state: dict[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    diff: dict[str, dict[str, Any]] = {}
    for key in _FIELD_DIFF_KEYS:
        before_value = before_state.get(key) if before_state else None
        after_value = after_state.get(key) if after_state else None
        if before_value != after_value:
            diff[key] = {"before": _jsonable(before_value), "after": _jsonable(after_value)}
    return diff


def build_corpus_mutation_diff(
    *,
    operation: str,
    before_state: dict[str, Any] | None,
    after_state: dict[str, Any] | None,
    apply_status: str,
    source_surface: str,
    actor_id: Any | None,
    actor_type: str = "user",
    request_id: str | None = None,
    event_id: Any | None = None,
    bulk_operation_id: Any | None = None,
    parent_event_id: Any | None = None,
) -> dict[str, Any]:
    before_version = canonical_imprint_version(before_state)
    after_version = canonical_imprint_version(after_state)
    before_hash = content_sha256_from_state(before_state)
    after_hash = content_sha256_from_state(after_state)
    unified = build_unified_content_diff(before_state, after_state)
    fields = build_field_diff(before_state, after_state)

    imprint_id = (
        (after_state or {}).get("imprint_id")
        or (before_state or {}).get("imprint_id")
    )
    processor_id = (
        (after_state or {}).get("processor_id")
        or (before_state or {}).get("processor_id")
    )
    path = (after_state or {}).get("path") or (before_state or {}).get("path")

    envelope: dict[str, Any] = {
        "schema": MUTATION_DIFF_SCHEMA,
        "apply_status": apply_status,
        "event_id": str(event_id) if event_id is not None else None,
        "bulk_operation_id": str(bulk_operation_id) if bulk_operation_id is not None else None,
        "parent_event_id": str(parent_event_id) if parent_event_id is not None else None,
        "imprint_id": str(imprint_id) if imprint_id is not None else None,
        "processor_id": str(processor_id) if processor_id is not None else None,
        "path": str(path) if path is not None else None,
        "operation": str(operation),
        "before_version": before_version,
        "after_version": after_version,
        "version_alg": VERSION_ALGORITHM,
        "content": None,
        "fields": fields,
        "actor": {
            "actor_id": str(actor_id) if actor_id is not None else None,
            "actor_type": actor_type,
            "surface": source_surface,
            "request_id": request_id,
        },
    }
    if unified:
        envelope["content"] = {
            "format": "unified",
            "patch": unified,
            "truncated": False,
            "before_hash": before_hash,
            "after_hash": after_hash,
        }
    return {key: value for key, value in envelope.items() if value is not None}


async def append_corpus_revision_event(
    *,
    db: AsyncSession,
    user_id: Any,
    processor_id: Any,
    imprint_id: Any,
    operation: str,
    before_state: dict[str, Any] | None,
    after_state: dict[str, Any] | None,
    source_surface: str,
    actor_id: Any | None,
    actor_type: str = "user",
    request_id: str | None = None,
    correlation_id: Any | None = None,
    bulk_operation_id: Any | None = None,
    parent_event_id: Any | None = None,
    changed_fields: list[str] | None = None,
    change_reason: str | None = None,
) -> dict[str, Any]:
    before_version = canonical_imprint_version(before_state)
    after_version = canonical_imprint_version(after_state)
    before_hash = content_sha256_from_state(before_state)
    after_hash = content_sha256_from_state(after_state)
    unified = build_unified_content_diff(before_state, after_state)
    fields = build_field_diff(before_state, after_state)

    event = CorpusRevisionEvent(
        user_id=user_id,
        processor_id=processor_id,
        imprint_id=imprint_id,
        operation=str(operation),
        source_surface=str(source_surface),
        actor_id=actor_id,
        actor_type=str(actor_type),
        request_id=request_id,
        correlation_id=correlation_id,
        bulk_operation_id=bulk_operation_id,
        parent_event_id=parent_event_id,
        before_version=before_version,
        after_version=after_version,
        before_content_hash=before_hash,
        after_content_hash=after_hash,
        version_alg=VERSION_ALGORITHM,
        unified_diff=unified,
        field_diff=fields or None,
        changed_fields=normalize_changed_fields(changed_fields),
        change_reason=normalize_change_reason(change_reason),
    )
    db.add(event)
    await db.flush()
    await try_bump_corpus_content_revision(
        db,
        user_id=user_id,
        processor_id=processor_id,
        event_id=event.event_id,
        context="append_corpus_revision_event",
    )

    return build_corpus_mutation_diff(
        operation=operation,
        before_state=before_state,
        after_state=after_state,
        apply_status="applied",
        source_surface=source_surface,
        actor_id=actor_id,
        actor_type=actor_type,
        request_id=request_id,
        event_id=event.event_id,
        bulk_operation_id=bulk_operation_id,
        parent_event_id=parent_event_id,
    )
