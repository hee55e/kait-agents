"""Validate ``docs/metadata_registry.md`` against the message-metadata contract.

The registry promises that every key which can reach ``ChatMessage.metadata``
has an entry.  The expected key set is therefore read from the runtime owners
themselves (``metadata_persistence`` allowlist, runtime-only root keys, and the
turn-message duplicate keys), never from a hand-copied list, so composed sets
such as ``_SESSION_COMPACTION_PERSISTABLE_KEYS`` cannot silently escape the gate.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DOC_PATH = REPO_ROOT / "docs" / "metadata_registry.md"

if __package__ in (None, ""):
    # Executed as ``python kait_os_main/scripts/validate_metadata_registry_contract.py``.
    sys.path.insert(0, str(REPO_ROOT))

from kait_os_main.core.common.metadata_persistence import (  # noqa: E402
    TURN_MESSAGE_DUPLICATE_METADATA_KEYS,
    persistable_metadata_keys,
    runtime_only_root_keys,
)

# ``### `key```` optionally followed by a ``(key: CONSTANT_NAME)`` annotation.
DOC_HEADING_RE = re.compile(r"^### `([^`]+)`(?: \(key: `[^`]+`\))?$", re.MULTILINE)

# Request/runtime keys that reach the metadata path but are neither allowlisted
# nor runtime-only root keys, so no runtime constant can enumerate them.  Keys
# already derived from the runtime owners must not be repeated here.
SUPPLEMENTAL_TOP_LEVEL_KEYS: frozenset[str] = frozenset(
    {
        "annotations",
        "citations",
        "container",
        "context_management",
        "event_id",
        "generic_function_call_activity_observed",
        "generic_function_call_ids",
        "grounding_metadata",
        "history_message_order",
        "in_progress",
        "input_mode",
        "interaction_id",
        "last_error",
        "mcp_approval_requests",
        "modality",
        "native_tools",
        "original_format",
        "persistence_error_message",
        "persistence_error_type",
        "persistence_fallback",
        "persistence_stage",
        "processor_id",
        "processor_name",
        "reasoning",
        "response_status",
        "retry_provenance",
        "server_side_tool_calls",
        "server_side_tool_usage",
        "skill_invocation",
        "source",
        "step",
        "stop_reason",
        "stop_sequence",
        "stream_error",
        "stream_progress_already_persisted",
        "stream_progress_persistence_source",
        "streaming",
        "stt_language",
        "system_fingerprint",
        "terminal_persistence_drained",
        "url_context_metadata",
        "usage_details",
        "voice_mode",
        "xai_encrypted_reasoning",
    }
)

REQUIRED_NESTED_ENTRIES: frozenset[str] = frozenset(
    {
        "usage.input_tokens",
        "usage.output_tokens",
        "usage.total_tokens",
        "usage.cached_tokens",
        "usage.cache_creation_tokens",
        "usage.reasoning_tokens",
        "usage.tool_use_prompt_tokens",
        "token_usage.version",
        "token_usage.iteration",
        "token_usage.prompt",
        "token_usage.context",
        "token_usage.tools",
        "token_usage.totals",
        "token_usage.overflow_recovery_mode",
        "token_usage.iterations",
        "token_usage.totals.input_tokens",
        "token_usage.totals.output_tokens",
        "token_usage.totals.total_tokens",
        "token_usage.totals.cached_tokens",
        "token_usage.totals.cache_creation_tokens",
        "token_usage.totals.reasoning_tokens",
        "token_usage.totals.tool_use_prompt_tokens",
        "billing.version",
        "billing.scope",
        "billing.status",
        "billing.currency",
        "billing.cost_usd",
        "billing.display_cost_usd",
        "billing.model",
        "billing.provider",
        "billing.model_key",
        "billing.rate_card_version",
        "billing.rate_card_source",
        "billing.note",
        "billing.rate_card",
        "billing.components",
    }
)


@dataclass(frozen=True)
class RegistryGaps:
    missing_top_level: tuple[str, ...] = ()
    missing_nested: tuple[str, ...] = ()
    redundant_supplemental: tuple[str, ...] = ()
    documented_entry_count: int = 0
    expected_top_level_count: int = 0

    @property
    def ok(self) -> bool:
        return not (self.missing_top_level or self.missing_nested or self.redundant_supplemental)


def parse_documented_entries(text: str) -> frozenset[str]:
    return frozenset(DOC_HEADING_RE.findall(text))


def runtime_top_level_keys() -> frozenset[str]:
    """Top-level keys enumerated by the runtime owners (no hand-copied list)."""
    return persistable_metadata_keys() | runtime_only_root_keys() | TURN_MESSAGE_DUPLICATE_METADATA_KEYS


def expected_top_level_entries() -> frozenset[str]:
    return runtime_top_level_keys() | SUPPLEMENTAL_TOP_LEVEL_KEYS


def find_registry_gaps(doc_text: str | None = None) -> RegistryGaps:
    text = DOC_PATH.read_text(encoding="utf-8") if doc_text is None else doc_text
    documented = parse_documented_entries(text)
    runtime_keys = runtime_top_level_keys()
    expected = runtime_keys | SUPPLEMENTAL_TOP_LEVEL_KEYS
    return RegistryGaps(
        missing_top_level=tuple(sorted(expected - documented)),
        missing_nested=tuple(sorted(REQUIRED_NESTED_ENTRIES - documented)),
        redundant_supplemental=tuple(sorted(SUPPLEMENTAL_TOP_LEVEL_KEYS & runtime_keys)),
        documented_entry_count=len(documented),
        expected_top_level_count=len(expected),
    )


def main() -> int:
    gaps = find_registry_gaps()
    if not gaps.ok:
        print("Metadata registry contract mismatch detected.")
        if gaps.missing_top_level:
            print("Missing top-level entries:")
            for entry in gaps.missing_top_level:
                print(f"  - {entry}")
        if gaps.missing_nested:
            print("Missing nested entries:")
            for entry in gaps.missing_nested:
                print(f"  - {entry}")
        if gaps.redundant_supplemental:
            print("Supplemental keys already enumerated by runtime owners (remove them):")
            for entry in gaps.redundant_supplemental:
                print(f"  - {entry}")
        return 1

    print("Metadata registry contract OK.")
    print(f"Top-level entries covered: {gaps.expected_top_level_count}")
    print(f"Nested entries covered: {len(REQUIRED_NESTED_ENTRIES)}")
    print(f"Total documented headings: {gaps.documented_entry_count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
