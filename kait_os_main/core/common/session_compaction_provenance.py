"""Runtime-only authority for completed session-compaction summaries.

Serialized summary content and metadata describe a compaction payload, but they are
not provenance: an ordinary message can reproduce those bytes.  Runtime owners mark
the in-memory ``Message`` or read-model row with this module-private identity token.
The token is carried as an object attribute, never as persisted/provider metadata.
"""

from __future__ import annotations

from typing import Any, TypeVar
from uuid import UUID, uuid5

class _RuntimeCompactionProvenanceToken:
    """Immutable process-local identity; copying a trusted carrier preserves it.

    ContextPart.model_copy(deep=True) isolates nested history payloads. The
    authority token is not payload: cloning it would silently revoke provenance.
    Serialized dict/JSON lookalikes still cannot acquire this singleton.
    """

    def __copy__(self) -> _RuntimeCompactionProvenanceToken:
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> _RuntimeCompactionProvenanceToken:
        return self


_RUNTIME_PROVENANCE_ATTRIBUTE = "_kait_session_compaction_runtime_provenance"
_RUNTIME_PROVENANCE_TOKEN = _RuntimeCompactionProvenanceToken()
_T = TypeVar("_T")


class RuntimeOwnedCompactionHistoryRow(dict[str, Any]):
    """Plain-dict-compatible row with non-serialized runtime provenance."""



def mark_runtime_owned_session_compaction_summary(value: _T) -> _T:
    """Return ``value`` carrying the process-local compaction authority token."""

    marked: Any = value
    if isinstance(value, dict) and not hasattr(value, "__dict__"):
        marked = RuntimeOwnedCompactionHistoryRow(value)
    setattr(marked, _RUNTIME_PROVENANCE_ATTRIBUTE, _RUNTIME_PROVENANCE_TOKEN)
    return marked



def has_runtime_owned_session_compaction_summary_provenance(value: Any) -> bool:
    return getattr(value, _RUNTIME_PROVENANCE_ATTRIBUTE, None) is _RUNTIME_PROVENANCE_TOKEN



def propagate_runtime_owned_session_compaction_summary_provenance(source: Any, target: _T) -> _T:
    if not has_runtime_owned_session_compaction_summary_provenance(source):
        return target
    return mark_runtime_owned_session_compaction_summary(target)



def has_canonical_persisted_compaction_summary_identity(
    *,
    session_id: Any,
    message_id: Any,
    snapshot_id: Any,
) -> bool:
    """Verify the deterministic identity assigned by the persistence owner."""

    normalized_snapshot_id = str(snapshot_id or "").strip()
    if not normalized_snapshot_id:
        return False
    try:
        session_uuid = UUID(str(session_id))
        message_uuid = UUID(str(message_id))
    except (TypeError, ValueError, AttributeError):
        return False
    expected = uuid5(
        session_uuid,
        f"kait.session_compaction_summary:{normalized_snapshot_id}",
    )
    return message_uuid == expected


__all__ = [
    "has_canonical_persisted_compaction_summary_identity",
    "has_runtime_owned_session_compaction_summary_provenance",
    "mark_runtime_owned_session_compaction_summary",
    "propagate_runtime_owned_session_compaction_summary_provenance",
]
