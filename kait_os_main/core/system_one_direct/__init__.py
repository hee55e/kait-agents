"""System One Direct: typed evaluation, not an LLM/chat provider."""
from .contracts import SystemOneRequest, SystemOneResponse
from .errors import SystemOneError
from .providers.typesafe.provider import TypeSafeSystemOneProvider


def get_system_one_provider(*, provider: str = "typesafe", api_key: str) -> TypeSafeSystemOneProvider:
    if provider != "typesafe":
        raise SystemOneError("unsupported_provider", "System One supports the typesafe provider only.")
    return TypeSafeSystemOneProvider(api_key=api_key)


__all__ = ["SystemOneError", "SystemOneRequest", "SystemOneResponse", "get_system_one_provider"]
