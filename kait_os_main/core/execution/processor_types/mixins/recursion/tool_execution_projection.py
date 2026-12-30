"""Projection helpers for tool execution events.

Keeps live/SSE/current-turn projection separate from model-visible tool-result
message rendering so handler state mutation does not own presentation policy.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from kait_os_main.core.common.payload_sanitizer import (
    payload_requires_sanitization,
    sanitize_multimodal_payload,
)
from kait_os_main.core.common.tool_result_normalizer import (
    normalize_tool_result_value,
    project_tool_result_for_model_message,
    project_tool_result_for_summary,
)
from kait_os_main.core.common.tool_result_presentation import (
    TOOL_RESULT_FORMAT_COMPACT_CARD,
    TOOL_RESULT_FORMAT_DEBUG_JSON,
    literal_value_preserve_paths,
    prune_null_values,
    render_compact_tool_result_card,
    resolve_tool_result_projection_format,
)
from kait_os_main.core.common.tool_result_summary import truncate_tool_result_text_for_model_context

def _preview_text(value: str, *, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(value) <= max_chars:
        return value
    return truncate_tool_result_text_for_model_context(value, max_chars=max_chars)

# Model-history/state summary budget only. The canonical tool result object is
# preserved separately; this prevents recursion status/log fields from becoming
# unbounded while avoiding a second result owner.
_TOOL_RESULT_SUMMARY_MAX_LEN = 8000

# Live SSE/current-turn segment projection budget. Full tool result truth remains
# in tool result owners; live projections are bounded to avoid frontend/transport
# backpressure from base64/data-url or huge textual payloads.
_TOOL_LIVE_PROJECTION_TEXT_MAX_LEN = 4000
_AI_NETWORK_FULL_RESULT_ACTIONS = frozenset({"fetch_result"})



def _looks_like_content_part_projection(value: Any) -> bool:
    if isinstance(value, dict):
        part_type = str(value.get("type") or "").strip()
        return bool(part_type)
    if isinstance(value, list):
        return any(_looks_like_content_part_projection(item) for item in value)
    return False


def _normalize_tool_action_from_event(event_data: Mapping[str, Any]) -> str:
    raw_args = event_data.get("tool_args") or event_data.get("arguments")
    if isinstance(raw_args, Mapping):
        return str(raw_args.get("action") or raw_args.get("mode") or "").strip().lower()
    return ""


def _is_ai_network_full_result_event(event_data: Mapping[str, Any]) -> bool:
    tool_name = str(event_data.get("tool_name") or event_data.get("name") or "").strip().lower()
    if tool_name != "ai_network":
        return False
    return _normalize_tool_action_from_event(event_data) in _AI_NETWORK_FULL_RESULT_ACTIONS

_FILESYSTEM_READ_TOOL_NAMES = frozenset({"read_file", "file_ops.read", "file_ops_read"})
_FILE_OPS_READ_ACTIONS = frozenset({"read", "head", "tail", "range", "page", "preview", "full"})


JSONFastPathValue = str | int | float | bool | list["JSONFastPathValue"] | dict[str, "JSONFastPathValue"]

_FAST_PROJECTION_MAX_TEXT_LEN = 512
_FAST_PROJECTION_MAX_DEPTH = 6
_FAST_PROJECTION_MAX_ITEMS = 128
_FAST_PROJECTION_DENY_KEYS = frozenset(
    {
        "_t",
        "_meta",
        "_ui_meta",
        "logs_meta",
        "tool_result_budget",
        "meta",
        "metadata",
        "duration_ms",
        "limits",
        "trace",
        "trace_id",
        "view",
        "content",
        "final_output",
        "output",
        "result",
        "screenshot",
        "output_segments",
        "segments",
        "error",
        "error_code",
        "error_message",
        "error_detail",
        "error_details",
        "hint",
        "retryable",
        "retriable",
        "retry_after_ms",
        # Delegation-internal keys: their presence forces the full projection path so
        # _strip_model_internal_orchestration_metadata runs (see that helper).
        "input_receipt",
        "evidence_cohort",
        "wake_registered",
        "wait_observation",
    }
)
_FAST_PROJECTION_HINT_KEY_PARTS = frozenset(
    {
        "base64",
        "b64",
        "blob",
        "binary",
        "bytes",
        "data",
        "file",
        "image",
        "inline_data",
        "media",
        "mime",
        "raw",
        "screenshot",
        "uri",
        "url",
    }
)
_FAST_PROJECTION_SENSITIVE_KEY_PARTS = (
    "authorization",
    "api_key",
    "api-key",
    "apikey",
    "access_token",
    "refresh_token",
    "id_token",
    "auth_token",
    "client_secret",
    "password",
    "passwd",
    "secret",
    "credential",
    "cookie",
    "set-cookie",
)
_FAST_PROJECTION_SENSITIVE_TEXT_MARKERS = (
    "authorization",
    "bearer ",
    "api_key",
    "api-key",
    "access_token",
    "refresh_token",
    "id_token",
    "auth_token",
    "client_secret",
    "password",
    "passwd",
    "secret",
    "credential",
    "cookie",
    "set-cookie",
    "sk-",
    "AIza",
)


@lru_cache(maxsize=4096)
def _fast_projection_key_is_safe(key: str) -> bool:
    normalized = key.strip()
    if not normalized:
        return False
    lowered = normalized.lower()
    if lowered in _FAST_PROJECTION_DENY_KEYS:
        return False
    if any(part in lowered for part in _FAST_PROJECTION_HINT_KEY_PARTS):
        return False
    if any(part in lowered for part in _FAST_PROJECTION_SENSITIVE_KEY_PARTS):
        return False
    return len(normalized) <= 128 and normalized.isprintable()


@lru_cache(maxsize=8192)
def _fast_projection_text_is_safe(text: str) -> bool:
    if len(text) > _FAST_PROJECTION_MAX_TEXT_LEN:
        return False
    if not text.isprintable():
        return False
    if "data:" in text and ";base64," in text:
        return False
    lowered = text.lower()
    if any(marker != "AIza" and marker in lowered for marker in _FAST_PROJECTION_SENSITIVE_TEXT_MARKERS):
        return False
    return "AIza" not in text


def _is_fast_projection_safe(candidate: JSONFastPathValue | None, *, depth: int = 0) -> bool:
    """Return true for small JSON-native payloads that projection cannot alter.

    The hot recursion path may receive thousands of tiny tool-result envelopes.
    Full public-projection traversal is still required for diagnostic envelopes,
    raw media, nullable fields, embedded content owners, and credential-like
    payloads. This conservative fast path only accepts small plain JSON values
    whose structure cannot trigger pruning, materialization, or redaction.
    """
    if candidate is None or depth > _FAST_PROJECTION_MAX_DEPTH:
        return False
    if isinstance(candidate, bool | int | float):
        return True
    if isinstance(candidate, str):
        return _fast_projection_text_is_safe(candidate)
    if isinstance(candidate, list):
        if len(candidate) > _FAST_PROJECTION_MAX_ITEMS:
            return False
        return all(_is_fast_projection_safe(item, depth=depth + 1) for item in candidate)
    if isinstance(candidate, dict):
        if len(candidate) > _FAST_PROJECTION_MAX_ITEMS:
            return False
        for key, item in candidate.items():
            if not isinstance(key, str) or not _fast_projection_key_is_safe(key):
                return False
            if not _is_fast_projection_safe(item, depth=depth + 1):
                return False
        return True
    return False

def _project_tool_specific_public_result(event_data: dict[str, Any], result: Any) -> Any:
    """Delegate tool-specific immediate public result semantics to the tool owner.

    Keep the generic hot path import-free. Today only ai_network notify/delegate
    needs a specialized live projection; importing that owner for every small
    unrelated tool result turns large batches into import/dispatcher work.
    """

    if not isinstance(event_data, dict):
        return result
    tool_name = str(event_data.get("tool_name") or "").strip().lower()
    if "ai_network" not in tool_name and "delegate" not in tool_name and "network" not in tool_name:
        return result

    global _PROJECT_AI_NETWORK_IMPORT_ATTEMPTED, _PROJECT_AI_NETWORK_LIVE_TOOL_RESULT
    if not _PROJECT_AI_NETWORK_IMPORT_ATTEMPTED:
        _PROJECT_AI_NETWORK_IMPORT_ATTEMPTED = True
        try:
            from kait_os_main.tools.handlers.agent.network_projection import project_ai_network_live_tool_result

            _PROJECT_AI_NETWORK_LIVE_TOOL_RESULT = project_ai_network_live_tool_result
        except Exception:
            # Tool-result finalization must stay fail-open for unrelated tools and
            # import recovery paths; the canonical owner applies when importable.
            _PROJECT_AI_NETWORK_LIVE_TOOL_RESULT = None

    if _PROJECT_AI_NETWORK_LIVE_TOOL_RESULT is None:
        return result
    return _PROJECT_AI_NETWORK_LIVE_TOOL_RESULT(
        tool_name=event_data.get("tool_name"),
        tool_args=event_data.get("tool_args"),
        result=result,
    )

_PROJECT_AI_NETWORK_LIVE_TOOL_RESULT = None
_PROJECT_AI_NETWORK_IMPORT_ATTEMPTED = False


def _project_tool_specific_public_result_cached(event_data: dict[str, Any], result: Any) -> Any:
    """Compatibility wrapper for the cached tool-specific public projection."""

    return _project_tool_specific_public_result(event_data, result)



def _result_has_direct_canonical_file_diff(result: Any) -> bool:
    """O(1) check for a canonical filesystem mutation diff at result['data']['file_diff'].

    Mirrors contracts.presentation._direct_canonical_file_diff so the model-only
    receipt projection can be gated on the PRESENCE of the canonical file_diff
    (which every filesystem mutation tool emits) instead of a hardcoded tool-name
    allowlist. This keeps the import-bearing projection off the hot path for
    non-mutation tool results while covering the granular write_file/edit_file/
    bulk_edit_files/patch_tx/move_file/copy_file tools, not only the file_ops union.
    """
    if not isinstance(result, Mapping):
        return False
    data = result.get("data")
    if not isinstance(data, Mapping):
        return False
    file_diff = data.get("file_diff")
    return isinstance(file_diff, Mapping) and file_diff.get("type") == "file_diff"


def _project_tool_specific_model_result(
    result: Any,
    *,
    tool_name: Any = None,
    tool_args: Any = None,
) -> Any:
    """Apply model-only semantic projection without altering live result truth.

    ``tool_name`` selects projections whose semantics are tool-owned, such as ASK's
    removal of its derived ``by_header`` alias. Filesystem diff compaction remains
    shape-gated rather than name-gated: it must fire for the ``file_ops`` union and
    granular native mutation tools alike. Gating that branch on the tool name would
    let a native ``write_file`` echo the entire new file body back into model context.
    """

    normalized_tool_name = str(tool_name or "").strip().lower()
    if normalized_tool_name in {
        "shell",
        "shell.run",
        "shell.run_and_wait",
        "shell.status",
        "shell.logs",
        "shell.input",
        "shell.kill",
        "run_command",
        "run_and_wait",
        "command_status",
        "read_terminal",
        "send_command_input",
    }:
        try:
            from kait_os_main.tools.handlers.terminal.shell_public_projection import project_shell_public_result

            return project_shell_public_result(
                tool_name=tool_name,
                tool_args=tool_args,
                result=result,
            )
        except Exception:
            return result

    if normalized_tool_name == "ask":
        try:
            from kait_os_main.tools.handlers.ask.projection import (
                project_ask_result_for_model,
            )

            return project_ask_result_for_model(result, tool_name=tool_name)
        except Exception:
            # ASK raw/live/storage compatibility stays authoritative if the
            # optional model-only projector cannot load.
            return result

    if _result_has_direct_canonical_file_diff(result):
        try:
            from kait_os_main.tools.handlers.filesystem.contracts import (
                project_filesystem_mutation_result_for_model,
            )

            return project_filesystem_mutation_result_for_model(result)
        except Exception:
            # Model projection must remain fail-open; live/segment truth is owned by
            # the unmodified event result regardless of this optional compaction.
            return result

    # Corpus mutation results carry a Studio/ledger-owned unified patch; the model
    # does not need the full patch it just authored, so bound it for the model only.
    if _result_carries_corpus_mutation_diff(result):
        try:
            from kait_os_main.core.corpus.model_projection import (
                project_corpus_mutation_result_for_model,
            )

            return project_corpus_mutation_result_for_model(result)
        except Exception:
            return result

    # invoke_skill / delegation results carry KAIT-internal orchestration metadata
    # (input-injection directives, wake/receipt bookkeeping, worker-wait telemetry)
    # needed by the recursion/compaction seam and persisted raw, but never useful to
    # the model. Strip those from the MODEL-facing copy only; persistence is untouched.
    projected = _strip_model_internal_orchestration_metadata(result)
    if projected is not result:
        return projected

    return result


# KAIT-internal orchestration directives set on a tool result's `metadata` (e.g. by
# invoke_skill). They drive compaction/visibility/input-injection and are read from
# the persisted entry metadata, never from the model-facing tool message.
_MODEL_INTERNAL_METADATA_DIRECTIVE_KEYS = frozenset(
    {
        "skill_invocation",
        "is_meta",
        "visibility",
        "user_visible_projection",
        "input_injection_owner",
        "exclude_from_compaction_original_user_prompt",
        "canonical_turn_transcript_hint",
    }
)

# Undeclared handler-internal top-level keys on delegation results (delegate_task /
# fetch_delegation_result) that are not in the tools' declared outputs schema.
_MODEL_INTERNAL_DELEGATION_RESULT_KEYS = frozenset(
    {
        "wait_observation",
        "wake_registered",
        "evidence_cohort",
        "input_receipt",
        "next_step",
    }
)
# Delegation-specific markers. The generic keys above (next_step/wait_observation)
# are only stripped when one of these proves the result is a delegation envelope, so
# an unrelated tool that legitimately returns a `next_step` hint is never touched.
_DELEGATION_RESULT_SIGNATURE_KEYS = frozenset({"input_receipt", "evidence_cohort", "wake_registered"})
# Injection/skill directive markers gating the metadata strip below.
_SKILL_DIRECTIVE_SIGNATURE_KEYS = frozenset(
    {"skill_invocation", "input_injection_owner", "canonical_turn_transcript_hint"}
)


def _strip_model_internal_orchestration_metadata(result: Any) -> Any:
    """Return a copy of ``result`` with model-internal orchestration keys removed.

    Returns the input unchanged (same object) when there is nothing to strip, so the
    caller can cheaply detect a no-op. Only the model-facing projection uses this; the
    live/persisted result keeps every key for the recursion/compaction/Studio owners.
    """
    if not isinstance(result, Mapping):
        return result

    changed = False
    projected = dict(result)

    metadata = projected.get("metadata")
    if (
        isinstance(metadata, Mapping)
        and any(key in metadata for key in _SKILL_DIRECTIVE_SIGNATURE_KEYS)
    ):
        pruned_metadata = {
            key: value
            for key, value in metadata.items()
            if key not in _MODEL_INTERNAL_METADATA_DIRECTIVE_KEYS
        }
        if pruned_metadata != dict(metadata):
            if pruned_metadata:
                projected["metadata"] = pruned_metadata
            else:
                projected.pop("metadata", None)
            changed = True

    if any(key in projected for key in _DELEGATION_RESULT_SIGNATURE_KEYS):
        for key in _MODEL_INTERNAL_DELEGATION_RESULT_KEYS:
            if key in projected:
                projected.pop(key, None)
                changed = True

    return projected if changed else result


def _result_carries_corpus_mutation_diff(result: Any) -> bool:
    """Cheap check for a corpus mutation diff at result['mutation_diff'] or receipt.

    Avoids the import-bearing corpus projection on the hot path for non-corpus
    results while covering the discrete corpus_write/corpus_edit/corpus_move tools.
    """
    if not isinstance(result, Mapping):
        return False
    candidates = [result.get("mutation_diff")]
    receipt = result.get("receipt")
    if isinstance(receipt, Mapping):
        candidates.append(receipt.get("mutation_diff"))
    for candidate in candidates:
        if isinstance(candidate, Mapping):
            if candidate.get("schema") == "kait.corpus.mutation_diff.v1":
                return True
            content = candidate.get("content")
            if isinstance(content, Mapping) and isinstance(content.get("patch"), str):
                return True
    return False



def _looks_like_filesystem_read_payload(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    if isinstance(value.get("data"), Mapping) and _looks_like_filesystem_read_payload(value.get("data")):
        return True
    if "path" not in value or not isinstance(value.get("content"), str):
        return False
    return "total_lines" in value or value.get("binary") is True or value.get("encoding") is not None


def _shell_action_from_event(event_data: Mapping[str, Any]) -> str:
    tool_name = str(event_data.get("tool_name") or "").strip().lower()
    tool_args = event_data.get("tool_args")
    result = event_data.get("result")
    action = ""
    if isinstance(tool_args, Mapping):
        action = str(tool_args.get("action") or "").strip().lower()
    if action:
        return action
    if tool_name in {"shell.run", "run_command"}:
        return "run"
    if tool_name in {"shell.run_and_wait", "run_and_wait"}:
        return "run_and_wait"
    if tool_name in {"shell.status", "command_status"}:
        return "status"
    if isinstance(result, Mapping):
        return str(result.get("action") or "").strip().lower()
    return ""


def _has_shell_output_text_result_event(event_data: Mapping[str, Any]) -> bool:
    tool_name = str(event_data.get("tool_name") or "").strip().lower()
    if tool_name not in {
        "shell",
        "shell.run",
        "shell.run_and_wait",
        "shell.status",
        "shell.logs",
        "run_command",
        "run_and_wait",
        "command_status",
        "read_terminal",
    }:
        return False
    result = event_data.get("result")
    if not isinstance(result, Mapping):
        return False
    text_keys = {"stdout", "stderr", "stdout_tail", "stderr_tail"}
    return any(isinstance(result.get(key), str) for key in text_keys)


def _is_shell_text_result_event(event_data: Mapping[str, Any]) -> bool:
    tool_name = str(event_data.get("tool_name") or "").strip().lower()
    if tool_name not in {"shell", "shell.run", "shell.run_and_wait", "run_command", "run_and_wait"}:
        return False
    action = _shell_action_from_event(event_data)
    if action in {"status", "logs"}:
        return False
    result = event_data.get("result")
    if not isinstance(result, Mapping):
        return False
    text_keys = {"stdout", "stderr", "stdout_tail", "stderr_tail"}
    return any(isinstance(result.get(key), str) for key in text_keys)


def _is_filesystem_read_result_event(event_data: Mapping[str, Any]) -> bool:
    tool_name = str(event_data.get("tool_name") or "").strip().lower()
    tool_args = event_data.get("tool_args")
    action = ""
    if isinstance(tool_args, Mapping):
        action = str(tool_args.get("action") or tool_args.get("mode") or "").strip().lower()

    is_read_tool = tool_name in _FILESYSTEM_READ_TOOL_NAMES or (
        tool_name == "file_ops" and action in _FILE_OPS_READ_ACTIONS
    )
    if not is_read_tool:
        return False
    return _looks_like_filesystem_read_payload(event_data.get("result")) or _looks_like_filesystem_read_payload(
        event_data.get("output")
    )


def _contains_file_diff(value: Any, *, depth: int = 0) -> bool:
    if depth > 8:
        return False
    if isinstance(value, Mapping):
        if value.get("type") == "file_diff":
            return True
        return any(
            _contains_file_diff(item, depth=depth + 1)
            for item in value.values()
            if isinstance(item, (Mapping, list, tuple))
        )
    if isinstance(value, (list, tuple)):
        return any(_contains_file_diff(item, depth=depth + 1) for item in value)
    return False


def _has_file_diff_result_event(event_data: Mapping[str, Any]) -> bool:
    """Return true only when the backend emitted the canonical typed diff."""
    return _contains_file_diff(event_data.get("result") or event_data.get("output"))


def _live_projection_max_text_len_for_event(event_data: Mapping[str, Any], *, default: int | None) -> int | None:
    # Filesystem read already has a bounded output contract (`max_output_chars`,
    # `content_omitted`, `content_preview`). Applying the generic 4k live text
    # sanitizer on top makes current-turn Studio results look like the tool
    # silently lost source text. Keep binary/data-url/base64 guards active via
    # sanitizer preflight, but do not truncate ordinary read content by length.
    if _is_filesystem_read_result_event(event_data):
        return None
    if _has_file_diff_result_event(event_data):
        # The typed result owns the canonical before/after evidence. Preserve it
        # losslessly; Studio virtualizes rendering instead of altering protocol data.
        return None
    if _is_shell_text_result_event(event_data):
        return None
    if _is_ai_network_full_result_event(event_data):
        # fetch_result is an explicit answer-recovery surface.  It may legitimately
        # carry a long worker answer, and Studio already has an action-specific
        # preview contract for omitted markers.  Do not turn the fetched answer
        # into a live-projection preview; provider/context budgets remain separate.
        return None
    return default


# Tool CALL/ERROR/client events carry the model's issued tool_args. Filesystem
# mutation tools legitimately issue large text arguments (write content, edit
# strings, patch diffs); applying the generic 4000-char MIDDLE-omission marker to
# those splices a bogus "...N chars omitted..." line into structured source the
# model actually wrote, so the persisted/live Studio tool-CALL segment stops being
# a faithful record. For mutation calls we keep base64/data-url/blob masking
# (transport safety) but lift the length truncation of the args, mirroring how the
# RESULT path already keeps the canonical file_diff lossless. Non-mutation calls
# are unchanged.
_FS_MUTATION_CALL_TOOL_NAMES = frozenset(
    {
        "file_ops",
        "write_file",
        "edit_file",
        "bulk_edit_files",
        "patch_tx",
        "create_directory",
        "move_file",
        "copy_file",
    }
)


def _event_is_fs_mutation_call(event_data: Any) -> bool:
    if not isinstance(event_data, Mapping):
        return False
    tool_name = str(event_data.get("tool_name") or event_data.get("name") or "").strip().lower()
    return tool_name in _FS_MUTATION_CALL_TOOL_NAMES


def _live_call_sanitize_kwargs(event_data: Any) -> dict[str, Any]:
    if _event_is_fs_mutation_call(event_data):
        return {
            "max_text_len": None,
            "preserve_semantic_text": True,
            "preserve_diff_fields": True,
        }
    return {"max_text_len": _TOOL_LIVE_PROJECTION_TEXT_MAX_LEN}


def sanitize_live_tool_call_event_data(event_data: Any) -> Any:
    """Sanitize a live tool CALL/ERROR/client event for Studio segments.

    Preserves structured mutation arguments faithfully (no mid-content omission
    marker) while keeping base64/data-url/blob masking for transport safety. A
    non-mutation event is sanitized exactly as before (4000-char bound, no preserve
    flags) so this only changes the filesystem mutation call path.
    """
    return sanitize_multimodal_payload(event_data, **_live_call_sanitize_kwargs(event_data))


def sanitize_live_tool_call_args(tool_args: Any, *, event_data: Any) -> Any:
    """Sanitize only the ``tool_args`` of a live call event, mutation-aware.

    ``event_data`` supplies the tool identity used to decide whether the args are a
    faithful-preserve mutation payload.
    """
    return sanitize_multimodal_payload(tool_args, **_live_call_sanitize_kwargs(event_data))


def _build_live_projection_tool_event_data(
    event_data: dict[str, Any],
    *,
    max_text_len: int = _TOOL_LIVE_PROJECTION_TEXT_MAX_LEN,
    already_live_safe: bool = False,
) -> dict[str, Any]:
    """Return a stream/segment-safe preview while preserving source event data.

    Full tool result content remains available to model-history/tool-log owners.
    Live SSE and current-turn segment projections must not carry raw base64,
    data URLs, or arbitrarily large text because those payloads can create
    transport/frontend backpressure and opaque response cutoffs.
    """
    if not isinstance(event_data, dict):
        return event_data

    projected_event_data = event_data if already_live_safe else _project_live_tool_result_event_data(event_data)
    effective_max_text_len = _live_projection_max_text_len_for_event(
        event_data,
        default=max_text_len,
    )

    # artifact_data is the executable frontend payload, not a display preview.
    # The app registry/result owner already separates model-facing compact fields
    # from this source. Running generic live text truncation over artifact_data
    # corrupts HTML/React source by inserting an omitted-chars marker into code.
    artifact_data = projected_event_data.get("artifact_data")
    if isinstance(artifact_data, Mapping):
        sanitization_source = {
            key: value
            for key, value in projected_event_data.items()
            if key != "artifact_data"
        }
    else:
        sanitization_source = projected_event_data

    if not payload_requires_sanitization(sanitization_source, max_text_len=effective_max_text_len):
        return projected_event_data

    sanitized = sanitize_multimodal_payload(
        sanitization_source,
        max_text_len=effective_max_text_len,
        preserve_semantic_text=_has_shell_output_text_result_event(event_data),
        preserve_diff_fields=_has_file_diff_result_event(event_data),
    )
    if not isinstance(sanitized, dict):
        return projected_event_data
    if sanitized == sanitization_source:
        return projected_event_data

    projected = dict(sanitized)
    if isinstance(artifact_data, Mapping):
        projected["artifact_data"] = artifact_data
    projected.setdefault(
        "stream_projection_full_result_ssot",
        "tool_message_history",
    )
    projected.setdefault("stream_payload_sanitized", True)
    projected.setdefault(
        "stream_payload_policy",
        {
            "mode": "live_projection_preview",
            "max_text_len": effective_max_text_len,
            "source_truth": "canonical_tool_result_owner_may_preserve_budgeted_result_not_live_projection",
        },
    )
    return projected




def _project_fast_live_value(value: Any) -> Any:
    """Return a live-safe fast-path value without model compact-card coercion.

    Compact-card rendering belongs only to model-visible tool_result message
    content. Live SSE/current-turn segments must keep structured result payloads
    separate so collapsed tool-call cards do not receive model card text.
    """
    if _looks_like_content_part_projection(value):
        return project_tool_result_for_model_message(value)
    return value


def _project_live_tool_result_event_data(event_data: dict[str, Any]) -> dict[str, Any]:
    if _has_shell_output_text_result_event(event_data):
        # Shell stdout/stderr fields are already tool-owned text evidence. Keep
        # them structured, but remove duplicate public outcome aliases before
        # live/SSE projection. Action-specific cap rules are applied by the later
        # sanitizer, and preserve_semantic_text prevents plain stdout from being
        # misclassified as a raw base64 blob.
        result = event_data.get("result")
        try:
            from kait_os_main.tools.handlers.terminal.shell_public_projection import project_shell_public_result

            projected_result = project_shell_public_result(
                tool_name=event_data.get("tool_name"),
                tool_args=event_data.get("tool_args"),
                result=result,
            )
        except Exception:
            return event_data
        if projected_result == result:
            return event_data
        projected_event = dict(event_data)
        projected_event["result"] = projected_result
        return projected_event
    if _is_filesystem_read_result_event(event_data):
        # Filesystem read is already projected by the filesystem handler's
        # explicit output-cap contract. Keep the live/current-turn segment as
        # structured read data instead of replacing it with the compact-card
        # model message string; otherwise collapsed Studio cards can display the
        # entire file body as if it were call metadata.
        return event_data
    if _has_file_diff_result_event(event_data):
        # Typed file_diff is the only Diff Review routing/evidence owner. Keep the
        # structured result intact instead of projecting it to generic card text.
        return event_data

    projected: dict[str, Any] | None = None
    for key in ("result", "output", "content"):
        if key not in event_data:
            continue
        source_value = event_data.get(key)
        if _is_fast_projection_safe(source_value):
            projected_value = _project_fast_live_value(source_value)
        elif _looks_like_content_part_projection(source_value):
            projected_value = project_tool_result_for_model_message(source_value)
        elif isinstance(source_value, Mapping) and _looks_like_content_part_projection(source_value.get("content")):
            projected_value = project_tool_result_for_model_message(source_value)
        else:
            tool_specific_value = _project_tool_specific_public_result(event_data, source_value)
            summary_value = project_tool_result_for_summary(tool_specific_value)
            projected_value = prune_null_values(summary_value, preserve_paths=literal_value_preserve_paths(summary_value))
        if projected_value == source_value:
            continue
        if projected is None:
            projected = dict(event_data)
        projected[key] = projected_value
    return projected if projected is not None else event_data

def _overlay_tool_event_status_for_compact_card(
    model_message_content: Any,
    event_data: Mapping[str, Any] | None,
) -> Any:
    """Carry execution status into compact cards without mutating raw result truth."""

    if not isinstance(event_data, Mapping):
        return model_message_content
    status = event_data.get("status")
    interrupted = event_data.get("interrupted")
    interrupted_reason = event_data.get("interrupted_reason")
    if status in (None, "") and interrupted is not True and interrupted_reason in (None, ""):
        return model_message_content

    overlay: dict[str, Any] = {}
    if status not in (None, ""):
        overlay["status"] = status
    elif interrupted is True:
        overlay["status"] = "interrupted"
    if interrupted is True:
        overlay["interrupted"] = True
    if interrupted_reason not in (None, ""):
        overlay["interrupted_reason"] = interrupted_reason

    if isinstance(model_message_content, Mapping):
        merged = dict(model_message_content)
        for key, value in overlay.items():
            merged.setdefault(key, value)
        return merged
    if isinstance(model_message_content, str):
        return {**overlay, "summary": model_message_content}
    return model_message_content


def _project_result_summary_and_message_content(
    tool_result_content: Any,
    *,
    config: Any = None,
    tool_name: Any = None,
    tool_args: Any = None,
    is_error: bool = False,
    event_data: Mapping[str, Any] | None = None,
) -> tuple[Any, Any]:
    projection_format = resolve_tool_result_projection_format(config, tool_name=tool_name)
    normalized_tool_name = str(tool_name or "").strip().lower()
    model_projection_source = (
        tool_result_content
        if projection_format == TOOL_RESULT_FORMAT_DEBUG_JSON and normalized_tool_name != "ask"
        else _project_tool_specific_model_result(
            tool_result_content,
            tool_name=tool_name,
            tool_args=tool_args,
        )
    )
    # Apply tool-owned model semantics before the generic fast path. Small ASK
    # results are fast-path eligible, but their derived by_header alias must be
    # removed before either structured history or compact-card rendering.
    if _is_fast_projection_safe(model_projection_source):
        if projection_format == TOOL_RESULT_FORMAT_COMPACT_CARD:
            if isinstance(model_projection_source, Mapping) and not event_data:
                return model_projection_source, model_projection_source
            return model_projection_source, render_compact_tool_result_card(
                _overlay_tool_event_status_for_compact_card(model_projection_source, event_data),
                tool_name=tool_name,
                tool_args=tool_args,
                is_error=is_error,
            )
        if projection_format != TOOL_RESULT_FORMAT_DEBUG_JSON:
            return model_projection_source, model_projection_source
    summary_content = project_tool_result_for_summary(model_projection_source)
    if projection_format == TOOL_RESULT_FORMAT_DEBUG_JSON:
        return summary_content, normalize_tool_result_value(model_projection_source)

    model_message_content = project_tool_result_for_model_message(model_projection_source)
    if projection_format == TOOL_RESULT_FORMAT_COMPACT_CARD:
        compact_card_source = (
            model_message_content
            if _looks_like_content_part_projection(model_message_content)
            else model_projection_source
        )
        message_content = render_compact_tool_result_card(
            _overlay_tool_event_status_for_compact_card(compact_card_source, event_data),
            tool_name=tool_name,
            tool_args=tool_args,
            is_error=is_error,
        )
    else:
        message_content = prune_null_values(
            model_message_content,
            preserve_paths=literal_value_preserve_paths(model_message_content),
        )
    return summary_content, message_content


def _project_result_message_content(
    tool_result_content: Any,
    *,
    config: Any = None,
    tool_name: Any = None,
    tool_args: Any = None,
    is_error: bool = False,
) -> Any:
    return _project_result_summary_and_message_content(
        tool_result_content,
        config=config,
        tool_name=tool_name,
        tool_args=tool_args,
        is_error=is_error,
    )[1]


__all__ = [
    "_TOOL_RESULT_SUMMARY_MAX_LEN",
    "_TOOL_LIVE_PROJECTION_TEXT_MAX_LEN",
    "_preview_text",
    "sanitize_live_tool_call_event_data",
    "sanitize_live_tool_call_args",
    "_build_live_projection_tool_event_data",
    "_project_result_summary_and_message_content",
    "_project_result_message_content",
    "_project_tool_specific_model_result",
    "_project_tool_specific_public_result",
]
