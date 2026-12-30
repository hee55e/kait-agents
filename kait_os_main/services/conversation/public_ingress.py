"""Public conversation ingress trust-boundary helpers.

Only browser/app-controlled conversation surfaces should call these helpers.
Server-owned delegation, worker-fact, trigger, governance, and messenger paths
must preserve the metadata that their trusted producers create.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.core.permissions.capability_profile import PROFILE_CLIENT_LOCAL, get_active_capability_profile
from kait_os_main.core.permissions.workspace_authority import strip_workspace_root_metadata

_AUTHORITY_KEYS = frozenset(
    {
        "actor",
        "delegation",
        "userid",
        "accountid",
        "senderid",
        "calleraiid",
        "callerainame",
        "calleraicategory",
        "targetaiid",
        "targetainame",
        "targetaicategory",
        "parentexecutionid",
        "workerexecutionid",
        "executionid",
        "toolcallid",
        "ticketid",
        "workerfact",
        "workerfactterminalparentcontinuation",
        "resultdelivery",
        "runtimewake",
        "runtimewakesource",
        "wakesource",
        "goalcontinue",
        "goalcontinuation",
        "governance",
        "trigger",
        "runtimemounts",
        "mounts",
        "kaitruntimeinternal",
        "excludefromfinalcontext",
        "excludefromcanonicalturntranscript",
        "ismeta",
        "synthetic",
        "visibility",
        "uservisibleprojection",
        "durableownerinputboundary",
        "durableactorinputboundary",
        "ownerinputattestation",
        "userpromptruntimesuffix",
        "payloadkind",
        "projectionkind",
        "projectionsource",
        "resultdigest",
        "resultssot",
        "canonicalturntranscripthint",
        "inputinjectionowner",
        "skillinvocation",
        "processortermination",
        "transitionreason",
        "messengerbridgeautoapprovehitl",
        "turnid",
        "tracekey",
        "tracekeysource",
        "managedskillroots",
        "managedskillsroots",
        "managedskilldirs",
        "mcpskills",
        "skillsfrommcp",
    }
)

_PUBLIC_FILTER_RUNTIME_KEYS = frozenset(
    {
        "source",
        "worldsessionid",
        "sessionid",
        "userid",
        "aiinstanceid",
        "processorid",
        "currentprocessor",
        "pipelinegraph",
        "processormap",
        "executioncontext",
        "edgeinfo",
        "selectiveoptions",
        "runcache",
        "nodeid",
        "parallelgroupid",
        "processorlist",
        "attachments",
        "executioninputdata",
        "inputdata",
        "inputtype",
        "parsedattachments",
        "conversationtimestamps",
        "executorconfig",
        "metabolicidletimeoutsec",
        "disableautoactivation",
    }
)


def _canonical_key(value: object) -> str:
    return "".join(character for character in str(value or "").strip().lower() if character.isalnum())


def _is_authority_key(key: object) -> bool:
    canonical = _canonical_key(key)
    return canonical in _AUTHORITY_KEYS or canonical.startswith(
        (
            "delegation",
            "workerfact",
            "runtimewake",
            "goalcontinue",
            "goalcontinuation",
            "processortermination",
            "inputinjection",
        )
    )


def _sanitize_nested_authority(value: Any) -> Any:
    if isinstance(value, Mapping):
        sanitized: dict[Any, Any] = {}
        for key, item in value.items():
            if _is_authority_key(key):
                continue
            if _canonical_key(key) == "source":
                continue
            sanitized[key] = _sanitize_nested_authority(item)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_nested_authority(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_sanitize_nested_authority(item) for item in value)
    return value


def sanitize_public_request_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return non-authoritative client metadata without mutating the input."""

    if not isinstance(metadata, Mapping):
        return {}
    sanitized: dict[str, Any] = {}
    for key, value in metadata.items():
        if _is_authority_key(key) or _canonical_key(key) == "source":
            continue
        sanitized[str(key)] = _sanitize_nested_authority(value)
    try:
        local_passthrough = get_active_capability_profile().name == PROFILE_CLIENT_LOCAL
    except Exception:
        local_passthrough = False
    if not local_passthrough:
        sanitized = strip_workspace_root_metadata(sanitized)
    return sanitized


def sanitize_public_filter_params(filter_params: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Strip client-supplied identity/authority projection from filter params."""

    if not isinstance(filter_params, Mapping):
        return None
    sanitized: dict[str, Any] = {}
    for key, value in filter_params.items():
        canonical = _canonical_key(key)
        if _is_authority_key(key) or canonical in _PUBLIC_FILTER_RUNTIME_KEYS:
            continue
        if canonical == "requestmetadata":
            request_metadata = sanitize_public_request_metadata(value if isinstance(value, Mapping) else None)
            if request_metadata:
                sanitized[str(key)] = request_metadata
            continue
        sanitized[str(key)] = _sanitize_nested_authority(value)
    return sanitized or None


def sanitize_public_turn_request(request: ConversationTurnRequest) -> ConversationTurnRequest:
    """Sanitize one request admitted through a public user-controlled adapter."""

    sanitized_metadata = sanitize_public_request_metadata(request.metadata)
    sanitized_filter_params = sanitize_public_filter_params(request.filter_params)
    updates: dict[str, Any] = {
        "metadata": sanitized_metadata or None,
        "filter_params": sanitized_filter_params,
    }
    if request.world_session_id is not None:
        # A public world turn must not let its caller choose an identifier from
        # the personal-session namespace.  Execution-journal recovery is keyed
        # by ``session_id``; retaining a caller-selected personal UUID here
        # could later project this world execution into another user's personal
        # history.  Trusted internal callers do not pass through this adapter.
        updates.update(session_id=None, session_seed=None)
    return request.model_copy(update=updates)


__all__ = [
    "sanitize_public_filter_params",
    "sanitize_public_request_metadata",
    "sanitize_public_turn_request",
]
