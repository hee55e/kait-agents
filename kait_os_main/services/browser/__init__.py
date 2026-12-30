"""Browser authority/service scaffolding for KAIT."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

__all__ = ["BrowserAuthorityService", "BrowserPolicyEvaluator", "get_browser_authority_service"]


def BrowserAuthorityService(
    *, allow_same_user_session_sharing: bool = True,
    upload_admission: Any = None, upload_browser_config: Any = None,
) -> Any:
    """Keep request-local upload proofs/config out of the shared service cache."""
    if upload_admission is not None or upload_browser_config is not None:
        from .authority import BrowserAuthorityService as BrowserAuthorityServiceClass

        return BrowserAuthorityServiceClass(
            allow_same_user_session_sharing=bool(allow_same_user_session_sharing),
            upload_admission=upload_admission,
            upload_browser_config=upload_browser_config,
        )
    return _cached_browser_authority_service(bool(allow_same_user_session_sharing))


@lru_cache(maxsize=2)
def _cached_browser_authority_service(allow_same_user_session_sharing: bool) -> Any:
    """Cache only the two sharing-policy variants, never file admissions."""
    from .authority import BrowserAuthorityService as BrowserAuthorityServiceClass

    return BrowserAuthorityServiceClass(
        allow_same_user_session_sharing=bool(allow_same_user_session_sharing),
    )


# Preserve the existing lifecycle cache-management surface for callers/tests.
BrowserAuthorityService.cache_clear = _cached_browser_authority_service.cache_clear
BrowserAuthorityService.cache_info = _cached_browser_authority_service.cache_info
get_browser_authority_service = BrowserAuthorityService


def __getattr__(name: str) -> Any:
    if name == "BrowserPolicyEvaluator":
        from .policy import BrowserPolicyEvaluator

        return BrowserPolicyEvaluator
    raise AttributeError(name)
