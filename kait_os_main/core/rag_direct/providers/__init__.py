"""
RAG Direct Providers (manifest-based).
"""

from inspect import Parameter, signature

from ..registry import get_rag_provider_registry


def list_rag_providers() -> list[str]:
    """List available RAG provider names."""
    return get_rag_provider_registry().list_types()


def get_rag_provider_class(provider_name: str):
    """Get a RAG provider class."""
    registry = get_rag_provider_registry()
    provider_class = registry.get_provider_class(provider_name)
    if not provider_class:
        available = ", ".join(registry.list_types())
        raise ValueError(f"Unknown RAG provider: {provider_name}. Available: {available}")
    return provider_class


def create_rag_provider(provider_name: str, **kwargs):
    """
    Create a RAG provider instance.

    Note: api_key/db는 provider __init__ 시그니처에 맞춰 필터링된다.
    """
    provider_class = get_rag_provider_class(provider_name)
    params = signature(provider_class.__init__).parameters
    accepts_kwargs = any(p.kind == Parameter.VAR_KEYWORD for p in params.values())

    if "db" in params and "db" not in kwargs:
        raise ValueError(f"RAG provider '{provider_name}' requires 'db'")

    init_kwargs = {}
    for name, value in kwargs.items():
        if name in params:
            init_kwargs[name] = value
        elif accepts_kwargs and name not in ("api_key", "db"):
            init_kwargs[name] = value

    return provider_class(**init_kwargs)


def get_rag_provider(provider_name: str, **kwargs):
    """Backward-compatible: return provider instance."""
    return create_rag_provider(provider_name, **kwargs)


__all__ = [
    "get_rag_provider",
    "get_rag_provider_class",
    "create_rag_provider",
    "list_rag_providers",
]
