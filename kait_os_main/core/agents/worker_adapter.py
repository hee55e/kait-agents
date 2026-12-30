"""Trusted local worker adapter.

Applies a ``SubagentWorkerContract`` to the *invocation-local* processor copy
that the LLM execution flow already creates before provider construction
(``_prepare_llm_setup``). The persisted ``ProcessorUnit`` row is never touched:
every override lives on the copy for the lifetime of one execution.

What is overridden, and why each is safe:

    system_prompt        the definition body replaces ``config.system_prompt``;
                         the context builder's system prompt filter also reads the
                         contract directly so the swap survives both paths.
    allowed_tools/tools  narrowed to the contract allow-list. Narrowing only
                         removes; the allow-list was computed at spawn as a subset
                         of the parent's effective tools.
    skills/agents        the Skill surface is closed for a worker (no skill
                         expansion leak); the subagent surface stays open only
                         while nesting depth allows and the tool is admitted.
    model/effort         invocation-local LLM hints honoured by the factory.
    max_iterations       capped by ``max_turns`` (never raised).
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from kait_os_main.core.agents.worker_contract import (
    SUBAGENT_TOOL_NAME,
    SubagentWorkerContract,
    extract_worker_contract_from_pipeline_state,
)
from kait_os_main.core.execution.tool_exposure_narrowing import SERVER_OWNED_TOOL_NARROWING_KEY
from kait_os_main.tools.allowed_tools import normalize_allowed_tool_names

def resolve_worker_effort(value: str | int | None) -> str | int | None:
    """Pass the requested effort through verbatim.

    The provider factory / reasoning config owner validates effort tokens for
    the concrete model. Downshifting here (e.g. xhigh -> high) would silently
    run a weaker configuration than the definition asked for; an unsupported
    token must surface as the provider's own rejection instead.
    """
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    return text or None


# Provider-native tool routes and the processor config keys that enable them
# (owners: core/llm_direct/providers/*/modules/config_tools.py). A worker whose
# definition declares `tools` keeps only the capabilities it named; the parent's
# persisted config is never changed, only this invocation-local copy.
PROVIDER_NATIVE_TOOL_CONFIG_KEYS: dict[str, tuple[str, ...]] = {
    "web_search": ("web_search", "use_web_search"),
    "web_fetch": ("web_fetch", "use_web_fetch"),
    "code_execution": ("code_execution", "use_code_execution"),
    "computer": ("computer", "computer_config", "use_computer", "use_computer_use"),
    "text_editor": ("text_editor", "text_editor_config", "use_text_editor"),
    "tool_search": ("tool_search", "tool_search_config", "use_tool_search"),
    "memory": ("memory", "use_memory"),
    "bash": ("bash", "use_bash"),
    "file_search": ("file_search", "file_search_stores", "file_search_store_names", "file_search_metadata_filter"),
    "google_search": ("use_google_search",),
    "google_maps": ("use_google_maps", "enable_google_maps_widget", "google_maps_enable_widget"),
    "url_context": ("use_url_context",),
    "image_generation": ("use_image_generation",),
}


def disable_provider_native_tools(config: dict[str, Any], *, keep: set[str]) -> list[str]:
    """Switch off every provider-native route not in ``keep``. Returns what was disabled."""
    disabled: list[str] = []
    for capability, keys in PROVIDER_NATIVE_TOOL_CONFIG_KEYS.items():
        if capability in keep:
            continue
        touched = False
        for key in keys:
            if key.startswith("use_") or key.startswith("enable_") or key.endswith("_enable_widget"):
                if config.get(key) not in (None, False):
                    touched = True
                config[key] = False
            elif key in config:
                config[key] = {"enabled": False}
                touched = True
        if touched:
            disabled.append(capability)
    return disabled


WORKER_NATIVE_TOOLS_CONFIG_KEY = "_worker_native_tools"

# Canonical capability identity for a compiled provider-native tool. Keyed by
# the *prefix* of the provider tool type/name, so versioned identifiers
# ("web_search_20250305", "computer_20250124", "web_search_preview") resolve to
# one canonical capability without a per-provider alias list. Anything not
# recognised keeps its own type as identity and is therefore NOT admitted by a
# declared worker tool list (default deny for unknown native routes).
_NATIVE_TOOL_IDENTITY_PREFIXES: tuple[tuple[str, str], ...] = (
    ("web_search", "web_search"),
    ("web_fetch", "web_fetch"),
    ("code_execution", "code_execution"),
    ("code_interpreter", "code_execution"),
    ("computer", "computer"),
    ("text_editor", "text_editor"),
    ("str_replace", "text_editor"),
    ("tool_search", "tool_search"),
    ("tool_reference", "tool_search"),
    ("memory", "memory"),
    ("bash", "bash"),
    ("apply_patch", "apply_patch"),
    ("file_search", "file_search"),
    ("filesearch", "file_search"),
    ("mcp", "mcp"),
    ("shell", "shell"),
    ("image_generation", "image_generation"),
    ("programmatic_tool_calling", "programmatic_tool_calling"),
    ("google_search", "google_search"),
    ("google_maps", "google_maps"),
    ("url_context", "url_context"),
)


def canonical_native_tool_identity(tool: Any) -> str:
    """Return the canonical capability name for one compiled provider-native tool."""
    if isinstance(tool, Mapping):
        raw = str(tool.get("type") or tool.get("name") or "").strip().lower()
    else:
        raw = str(getattr(tool, "type", None) or getattr(tool, "name", None) or type(tool).__name__).strip().lower()
    for prefix, canonical in _NATIVE_TOOL_IDENTITY_PREFIXES:
        if raw == prefix or raw.startswith(prefix + "_") or raw.startswith(prefix):
            return canonical
    return raw or "unknown"


def worker_native_tools_policy(config: Any) -> list[str] | None:
    """The worker's admitted native capabilities, or None when nothing is imposed."""
    if not isinstance(config, Mapping):
        return None
    for source in (config, config.get("config") if isinstance(config.get("config"), Mapping) else None):
        if isinstance(source, Mapping) and WORKER_NATIVE_TOOLS_CONFIG_KEY in source:
            value = source.get(WORKER_NATIVE_TOOLS_CONFIG_KEY)
            if value is None:
                return None
            return [str(item).strip().lower() for item in value if str(item).strip()]
    return None


def filter_worker_native_tools(config: Any, tools: list[Any]) -> list[Any]:
    """Immutable worker predicate applied AFTER a provider compiled its native tools.

    Works on canonical identities of the compiled tool objects, so camelCase
    config aliases, versioned types and routes the config-key catalog never
    listed (mcp, shell, code_interpreter, programmatic tool calling, ...) cannot
    slip through: a declared worker keeps only what it named.
    """
    policy = worker_native_tools_policy(config)
    if policy is None:
        return list(tools)
    admitted = set(policy)
    return [tool for tool in tools if canonical_native_tool_identity(tool) in admitted]


def filter_worker_native_requests(config: Any, requests: dict[str, Any]) -> dict[str, Any]:
    """Same predicate for providers that express native routes as request flags."""
    policy = worker_native_tools_policy(config)
    if policy is None:
        return requests
    admitted = set(policy)
    filtered = dict(requests)
    for key, value in list(filtered.items()):
        if not isinstance(value, bool) or not value:
            continue
        if canonical_native_tool_identity({"type": key}) not in admitted:
            filtered[key] = False
    if not filtered.get("file_search", False):
        for key in ("file_search_store_names", "file_search_stores", "file_search_metadata_filter"):
            if key in filtered:
                filtered[key] = [] if isinstance(filtered[key], list) else None
    return filtered


def apply_worker_contract_to_local_config(config: dict[str, Any], contract: SubagentWorkerContract) -> dict[str, Any]:
    """Mutate and return an invocation-local config dict for the worker."""
    narrowed = list(contract.narrowing.allowed)
    # Server-owned predicate consumed by every provider's native tool builder.
    config[WORKER_NATIVE_TOOLS_CONFIG_KEY] = (
        list(contract.native_tools) if contract.native_tools is not None else None
    )
    if contract.native_tools is not None:
        config["_worker_disabled_native_tools"] = disable_provider_native_tools(
            config, keep=set(contract.native_tools)
        )

    config["system_prompt"] = contract.system_prompt
    config["tools"] = list(narrowed)
    config["allowed_tools"] = list(narrowed)
    config[SERVER_OWNED_TOOL_NARROWING_KEY] = contract.narrowing.to_payload()

    # Skill surface: the worker sees ONLY its frozen preloads, and only those
    # the processor's CURRENT profile still approves. The persisted profile is
    # the Owner's revocation surface: a Skill removed from the allow-list (or
    # the whole surface switched off) after spawn is not resurrected by the
    # frozen preload list; the runtime consumer then refuses the preload and
    # the turn fails before any provider call instead of running stale.
    skills_config = config.get("skills")
    skills_config = dict(skills_config) if isinstance(skills_config, dict) else {}
    persisted_enabled = bool(skills_config.get("enabled"))
    persisted_allowed = {
        str(name).strip().lower() for name in (skills_config.get("allowed_skills") or []) if str(name).strip()
    }
    preloads = list(contract.skills_preload)
    if persisted_allowed:
        preloads = [name for name in preloads if str(name).strip().lower() in persisted_allowed]
    skills_config["enabled"] = persisted_enabled and bool(preloads)
    skills_config["allowed_skills"] = preloads
    if contract.skills_preload and preloads != list(contract.skills_preload):
        skills_config["_worker_preloads_revoked"] = [
            name for name in contract.skills_preload if name not in preloads
        ]
    config["skills"] = skills_config

    agents_config = config.get("agents")
    agents_config = dict(agents_config) if isinstance(agents_config, dict) else {}
    agents_config["enabled"] = bool(contract.may_spawn_nested)
    config["agents"] = agents_config

    if contract.model:
        config["model"] = contract.model
    effort = resolve_worker_effort(contract.effort)
    if effort is not None:
        reasoning = config.get("reasoning")
        reasoning = dict(reasoning) if isinstance(reasoning, dict) else {}
        reasoning["effort"] = effort
        config["reasoning"] = reasoning
        config["reasoning_effort"] = effort
    if contract.max_turns is not None:
        current = config.get("max_iterations")
        try:
            current_int = int(current) if current not in (None, "", 0, "0") else None
        except (TypeError, ValueError):
            current_int = None
        config["max_iterations"] = (
            min(current_int, contract.max_turns) if current_int is not None else contract.max_turns
        )
    worktree_path = contract.worktree_path
    if worktree_path:
        # isolation: worktree. The invocation-local workspace filter and the
        # runtime project mount point at the worker's checkout, so the model
        # sees (and the shell/file tools resolve project://current against)
        # its own worktree, never the parent's working copy.
        workspace_filter = config.get("workspace_filter")
        workspace_filter = dict(workspace_filter) if isinstance(workspace_filter, dict) else {}
        workspace_filter["root_path"] = worktree_path
        config["workspace_filter"] = workspace_filter
        from kait_os_main.core.runtime.mounts import build_project_mount

        mounts = [
            mount
            for mount in (config.get("runtime_mounts") or [])
            if isinstance(mount, dict) and str(mount.get("alias") or "") != "project://current"
        ]
        mounts.append(build_project_mount(physical_path=worktree_path, alias="project://current", write=True).as_metadata())
        config["runtime_mounts"] = mounts
    return config


def apply_worker_contract_to_local_processor(processor: Any, contract: SubagentWorkerContract) -> Any:
    """Return an adapted *copy* of a processor-like object (never the ORM row)."""
    adapted = copy.copy(processor)
    raw_config = getattr(processor, "config", None)
    config = copy.deepcopy(raw_config) if isinstance(raw_config, dict) else {}
    adapted.config = apply_worker_contract_to_local_config(config, contract)
    adapted.allowed_tools = normalize_allowed_tool_names(list(contract.narrowing.allowed))
    return adapted


def worker_may_expose_subagent_tool(contract: SubagentWorkerContract) -> bool:
    return contract.may_spawn_nested and contract.narrowing.admits(SUBAGENT_TOOL_NAME)


FORK_SNAPSHOT_HISTORY_SOURCE = "subagent_parent_snapshot"


def _attachment_content_part(item: Any) -> dict[str, Any] | None:
    """One snapshot attachment as a canonical UCF content part, or None."""
    if not isinstance(item, dict):
        return None
    reference = str(item.get("ref") or "").strip()
    if not reference:
        return None
    kind = str(item.get("type") or "").strip().lower()
    if kind == "image":
        return {"type": "image_url", "image_url": {"url": reference}}
    if kind != "file":
        return None
    part: dict[str, Any] = {"type": "file"}
    if "://" in reference or reference.startswith("/"):
        part["url"] = reference
    else:
        part["file_id"] = reference
    for key in ("name", "mime_type"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            part[key] = value
    return part


# Omission classes that mean the worker did NOT receive everything its parent
# could see. A turn built on such a snapshot may not report itself complete.
FORK_CONTEXT_INCOMPLETE_OMISSIONS: frozenset[str] = frozenset(
    {
        "current_turn_unavailable",
        "unsupported_media_omitted",
        "attachment_inline_omitted",
        "attachment_budget_omitted",
        "attachment_type_omitted",
        "budget_dropped_entries",
        "entry_text_truncated",
        "tool_exchange_text_truncated",
        "tool_call_arguments_omitted",
        "tool_exchange_unpaired_dropped",
        "tool_call_identity_missing",
        "tool_result_identity_missing",
        "prohibited_parts",
    }
)
FORK_CONTEXT_INCOMPLETE_REASON = "parent_context_incomplete"


def mark_worker_fork_context_incomplete(
    response_metadata: dict[str, Any] | None,
    *,
    pipeline_state: Any,
) -> dict[str, Any]:
    """A forked worker that did not get the whole parent context ends INCOMPLETE.

    Claude Code parity for truthfulness: a missing/scrubbed snapshot, media that
    could not be delivered, or budget truncation are all states in which the
    worker answered over less than the parent could see. The canonical finality
    owner marks the turn terminal-but-incomplete (same mechanism as the
    ``max_turns`` partial) with the exact classes, instead of a notice row
    followed by a `completed` status.
    """
    metadata = dict(response_metadata or {})
    if not isinstance(pipeline_state, dict) or not pipeline_state.get("subagent_worker"):
        return metadata
    from kait_os_main.core.agents.worker_contract import SUBAGENT_FORK_SNAPSHOT_INPUT_KEY

    contract = extract_worker_contract_from_pipeline_state(pipeline_state)
    if contract is None or not contract.fork_context:
        return metadata
    execution_input = pipeline_state.get("execution_input_data")
    if not isinstance(execution_input, dict):
        execution_input = pipeline_state.get("input_data")
    envelope = execution_input.get(SUBAGENT_FORK_SNAPSHOT_INPUT_KEY) if isinstance(execution_input, dict) else None

    details: dict[str, Any] = {}
    if not isinstance(envelope, dict):
        details["parent_context_state"] = "missing"
    elif envelope.get("state") != "present":
        details["parent_context_state"] = str(envelope.get("state") or "missing")
    else:
        body = envelope.get("body") if isinstance(envelope.get("body"), dict) else {}
        omissions = body.get("omissions") if isinstance(body.get("omissions"), dict) else {}
        withheld = {
            key: value
            for key, value in omissions.items()
            if str(key).split(":")[0] in FORK_CONTEXT_INCOMPLETE_OMISSIONS and value
        }
        if withheld:
            details["withheld"] = withheld
    if not details:
        return metadata
    metadata["response_status"] = MAX_TURNS_REACHED_STATUS
    existing = metadata.get("incomplete_details")
    incomplete = dict(existing) if isinstance(existing, dict) else {}
    incomplete.setdefault("reason", FORK_CONTEXT_INCOMPLETE_REASON)
    incomplete["parent_context"] = {"worker_id": contract.worker_id, **details}
    metadata["incomplete_details"] = incomplete
    metadata["subagent_worker_partial"] = True
    return metadata


def build_fork_snapshot_history_rows(pipeline_state: Any) -> list[dict[str, Any]]:
    """History rows for a forked worker's parent snapshot, or [] for a fresh worker.

    Reads the server-written envelope from the execution input (never from
    request metadata) and only when the worker contract says ``fork_context``.
    Rows use the canonical snapshot entries (role + disclosed text), so the
    parent transcript is inherited through the same converter as durable
    history rather than replayed as ad-hoc prompt text.
    """
    # Shared (non-worker) turns must never depend on worker-only symbols: decide
    # by key presence first, import nothing else until a worker is confirmed.
    if not isinstance(pipeline_state, dict) or not pipeline_state.get("subagent_worker"):
        return []
    from kait_os_main.core.agents.worker_contract import SUBAGENT_FORK_SNAPSHOT_INPUT_KEY

    contract = extract_worker_contract_from_pipeline_state(pipeline_state)
    if contract is None or not contract.fork_context:
        return []
    execution_input = pipeline_state.get("execution_input_data")
    if not isinstance(execution_input, dict):
        execution_input = pipeline_state.get("input_data")
    if not isinstance(execution_input, dict):
        return []
    envelope = execution_input.get(SUBAGENT_FORK_SNAPSHOT_INPUT_KEY)
    if not isinstance(envelope, dict) or envelope.get("state") != "present":
        # Missing or scrubbed Parent context is stated to the worker as a
        # receipt row (partial context), never silently empty.
        state = str(envelope.get("state") or "missing") if isinstance(envelope, dict) else "missing"
        scrub = envelope.get("scrub") if isinstance(envelope, dict) and isinstance(envelope.get("scrub"), dict) else {}
        return [
            {
                "role": "user",
                "sender_type": "user",
                "content": (
                    f'<subagent_parent_snapshot state="{state}">'
                    "The parent conversation context this worker was forked from is not available "
                    f"(reason: {scrub.get('reason') or state}). Work from the task prompt only and say so if it matters."
                    "</subagent_parent_snapshot>"
                ),
                "metadata": {
                    "source": FORK_SNAPSHOT_HISTORY_SOURCE,
                    "synthetic": True,
                    "subagent_parent_snapshot": {"worker_id": contract.worker_id, "kind": "receipt", "state": state, "scrub": dict(scrub)},
                },
            }
        ]
    body = envelope.get("body")
    entries = body.get("entries") if isinstance(body, dict) else None
    if not isinstance(entries, list):
        return []
    lineage = envelope.get("lineage") if isinstance(envelope.get("lineage"), dict) else {}
    parent_session_id = str(lineage.get("parent_session_id") or contract.parent_session_id)
    omissions = body.get("omissions") if isinstance(body.get("omissions"), dict) else {}
    boundary = body.get("boundary") if isinstance(body.get("boundary"), dict) else {}
    rows: list[dict[str, Any]] = []
    seen_call_ids: set[str] = set()
    unpaired_results = 0

    def _metadata(index: int, kind: Any) -> dict[str, Any]:
        return {
            "source": FORK_SNAPSHOT_HISTORY_SOURCE,
            "synthetic": True,
            "subagent_parent_snapshot": {
                "parent_session_id": parent_session_id,
                "worker_id": contract.worker_id,
                "index": index,
                "kind": kind,
                "boundary": dict(boundary),
                "omissions": dict(omissions),
            },
        }

    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("text") or "").strip()
        kind = str(entry.get("kind") or "")
        role = str(entry.get("role") or "").strip().lower()
        if kind == "tool_exchange":
            calls = entry.get("tool_calls")
            if isinstance(calls, list) and calls:
                # Canonical assistant tool call row: the same identity shape the
                # history converter normalizes (id + function name/arguments),
                # so the provider sees a real call, not a text replay.
                normalized = [
                    {
                        "id": str(call.get("id")),
                        "type": "function",
                        "function": {"name": str(call.get("name")), "arguments": str(call.get("arguments") or "{}")},
                    }
                    for call in calls
                    if isinstance(call, dict) and call.get("id") and call.get("name")
                ]
                if not normalized:
                    continue
                seen_call_ids.update(call["id"] for call in normalized)
                rows.append({"role": "assistant", "sender_type": "ai", "content": text, "tool_calls": normalized, "metadata": _metadata(index, "tool_call")})
                continue
            call_id = str(entry.get("tool_call_id") or "").strip()
            if not call_id or call_id not in seen_call_ids:
                # A result whose call is not in the snapshot cannot be paired: it
                # is dropped and counted rather than attached to a guessed call.
                unpaired_results += 1
                continue
            rows.append(
                {
                    "role": "tool",
                    "sender_type": "tool",
                    "content": text,
                    "tool_call_id": call_id,
                    "name": str(entry.get("name") or ""),
                    "metadata": _metadata(index, "tool_result"),
                }
            )
            continue
        attachments = entry.get("attachments") if isinstance(entry.get("attachments"), list) else []
        media_parts = [part for part in (_attachment_content_part(item) for item in attachments) if part is not None]
        if not text and not media_parts:
            continue
        if role not in {"user", "assistant"}:
            role = "user"
        content: Any = text
        if media_parts:
            # Authorized multimodal attachments travel as canonical UCF content
            # parts (references only). Media the snapshot could not represent is
            # not here at all: it is receipted in `omissions` and surfaces as an
            # incomplete worker turn (see mark_worker_fork_context_incomplete).
            content = ([{"type": "text", "text": text}] if text else []) + media_parts
        metadata = _metadata(index, entry.get("kind"))
        if attachments:
            metadata["subagent_parent_snapshot"]["attachments"] = [dict(item) for item in attachments if isinstance(item, dict)]
        rows.append({"role": role, "sender_type": "ai" if role == "assistant" else "user", "content": content, "metadata": metadata})
    # Exact bijection: a call row whose ids have no result row is dropped too.
    result_ids = {str(row.get("tool_call_id")) for row in rows if row.get("role") == "tool"}
    unpaired_calls = 0
    paired_rows: list[dict[str, Any]] = []
    for row in rows:
        calls = row.get("tool_calls")
        if isinstance(calls, list) and calls and not all(str(call.get("id")) in result_ids for call in calls):
            unpaired_calls += 1
            continue
        paired_rows.append(row)
    rows = paired_rows
    if unpaired_results or unpaired_calls:
        for row in rows:
            row["metadata"]["subagent_parent_snapshot"]["unpaired_tool_results"] = unpaired_results
            row["metadata"]["subagent_parent_snapshot"]["unpaired_tool_calls"] = unpaired_calls
    return rows


MAX_TURNS_REACHED_STATUS = "incomplete"
MAX_TURNS_REACHED_REASON = "max_iterations_reached"


def mark_worker_max_turns_partial(
    response_metadata: dict[str, Any] | None,
    *,
    recursion_state: Any,
    pipeline_state: Any,
) -> dict[str, Any]:
    """A worker that hit its ``max_turns`` cap ends *incomplete*, never completed.

    The recursion loop synthesizes a final answer when its iteration cap is
    reached, which would otherwise surface as an ordinary completed turn with
    text. For a worker bound by ``max_turns`` the terminal-but-partial provider
    status is set instead, so the existing stream-handler finality owner turns
    the turn into ``pipeline_interrupted`` and the execution is persisted as
    interrupted with the cap as its reason (Claude Code PARTIAL parity).
    """
    metadata = dict(response_metadata or {})
    contract = extract_worker_contract_from_pipeline_state(pipeline_state)
    if contract is None or contract.max_turns is None:
        return metadata
    state = recursion_state if isinstance(recursion_state, dict) else {}
    terminal_reason = str(state.get("terminal_reason") or "").strip().lower()
    status = str(state.get("status") or "").strip().lower()
    if terminal_reason != MAX_TURNS_REACHED_REASON and status != MAX_TURNS_REACHED_REASON:
        return metadata
    metadata["response_status"] = MAX_TURNS_REACHED_STATUS
    metadata["incomplete_details"] = {
        "reason": MAX_TURNS_REACHED_REASON,
        "max_turns": contract.max_turns,
        "worker_id": contract.worker_id,
    }
    metadata["subagent_worker_partial"] = True
    return metadata


# Context filters a fresh worker may run. Everything else on the parent's
# perception pipeline (AI profile, Owner profile, Corpus retrieval, active
# work/goal index, Skill catalog, trigger catalog, external data) is private
# parent context and is excluded unless the definition forks the parent
# transcript explicitly. Tool-environment filters stay so a worker can still
# see its mounts/workspace, and the pipeline/role filters carry runtime safety.
WORKER_CONTEXT_FILTER_ALLOWLIST: frozenset[str] = frozenset(
    {
        "system_prompt",
        "chat_history",
        "pipeline_history",
        "user_prompt",
        "previous_node_output",
        "filesystem",
        "workspace",
        "project",
        "pipeline",
        "processor_unit",
        "role",
    }
)
WORKER_REQUIRED_FILTERS: tuple[str, ...] = ("system_prompt", "chat_history", "user_prompt")


def resolve_worker_filter_order(
    filter_order: list[str],
    contract: SubagentWorkerContract,
    *,
    activation_events: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Narrow a resolved perception order to the worker allow-list.

    Runs *before* the ContextBuilder assembles the context, so the worker's
    context is built from its own transcript and definition, never from the
    parent's identity/Corpus/goal filters. ``system_prompt`` (the definition
    body), ``chat_history`` (the worker's own transcript, and the forked parent
    snapshot when the run inherited one) and ``user_prompt`` are always present.
    """
    kept: list[str] = []
    for name in filter_order:
        text = str(name).strip()
        if text in WORKER_CONTEXT_FILTER_ALLOWLIST:
            kept.append(text)
            continue
        if activation_events is not None:
            activation_events.append(
                {
                    "filter_name": text,
                    "activation_kind": "subagent_worker_exclusion",
                    "reason": "parent_private_context_not_inherited",
                    "source": "SubagentWorkerContract",
                }
            )
    for index, required in enumerate(WORKER_REQUIRED_FILTERS):
        if required not in kept:
            insert_at = 0 if required == "system_prompt" else (kept.index("system_prompt") + 1 if "system_prompt" in kept and required == "chat_history" else len(kept))
            kept.insert(insert_at, required)
            if activation_events is not None:
                activation_events.append(
                    {
                        "filter_name": required,
                        "activation_kind": "subagent_worker_required",
                        "reason": f"worker_context_requires_{required}",
                        "source": "SubagentWorkerContract",
                        "selection_order": index + 1,
                    }
                )
    return kept


__all__ = [
    "FORK_CONTEXT_INCOMPLETE_REASON",
    "apply_worker_contract_to_local_config",
    "apply_worker_contract_to_local_processor",
    "mark_worker_fork_context_incomplete",
    "resolve_worker_effort",
    "worker_may_expose_subagent_tool",
]
