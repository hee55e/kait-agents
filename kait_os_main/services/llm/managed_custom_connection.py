"""Explicit AI Manager custom connection policy and runtime assembly.

The managed marker is nonsecret and intentionally separate from legacy custom
provider config. The legacy factory must never resolve a managed credential.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from kait_os_main.core.common.network_url_safety import PublicNetworkAsyncHTTPTransport
from kait_os_main.core.permissions.capability_profile import (
    PROFILE_CLIENT_LOCAL,
    get_active_capability_profile,
)
from kait_os_main.core.system.path_provider import is_packaged_runtime
from kait_os_main.services.llm.managed_custom_spend_guard import (
    ManagedCustomSpendError,
    policy_for,
)
from kait_os_main.services.llm.managed_custom_spend_guard import (
    enforce as enforce_custom_spend_guard,
)

ALLOWLIST_ENV = "KAIT_AI_MANAGER_CUSTOM_HTTPS_ALLOWLIST"
MANAGED_CONNECTION_KEY = "ai_manager_custom_connection"
_WIRE_FIELDS = {"base_url", "api_key_env"}
_ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,127}")
_DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
_PATH_SEGMENT = re.compile(r"[A-Za-z0-9_.~-]+")
_SDK_PLACEHOLDER = "kait-managed-custom-placeholder"


class ManagedCustomConnectionError(ValueError):
    """Stable, input-free failure suitable for plan readiness and execution."""


_DENIAL_ERROR_TYPE: type[Exception] | None = None


def denial_error(message: str) -> Exception:
    """Build a spend denial the OpenAI SDK propagates instead of rewriting.

    The SDK re-raises ``OpenAIError`` subclasses untouched and wraps every other
    exception from a request hook in ``APIConnectionError``. A spend cap reported
    as "Connection error" invites the operator to retry, which is the one response
    that must not follow a cap. The class is built lazily because this module keeps
    the SDK import off the module path.
    """
    global _DENIAL_ERROR_TYPE
    if _DENIAL_ERROR_TYPE is None:
        from openai import OpenAIError

        _DENIAL_ERROR_TYPE = type("ManagedCustomSpendDenied", (OpenAIError,), {})
    return _DENIAL_ERROR_TYPE(message)


def _base_url(raw: Any) -> tuple[str, bool]:
    error = ManagedCustomConnectionError("Custom connection requires a canonical HTTP(S) API base URL.")
    if not isinstance(raw, str) or not 1 <= len(raw) <= 2048 or not raw.isascii():
        raise error
    if any(ord(c) <= 32 or ord(c) == 127 or c in "\\%?#@" for c in raw):
        raise error
    try:
        url = urlsplit(raw)
        host, port = url.hostname, url.port
        if not host or url.scheme not in {"http", "https"} or port == 0:
            raise error
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        local = bool(address and address.is_loopback)
        if address is not None:
            if not local and (not address.is_global or address.is_multicast):
                raise error
            authority = f"[{address}]" if address.version == 6 else str(address)
        elif not _DOMAIN.fullmatch(host) or host.endswith((".localhost", ".local", ".internal")):
            raise error
        else:
            authority = host
        if local and port is None:
            raise error
        if not local and url.scheme != "https":
            raise error
        if port is not None and (local or port != 443):
            authority += f":{port}"
        path = url.path.removesuffix("/")
        if path and any(
            segment in {".", ".."} or not _PATH_SEGMENT.fullmatch(segment)
            for segment in path[1:].split("/")
        ):
            raise error
        if path.lower().endswith(("/chat/completions", "/responses", "/completions")):
            raise error
        return f"{url.scheme}://{authority}{path}", local
    except ValueError:
        raise error from None


def normalize_custom_connection(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping) or set(value) - _WIRE_FIELDS:
        raise ManagedCustomConnectionError("custom_connection accepts only base_url and optional api_key_env.")
    canonical, _ = _base_url(value.get("base_url"))
    result = {"base_url": canonical}
    if "api_key_env" in value:
        reference = value["api_key_env"]
        if not isinstance(reference, str) or not _ENV_NAME.fullmatch(reference):
            raise ManagedCustomConnectionError("custom_connection.api_key_env must name an account secret.")
        result["api_key_env"] = reference
    return result


def normalize_custom_model(value: Any) -> str:
    if (not isinstance(value, str) or not 1 <= len(value) <= 200 or value != value.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or value.lower().startswith("custom/")):
        raise ManagedCustomConnectionError("A nonempty, explicit custom model ID is required.")
    return value


def loopback_custom_connection_available() -> bool:
    """Whether this runtime may admit a loopback custom connection.

    One rule gates both admission and the public runtime-flags projection, so a
    client can tell the owner before they prepare a loopback endpoint instead of
    discovering the boundary only after a one-time approval round trip.
    """
    profile = get_active_capability_profile()
    return bool(profile.allow_network and profile.name == PROFILE_CLIENT_LOCAL and is_packaged_runtime())


def _configured_hosted_endpoints() -> set[str]:
    configured = json.loads(os.environ.get(ALLOWLIST_ENV, "[]"))
    if not isinstance(configured, list):
        raise ValueError
    endpoints = set()
    for entry in configured:
        endpoint, is_local = _base_url(entry)
        if is_local:
            raise ValueError
        endpoints.add(endpoint)
    return endpoints


def hosted_custom_connection_allowlist_configured() -> bool:
    """Whether this runtime allows any hosted custom HTTPS endpoint at all.

    Same rule as admission, published so a client can say the branch is closed
    before the owner prepares an endpoint and approves a plan that cannot run.
    An empty or invalid allowlist admits nothing.
    """
    try:
        return bool(_configured_hosted_endpoints())
    except ValueError:
        return False


def _admit_endpoint(connection: Mapping[str, str]) -> bool:
    url, local = _base_url(connection.get("base_url"))
    profile = get_active_capability_profile()
    if not profile.allow_network:
        raise ManagedCustomConnectionError("Custom connection is disabled by the runtime network policy.")
    if local:
        if not loopback_custom_connection_available():
            raise ManagedCustomConnectionError("Loopback custom connections require the installed client_local runtime.")
        return True
    try:
        endpoints = _configured_hosted_endpoints()
    except ValueError:
        raise ManagedCustomConnectionError("The hosted custom HTTPS allowlist is invalid.") from None
    if url not in endpoints:
        raise ManagedCustomConnectionError("The custom HTTPS base URL is not explicitly allowlisted.")
    return False


async def _read_bound_secret(db: Any, owner: UUID, connection: Mapping[str, str]) -> str | None:
    reference = connection.get("api_key_env")
    if reference is None:
        return None
    from kait_os_main.core.security.encryption import SecretEncryption
    from kait_os_main.crud.user import crud_user_executor_config

    invalid = ManagedCustomConnectionError("The account secret is missing or not bound to the exact custom base URL.")
    try:
        row = await crud_user_executor_config.get_user_config(db, owner)
        if row is None or UUID(str(row.user_id)) != owner or not row.encrypted_secrets:
            raise invalid
        metadata = (row.env_metadata or {}).get(reference) or {}
        affinity, _ = _base_url(metadata.get("base_url"))
        if affinity != connection["base_url"]:
            raise invalid
        value = SecretEncryption.decrypt_secrets(str(owner), row.encrypted_secrets).get(reference)
        # Header validation occurs here, before downstream libraries can report
        # malformed raw credential values in an exception.
        if not isinstance(value, str) or not value or not value.isascii() or any(
            not 33 <= ord(c) <= 126 for c in value
        ):
            raise invalid
        return value
    except Exception:
        raise invalid from None


async def check_custom_connection(db: Any, owner: UUID, connection: Mapping[str, str]) -> None:
    _admit_endpoint(connection)
    await _read_bound_secret(db, owner, connection)


def _guarded_http_client(owner: UUID, connection: dict[str, str]) -> httpx.AsyncClient:
    local = _admit_endpoint(connection)
    # No proxy, redirects, implicit endpoint discovery or retained idle sockets.
    # For hosted calls, the actual TCP dial checks and pins public addresses.
    limits = httpx.Limits(max_keepalive_connections=0)
    transport = (httpx.AsyncHTTPTransport(trust_env=False, limits=limits) if local else
                 PublicNetworkAsyncHTTPTransport(limits=limits))
    expected = httpx.URL(connection["base_url"] + "/chat/completions")

    async def authorize(request: httpx.Request) -> None:
        _admit_endpoint(connection)
        if request.method != "POST" or request.url != expected:
            raise ManagedCustomConnectionError("Custom client request is outside the approved endpoint.")
        # Model identity, daily estimated-value cap and approval expiry are checked
        # here, before the credential is read and before a socket exists. The
        # provider has no spend hard cap of its own, and metered_call records a
        # denial without stopping the call, so this hook is the only real stop.
        try:
            body = request.content
        except Exception:  # noqa: BLE001 — a streamed body is unverifiable, so deny
            body = None
        try:
            enforce_custom_spend_guard(connection["base_url"], body)
        except ManagedCustomSpendError as denied:
            raise denial_error(str(denied)) from None
        for name in ("authorization", "openai-organization", "openai-project", "api-key", "proxy-authorization"):
            request.headers.pop(name, None)
        if "api_key_env" in connection:
            from kait_os_main.db_models.database import AsyncSessionLocal

            async with AsyncSessionLocal() as session:
                secret = await _read_bound_secret(session, owner, connection)
            request.headers["authorization"] = f"Bearer {secret}"

    return httpx.AsyncClient(
        transport=transport,
        trust_env=False,
        follow_redirects=False,
        event_hooks={"request": [authorize]},
    )


def get_llm_for_processor(processor: Any, db: Any = None) -> Any:
    """Assemble managed clients at the existing LLM factory service port."""
    raw = getattr(processor, "config", None)
    if not isinstance(raw, Mapping) or MANAGED_CONNECTION_KEY not in raw:
        from kait_os_main.services.llm.llm_factory import get_llm_for_processor as legacy_factory

        return legacy_factory(processor, db=db)

    from openai import AsyncOpenAI

    from kait_os_main.core.llm_direct import DirectLLM
    from kait_os_main.core.llm_direct.providers.custom.provider import CustomProvider
    from kait_os_main.core.llm_direct.providers.registry import get_provider_registry

    marker = raw[MANAGED_CONNECTION_KEY]
    try:
        if raw.get("provider") != "custom" or not isinstance(marker, Mapping) or set(marker) != {"owner_user_id", "connection"}:
            raise ValueError
        owner = UUID(str(processor.user_id))
        if marker["owner_user_id"] != str(owner):
            raise ValueError
        connection = normalize_custom_connection(marker["connection"])
        model = normalize_custom_model(raw.get("model"))
    except (AttributeError, TypeError, ValueError):
        raise ManagedCustomConnectionError("Managed custom connection owner or configuration is invalid.") from None
    _admit_endpoint(connection)
    # Static misconfiguration is caught at assembly, where the error can name the
    # problem. A wrong model ID is the largest financial risk on this connection:
    # the same key opens models priced 18x to 57x higher.
    governed = policy_for(connection["base_url"])
    if governed is not None:
        allowed = governed.get("allowed_models")
        if not isinstance(allowed, list) or model not in allowed:
            raise ManagedCustomConnectionError(
                "The configured model is not on this connection's allowlist."
            )
    # The existing stock Direct adapter constructs its client without I/O and
    # sends both invoke and stream through .client. Bind only that exact adapter
    # before exposing it, with a separate SDK client and no pool credential.
    try:
        registry = get_provider_registry()
        manifest = registry.get_manifest("custom") or {}
        if registry.get("custom") is not CustomProvider or manifest.get("auth_mode_provider_overrides"):
            raise ValueError
        # The legacy factory normalizes the stored reasoning block (enabled/
        # show_reasoning/effort) before the provider sees it. This path used to
        # forward the raw block, so a live config shaped {"effort": "xhigh"}
        # reached ReasoningMapper with no toggle and shipped no effort at all.
        from kait_os_main.services.llm.llm_factory import _build_reasoning_config

        adapter_config = {key: raw[key] for key in ("reasoning_profile", "reasoning") if key in raw}
        normalized_reasoning = _build_reasoning_config(dict(raw))
        if normalized_reasoning:
            adapter_config["reasoning"] = normalized_reasoning
        llm = DirectLLM(
            "custom", model, api_key=_SDK_PLACEHOLDER, base_url=connection["base_url"],
            max_retries=0, **adapter_config,
        )
        if type(llm.provider) is not CustomProvider or not isinstance(llm.provider.client, AsyncOpenAI):
            raise ValueError
        llm.provider.client = AsyncOpenAI(
            api_key=_SDK_PLACEHOLDER,
            base_url=connection["base_url"],
            organization="",
            project="",
            max_retries=0,
            timeout=llm.provider.client.timeout,
            http_client=_guarded_http_client(owner, connection),
        )
    except Exception:
        raise ManagedCustomConnectionError("The guarded custom runtime client is unavailable.") from None
    return llm
