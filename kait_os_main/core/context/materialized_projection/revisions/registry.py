from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from kait_os_main.core.context.materialized_projection.contracts import RevisionDependency, RevisionVector
from kait_os_main.core.context.materialized_projection.revisions.base import (
    RevisionDependencyProvider,
    RevisionProviderContext,
)

logger = logging.getLogger(__name__)


class RevisionDependencyRegistry:
    """Small in-memory registry for projection revision providers.

    The registry is deliberately independent from FilterRegistry. It is a
    ContextBuilder dependency-resolution substrate, not a filter discovery owner.
    """

    def __init__(self) -> None:
        self._providers: dict[str, RevisionDependencyProvider] = {}

    def register(self, provider: RevisionDependencyProvider, *, replace: bool = False) -> None:
        name = str(getattr(provider, "name", "") or "").strip()
        if not name:
            raise ValueError("revision provider must expose a non-empty name")
        if name in self._providers and not replace:
            raise ValueError(f"revision provider already registered: {name}")
        self._providers[name] = provider

    def unregister(self, name: str) -> None:
        self._providers.pop(str(name or "").strip(), None)

    def get(self, name: str) -> RevisionDependencyProvider | None:
        return self._providers.get(str(name or "").strip())

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._providers))

    async def resolve_vector(
        self,
        names: Iterable[str],
        context: RevisionProviderContext,
        *,
        fail_closed: bool = False,
    ) -> RevisionVector:
        dependencies: list[RevisionDependency] = []
        for raw_name in names:
            name = str(raw_name or "").strip()
            if not name:
                continue
            provider = self.get(name)
            if provider is None:
                if fail_closed:
                    raise KeyError(f"revision provider not registered: {name}")
                dependencies.append(
                    RevisionDependency(name=name, value="unresolved", source="revision_registry", status="unknown")
                )
                continue
            try:
                result = await provider.resolve(context)
            except Exception as exc:
                if fail_closed:
                    raise
                logger.warning("RevisionDependencyRegistry: provider %s failed: %s", name, exc)
                dependencies.append(
                    RevisionDependency(name=name, value="error", source="revision_registry", status="unknown")
                )
                continue
            dependencies.append(result.dependency)
        return RevisionVector(tuple(dependencies))


_DEFAULT_REGISTRY = RevisionDependencyRegistry()
_BUILTIN_PROVIDERS_REGISTERED = False


def register_builtin_revision_providers(registry: RevisionDependencyRegistry | None = None) -> RevisionDependencyRegistry:
    """Register built-in source-owned revision providers explicitly.

    Provider modules intentionally avoid import-time registration. ContextBuilder
    integration calls this bootstrap before resolving manifest-declared revision
    dependencies, preserving a single registry owner while avoiding hidden side
    effects.
    """

    global _BUILTIN_PROVIDERS_REGISTERED
    target = registry or _DEFAULT_REGISTRY
    if registry is None and _BUILTIN_PROVIDERS_REGISTERED:
        return target

    from kait_os_main.core.context.materialized_projection.revisions.providers import (
        CorpusContentRevisionProvider,
        CorpusEmbeddingIndexRevisionProvider,
        WorkspaceSnapshotRevisionProvider,
    )

    target.register(CorpusContentRevisionProvider(), replace=True)
    target.register(CorpusEmbeddingIndexRevisionProvider(), replace=True)
    target.register(WorkspaceSnapshotRevisionProvider(), replace=True)
    if registry is None:
        _BUILTIN_PROVIDERS_REGISTERED = True
    return target




def get_default_revision_dependency_registry() -> RevisionDependencyRegistry:
    return _DEFAULT_REGISTRY


__all__ = [
    "RevisionDependencyRegistry",
    "get_default_revision_dependency_registry",
    "register_builtin_revision_providers",
]
