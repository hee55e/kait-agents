"""Auth CRUD public facade.

Invariant:
- package import 시 하위 CRUD 모듈을 eager import 하지 않는다.
- 기존 `from kait_os_main.crud.auth import get_user` 같은 단축 import는 유지한다.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_MODULE_EXPORTS: tuple[str, ...] = (
    "crud_ai_instance_tokens",
    "crud_api_keys",
    "crud_oauth_state",
    "crud_user",
    "crud_user_oauth_account",
    "crud_user_oauth_link_event",
)

_FUNCTION_EXPORTS: tuple[str, ...] = (
    "create_ai_instance_token",
    "create_api_key",
    "create_event",
    "create_mapping",
    "create_oauth_state",
    "create_user",
    "delete_api_key",
    "delete_mapping",
    "generate_ai_instance_token",
    "generate_api_key",
    "get_ai_instance_token",
    "get_ai_instance_tokens",
    "get_api_key",
    "get_by_provider_subject",
    "get_by_user_and_provider",
    "get_oauth_state_by_token",
    "get_user",
    "get_user_api_keys",
    "get_user_by_email",
    "get_user_by_username",
    "hash_ai_instance_token",
    "hash_api_key",
    "list_by_user",
    "mark_oauth_state_consumed",
    "revoke_ai_instance_token",
    "revoke_api_key",
    "update_api_key",
    "update_mapping",
    "update_user",
    "verify_ai_instance_token",
    "verify_api_key",
)

__all__ = [*_MODULE_EXPORTS, *_FUNCTION_EXPORTS]


def _load_submodule(module_name: str):
    module = import_module(f"{__name__}.{module_name}")
    globals()[module_name] = module
    return module


def __getattr__(name: str) -> Any:
    if name in _MODULE_EXPORTS:
        return _load_submodule(name)

    if name in _FUNCTION_EXPORTS:
        # Legacy star-import precedence compatibility:
        # later module wins for duplicated symbols (e.g. list_by_user).
        legacy_star_order = (
            "crud_api_keys",
            "crud_oauth_state",
            "crud_user",
            "crud_user_oauth_link_event",
            "crud_user_oauth_account",
            "crud_ai_instance_tokens",
        )
        for module_name in reversed(legacy_star_order):
            module = _load_submodule(module_name)
            if hasattr(module, name):
                value = getattr(module, name)
                globals()[name] = value
                return value

    raise AttributeError(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
