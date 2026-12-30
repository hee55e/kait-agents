"""Runtime-only authority for isolated frozen compaction-summary LLM clones.

Tool-free summary clones are safe mutation targets only when the summary isolation
owner created them in this process. Provider capability and configuration shape are
not provenance: a live recursion provider can expose the same surface. Authority is
kept in an exact-identity process-local registry (and mirrored on writable clones for
diagnostics), never serialized into provider payloads.
"""

from __future__ import annotations

import threading
import weakref
from typing import Any, TypeVar

_RUNTIME_PROVENANCE_ATTRIBUTE = "_kait_frozen_compaction_summary_llm_provenance"
_RUNTIME_PROVENANCE_TOKEN = object()
_RUNTIME_PROVENANCE_LOCK = threading.RLock()
_RUNTIME_PROVENANCE_WEAK_IDENTITIES: dict[int, weakref.ReferenceType[Any]] = {}
_T = TypeVar("_T")


class _RuntimeOwnedFrozenSummaryLLMAdapter:
    """Weak-referenceable lifetime owner for a non-weak-referenceable clone.

    Some valid provider-like values (slot-only/frozen objects and extension types)
    cannot carry attributes or weak references.  Retaining those values in a global
    identity table would either leak their object graphs or require unrelated FIFO
    traffic to revoke an active invocation.  This adapter keeps the clone alive only
    while its frozen invocation is alive and forwards the provider surface without
    turning the wrapped value itself into authority.
    """

    __slots__ = (
        "_target",
        _RUNTIME_PROVENANCE_ATTRIBUTE,
        "__weakref__",
    )

    def __init__(self, target: Any) -> None:
        object.__setattr__(self, "_target", target)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_target"), name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in {"_target", _RUNTIME_PROVENANCE_ATTRIBUTE}:
            object.__setattr__(self, name, value)
            return
        setattr(object.__getattribute__(self, "_target"), name, value)

    def __delattr__(self, name: str) -> None:
        if name in {"_target", _RUNTIME_PROVENANCE_ATTRIBUTE}:
            object.__delattr__(self, name)
            return
        delattr(object.__getattribute__(self, "_target"), name)

    def __copy__(self) -> "_RuntimeOwnedFrozenSummaryLLMAdapter":
        # Ordinary copying deliberately does not register the new adapter.  It may
        # carry the same inert target, but exact runtime authority never propagates.
        return type(self)(object.__getattribute__(self, "_target"))

    def __repr__(self) -> str:
        target = object.__getattribute__(self, "_target")
        return f"{type(self).__name__}({target!r})"


def _register_runtime_owned_identity(value: Any) -> None:
    """Register one weak-referenceable exact identity for its object lifetime."""

    identity = id(value)

    def _discard(reference: weakref.ReferenceType[Any], *, identity: int = identity) -> None:
        with _RUNTIME_PROVENANCE_LOCK:
            if _RUNTIME_PROVENANCE_WEAK_IDENTITIES.get(identity) is reference:
                _RUNTIME_PROVENANCE_WEAK_IDENTITIES.pop(identity, None)

    reference = weakref.ref(value, _discard)

    with _RUNTIME_PROVENANCE_LOCK:
        _RUNTIME_PROVENANCE_WEAK_IDENTITIES[identity] = reference


def _has_registered_runtime_owned_identity(value: Any) -> bool:
    identity = id(value)
    with _RUNTIME_PROVENANCE_LOCK:
        reference = _RUNTIME_PROVENANCE_WEAK_IDENTITIES.get(identity)
        return reference is not None and reference() is value


def mark_runtime_owned_frozen_summary_llm_clone(value: _T) -> Any:
    """Return a runtime-owned frozen clone identity with invocation-scoped lifetime.

    Weak-referenceable clones retain their original identity.  A clone that cannot
    be weak-referenced is returned behind a forwarding adapter so no arbitrary
    provider object graph is retained by process-global authority state.
    """

    marked: Any = value
    try:
        weakref.ref(value)
    except TypeError:
        marked = _RuntimeOwnedFrozenSummaryLLMAdapter(value)

    try:
        setattr(marked, _RUNTIME_PROVENANCE_ATTRIBUTE, _RUNTIME_PROVENANCE_TOKEN)
    except (AttributeError, TypeError):
        _register_runtime_owned_identity(marked)
        return marked

    _register_runtime_owned_identity(marked)
    return marked


def has_runtime_owned_frozen_summary_llm_clone_provenance(value: Any) -> bool:
    """Return whether ``value`` was marked by the summary clone owner in-process."""

    return _has_registered_runtime_owned_identity(value)


__all__ = [
    "has_runtime_owned_frozen_summary_llm_clone_provenance",
    "mark_runtime_owned_frozen_summary_llm_clone",
]
