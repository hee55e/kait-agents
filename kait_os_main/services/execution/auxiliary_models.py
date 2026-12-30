"""User-global auxiliary model connections for KAIT helper intelligence.

Ownership: this module is the execution layer's *consumer* of the existing LLM
factory port. It owns two things and nothing else:

1. ``list_auxiliary_models`` — project the calling user's saved candidate
   ``processor_type='llm'`` connections into a stable, opaque list.
2. ``invoke_auxiliary_model`` — run one bounded, tool-free Direct call on one of
   those connections.

Deliberate non-ownership:

* No graph, filter, system prompt, tool, allowed-tool, history or sampling
  parameter of the source processor is executed or copied. Only the
  authentication/model-connection whitelist in ``_ALLOWED_CONFIG_KEYS`` is
  reused.
* No main-model fallback. An unusable connection fails; it never borrows
  another model.
* Managed custom connections (``ai_manager_custom_connection``) are forwarded
  verbatim, so that owner's endpoint allowlist, spend cap and account-secret
  binding still decide admission. This module never assembles a managed client.
* Nothing here logs or returns an API key, request body, endpoint URL or a raw
  provider exception message.

Identity contract: a model id is a sha256 over the owner plus the *exact* call
config this module would hand to the factory (secrets replaced by
``fingerprint_secret``). This identifies a configured selector, not the lifetime
of the credential behind it. The runtime still owns authentication and admission.

Known limitations (documented, not hidden):

* Endpoint identity comes from ``APIKeyManager.get_base_url`` (config → env →
  base-url map) and then the provider manifest. A base URL that only exists in
  per-user credential metadata is not looked up for display. If the credential
  reports a different endpoint at assembly, the factory refuses to send.
* ``max_tokens`` is bound after assembly onto ``provider.config`` because the
  managed assembly path forwards only reasoning keys to ``DirectLLM``. This
  works for providers that read ``self.config`` at request time (custom, openai);
  a provider that snapshots its config at construction would ignore it.
* A cold catalog lists declarative candidates only. Execution needs the normal
  runtime to finish loading Direct before the side task expires.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy.future import select

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.secret_classifier import scan_value
from kait_os_main.core.llm_direct import Message
from kait_os_main.core.llm_direct.providers.registry import ProviderRegistry
from kait_os_main.core.runtime.api_key_manager import APIKeyManager
from kait_os_main.core.runtime.service_ports import get_llm_for_processor
from kait_os_main.db_models import database
from kait_os_main.db_models.cognitive_architecture import ProcessorUnit
from kait_os_main.services.llm.managed_custom_connection import MANAGED_CONNECTION_KEY
from kait_os_main.services.system.provider_manifest_catalog import llm_connection_manifests
from kait_os_main.utils.logger import fingerprint_secret, redact_sensitive_text

logger = logging.getLogger(__name__)

__all__ = [
    "AuxiliaryModelError",
    "invoke_auxiliary_model",
    "list_auxiliary_models",
    "resolve_model_connection",
]

# Bumped only when the identity material changes shape; a bump invalidates every
# previously handed-out model id instead of silently remapping it.
_IDENTITY_NAMESPACE = "kait.auxiliary.model.v2"
_MODEL_ID_PATTERN = re.compile(r"^[0-9a-f]{64}$")

# Bounds for one auxiliary call. The parent owns per-task timeout and policy;
# this layer only refuses input it cannot send as a short, single-turn request.
MAX_SYSTEM_CHARS = 4_000
MAX_TEXT_CHARS = 16_000
MAX_OUTPUT_TOKENS = 2_048
_MAX_LABEL_CHARS = 80

# Providers whose usable state depends on a runtime binding this layer does not
# own (SIWC account + runtime owner). Listing them would advertise a connection
# that cannot be invoked here.
_PROVIDER_EXCLUSIONS = frozenset({"openai-siwc"})

# Output the caller must not receive as a normal answer.
_REJECTED_FINISH_REASONS = frozenset({"length", "content_filter", "refusal", "tool_calls"})

_OAUTH_METHOD_KINDS = frozenset({"oauth", "device_code"})
_OAUTH_MODE_ALIASES = frozenset({"oauth", "device_code"})
# Nested keys the factory refuses to lift out of ``llm_provider``; mirroring that
# keeps this projection from inventing a credential the runtime would not use.
_NESTED_SENSITIVE_KEYS = frozenset({"api_key", "base_url", "api_base"})
# Placeholder the factory discards; it is not an account identity.
_PLACEHOLDER_KEY = "dummy-key"

# Authentication / model-connection keys only. Everything else on the source
# processor (tools, history, sampling, prompts) is intentionally not reused.
_ALLOWED_CONFIG_KEYS = (
    "provider",
    "model",
    "base_url",
    "api_key",
    "api_key_env",
    "auth_mode",
    "auth_method",
    "oauth_profile_id",
    "oauth_profile",
    "oauth_account_policy",
    MANAGED_CONNECTION_KEY,
)


class AuxiliaryModelError(RuntimeError):
    """Stable, input-free failure for the auxiliary model surface.

    ``code`` is the only detail callers may rely on. It never carries a provider
    message, endpoint, request body or credential.
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------


def _require_uuid(value: Any) -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        raise AuxiliaryModelError("invalid_request") from None


def _require_model_id(value: Any) -> str:
    if not isinstance(value, str):
        raise AuxiliaryModelError("unknown_model")
    normalized = value.strip().lower()
    if not _MODEL_ID_PATTERN.match(normalized):
        raise AuxiliaryModelError("unknown_model")
    return normalized


def _require_bounded_text(value: Any, *, limit: int, required: bool) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise AuxiliaryModelError("invalid_request")
    if required and not value.strip():
        raise AuxiliaryModelError("invalid_request")
    if len(value) > limit:
        raise AuxiliaryModelError("invalid_request")
    return value


def _require_max_tokens(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AuxiliaryModelError("invalid_request")
    if not 1 <= value <= MAX_OUTPUT_TOKENS:
        raise AuxiliaryModelError("invalid_request")
    return value


# ---------------------------------------------------------------------------
# Config projection (mirrors llm_factory precedence)
# ---------------------------------------------------------------------------


def _flattened(cfg: dict[str, Any]) -> dict[str, Any]:
    """Flatten ``llm_provider`` exactly as the factory does, without mutating."""
    flat = {key: value for key, value in cfg.items() if key != "llm_provider"}
    nested = cfg.get("llm_provider")
    if isinstance(nested, dict):
        for key, value in nested.items():
            if key in _NESTED_SENSITIVE_KEYS:
                continue
            if value is not None and key not in flat:
                flat[key] = value
    return flat


def _resolve_provider_model(flat: dict[str, Any]) -> tuple[str, str]:
    """Provider/model as the factory would resolve them (flat → nested → override)."""
    provider = flat.get("provider")
    provider = provider.strip().lower() if isinstance(provider, str) else ""
    raw_model = flat.get("model")
    model = raw_model.strip() if isinstance(raw_model, str) else ""
    if not model:
        override = flat.get("model_override")
        model = override.strip() if isinstance(override, str) else ""
    return provider, model


def _endpoint_is_identity_safe(raw: Any) -> bool:
    """Reject endpoints whose identity would hide part of the real target.

    Userinfo and query/fragment are dropped from any normalized identity, so a
    config that keeps them would let two different targets share one id. Such a
    connection is excluded instead.
    """
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        parts = urlsplit(raw.strip())
        hostname = parts.hostname
    except ValueError:
        return False
    if not parts.scheme or not hostname:
        return False
    if parts.scheme.lower() not in {"http", "https"}:
        return False
    if parts.username or parts.password or parts.query or parts.fragment:
        return False
    return True


def _resolve_endpoint(provider: str, flat: dict[str, Any], manifest: dict[str, Any]) -> str | None:
    """Effective endpoint via the same resolver the factory uses, then manifest."""
    explicit = flat.get("api_base") or flat.get("base_url")
    resolved = APIKeyManager.get_base_url(provider, explicit if isinstance(explicit, str) else None)
    if not resolved:
        resolved = manifest.get("default_base_url") or manifest.get("api_endpoint")
    return resolved if isinstance(resolved, str) and resolved.strip() else None


def _oauth_method_ids(manifest: dict[str, Any]) -> set[str]:
    methods = manifest.get("auth_methods")
    if not isinstance(methods, list):
        return set()
    return {
        str(method.get("id"))
        for method in methods
        if isinstance(method, dict)
        and str(method.get("kind") or "").lower() in _OAUTH_METHOD_KINDS
        and method.get("id")
    }


def _pinned_profile(policy: Any, explicit_profile: str | None) -> tuple[str | None, dict | None]:
    """Resolve a deterministic OAuth profile, or ``(None, None)`` when ambiguous."""
    if isinstance(policy, dict):
        strategy = str(policy.get("strategy") or "fixed").strip().lower()
        if strategy != "fixed":
            # Account rotates per call, so no stable id can describe it.
            return None, None
        profiles = policy.get("profiles")
        if isinstance(profiles, list):
            for entry in profiles:
                if isinstance(entry, dict) and entry.get("profile_id"):
                    return str(entry["profile_id"]), policy
        if explicit_profile:
            return explicit_profile, policy
        return None, None
    if explicit_profile:
        return explicit_profile, None
    return None, None


def _direct_call_config(
    cfg: dict[str, Any], *, registry: Any
) -> tuple[dict[str, Any], str, str] | None:
    """Build the exact whitelist config for a non-managed connection."""
    flat = _flattened(cfg)
    provider, model = _resolve_provider_model(flat)
    if not provider or not model or provider in _PROVIDER_EXCLUSIONS:
        return None
    manifest = registry.get(provider)
    if not manifest:
        return None
    canonical = str(manifest.get("provider") or provider).strip().lower()
    if canonical in _PROVIDER_EXCLUSIONS:
        return None

    call_config: dict[str, Any] = {
        key: flat[key] for key in _ALLOWED_CONFIG_KEYS if key in flat and key != MANAGED_CONNECTION_KEY
    }
    call_config["provider"] = provider
    call_config["model"] = model
    # ``api_base`` is folded into the resolved endpoint below so the executed
    # request and the identity cannot disagree.
    call_config.pop("api_base", None)

    oauth_ids = _oauth_method_ids(manifest)
    explicit_auth = bool(flat.get("auth_mode") or flat.get("auth_method"))
    auth_mode = flat.get("auth_mode") or flat.get("auth_method") or manifest.get("auth_default")
    auth_mode = str(auth_mode).strip().lower() if auth_mode else ""
    is_oauth = auth_mode in oauth_ids or auth_mode in _OAUTH_MODE_ALIASES

    if not explicit_auth and oauth_ids and not is_oauth:
        # The factory may silently switch this processor onto an OAuth account
        # when a token happens to exist, so the account is not config-determined.
        return None

    if is_oauth:
        explicit_profile = flat.get("oauth_profile_id") or flat.get("oauth_profile")
        profile, policy = _pinned_profile(
            flat.get("oauth_account_policy"),
            str(explicit_profile) if explicit_profile else None,
        )
        if not profile:
            # No deterministic account: refuse rather than impersonate one.
            return None
        call_config["oauth_profile_id"] = profile
        call_config.pop("oauth_profile", None)
        if policy is not None:
            call_config["oauth_account_policy"] = policy
    else:
        # Pin the api-key path so the real call cannot drift onto OAuth later.
        call_config.pop("oauth_account_policy", None)
        call_config.pop("oauth_profile", None)
        if auth_mode:
            call_config["auth_mode"] = auth_mode

    overrides = manifest.get("auth_mode_provider_overrides") or {}
    transport = overrides.get(auth_mode) if isinstance(overrides, dict) else None
    if transport and transport not in registry:
        return None
    endpoint = _resolve_endpoint(provider, flat, manifest)
    if endpoint is None:
        if canonical == "custom":
            # A custom endpoint without a base URL cannot be called at all.
            return None
    elif not _endpoint_is_identity_safe(endpoint):
        return None
    else:
        call_config["base_url"] = endpoint

    return call_config, canonical, model


def _managed_call_config(
    cfg: dict[str, Any], marker: Any, *, owner: UUID
) -> tuple[dict[str, Any], str, str] | None:
    """Project a managed custom connection without taking over its policy."""
    if not isinstance(marker, dict) or set(marker) != {"owner_user_id", "connection"}:
        return None
    if str(marker.get("owner_user_id") or "") != str(owner):
        return None
    connection = marker.get("connection")
    if not isinstance(connection, dict) or not set(connection) <= {"base_url", "api_key_env"}:
        return None
    base_url = connection.get("base_url")
    if not _endpoint_is_identity_safe(base_url):
        return None
    flat = _flattened(cfg)
    provider, model = _resolve_provider_model(flat)
    if provider != "custom" or not model:
        return None
    return (
        {"provider": "custom", "model": model, MANAGED_CONNECTION_KEY: dict(marker)},
        "custom",
        model,
    )


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


def _identity(owner: UUID, call_config: dict[str, Any]) -> str:
    """Stable opaque id: owner + the exact config this module would execute.

    Secrets enter only through ``fingerprint_secret``, so the id distinguishes
    accounts without carrying key material.
    """
    material: dict[str, Any] = {}
    for key in sorted(call_config):
        value = call_config[key]
        if key == "api_key":
            usable = isinstance(value, str) and value.strip() and value.strip() != _PLACEHOLDER_KEY
            if not usable:
                # The factory drops the placeholder, so a config carrying it
                # executes exactly like one without a key: same identity.
                continue
            material[key] = fingerprint_secret(value)
        else:
            material[key] = value
    blob = json.dumps(material, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(f"{_IDENTITY_NAMESPACE}\x1f{owner}\x1f{blob}".encode("utf-8")).hexdigest()


def _project(cfg: Any, *, owner: UUID, registry: Any) -> tuple[str, dict[str, Any], str, str] | None:
    """Return ``(model_id, call_config, provider, model)`` for one processor config."""
    if not isinstance(cfg, dict) or not registry:
        return None
    marker = cfg.get(MANAGED_CONNECTION_KEY)
    if MANAGED_CONNECTION_KEY in cfg and (marker is None or "custom" not in registry):
        return None
    projected = (
        _managed_call_config(cfg, marker, owner=owner)
        if marker is not None
        else _direct_call_config(cfg, registry=registry)
    )
    if projected is None:
        return None
    call_config, provider, model = projected
    if not _public_text(provider) or not _public_text(model, call_config):
        return None
    return _identity(owner, call_config), call_config, provider, model


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


def _owned_statement(owner: UUID) -> Any:
    """Owner-scoped LLM processors, without the heavy config/blob columns."""
    columns = ProcessorUnit.__table__.c
    return select(columns.name, columns.user_id, columns.config).where(
        columns.user_id == owner, columns.processor_type == "llm",
    )


def _same_user(value: Any, owner: UUID) -> bool:
    if isinstance(value, UUID):
        return value == owner
    try:
        return UUID(str(value)) == owner
    except (TypeError, ValueError):
        return False


def _public_text(raw: Any, config: dict[str, Any] | None = None) -> str:
    """Processor names and model ids are free text, not trusted UI labels."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 512:
        return ""
    if "://" in raw or any(ord(ch) < 32 for ch in raw) or scan_value(raw) or redact_sensitive_text(raw) != raw:
        return ""
    if config:
        connection = (config.get(MANAGED_CONNECTION_KEY) or {}).get("connection", config)
        for field in ("api_key", "api_key_env"):
            value = connection.get(field)
            if isinstance(value, str) and len(value) >= 4 and value in raw:
                return ""
    return raw.strip()


def _compose_label(names: list[str], display: str, disambiguator: str | None) -> str:
    """Short identifiable label; the disambiguator survives truncation."""
    primary = names[0] if names else ""
    head = f"{primary} · {display}" if primary else display
    if not disambiguator:
        if len(head) > _MAX_LABEL_CHARS:
            head = head[: _MAX_LABEL_CHARS - 1].rstrip() + "…"
        return head or display
    tail = f" · {disambiguator[:6]}"
    budget = _MAX_LABEL_CHARS - len(tail)
    if len(head) > budget:
        head = head[: budget - 1].rstrip() + "…"
    return f"{head}{tail}"


async def list_auxiliary_models(db: Any, *, user_id: UUID) -> list[dict[str, str]]:
    """List the owner's usable LLM connections as stable opaque entries.

    Each element is exactly ``{id, provider, model, label}``. ``id`` stays stable
    while a connection is unchanged and never matches a different user, endpoint,
    model or account.
    """
    owner = _require_uuid(user_id)
    result = await db.execute(_owned_statement(owner))
    # Only detached columns cross this boundary, not the request's AsyncSession.
    return await asyncio.to_thread(_list_connections, owner, result.all())


def _list_connections(owner: UUID, rows: list[Any]) -> list[dict[str, str]]:
    try:
        registry = llm_connection_manifests()
    except Exception as exc:
        logger.warning("[AuxiliaryModels] provider catalog unavailable: %s", type(exc).__name__)
        return []

    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        # Defensive re-check: a mis-scoped session must never widen the owner scope.
        if not _same_user(getattr(row, "user_id", None), owner):
            continue
        try:
            projected = _project(getattr(row, "config", None), owner=owner, registry=registry)
        except Exception as exc:  # noqa: BLE001 - one bad config must not hide the rest
            logger.debug("[AuxiliaryModels] skipping unreadable processor: %s", type(exc).__name__)
            continue
        if projected is None:
            continue
        model_id, call_config, provider, model = projected
        name = _public_text(getattr(row, "name", None), call_config)
        entry = grouped.get(model_id)
        if entry is None:
            grouped[model_id] = {
                "provider": provider,
                "model": model,
                "names": [name],
            }
        elif name and name not in entry["names"]:
            entry["names"].append(name)

    pair_counts: dict[tuple[str, str], int] = {}
    for entry in grouped.values():
        key = (entry["provider"], entry["model"])
        pair_counts[key] = pair_counts.get(key, 0) + 1

    entries: list[dict[str, str]] = []
    for model_id, entry in grouped.items():
        names = sorted((name for name in entry["names"] if name), key=lambda name: (name.casefold(), name))
        ambiguous = pair_counts[(entry["provider"], entry["model"])] > 1
        entries.append(
            {
                "id": model_id,
                "provider": entry["provider"],
                "model": entry["model"],
                "label": _compose_label(
                    names,
                    _public_text(registry[entry["provider"]].get("display_name")) or entry["provider"],
                    model_id if ambiguous else None,
                ),
            }
        )
    entries.sort(key=lambda item: (item["provider"], item["model"], item["label"], item["id"]))
    return entries


# ---------------------------------------------------------------------------
# Invocation
# ---------------------------------------------------------------------------


def _assert_runtime_user_scope(owner: UUID) -> None:
    """Refuse to run when the request-scoped runtime user is someone else.

    The factory prefers a runtime user from the tool execution context for OAuth
    and user-env lookup. Honouring a different user there would spend another
    account's credential, so this fails closed instead.
    """
    try:
        from kait_os_main.tools.tool_context import get_tool_execution_context

        context = get_tool_execution_context() or {}
    except Exception:  # noqa: BLE001 - no context means no conflicting scope
        return
    raw = context.get("user_id") if isinstance(context, dict) else None
    if raw is None:
        return
    try:
        runtime_user = UUID(str(raw))
    except (TypeError, ValueError):
        raise AuxiliaryModelError("runtime_user_scope_mismatch") from None
    if runtime_user != owner:
        raise AuxiliaryModelError("runtime_user_scope_mismatch")


async def _load_call_config(owner: UUID, model_id: str) -> tuple[dict[str, Any], str]:
    """Re-read and re-select the connection for this owner, then release the DB.

    The session closes before any client is built, so no transaction is held
    across the provider round trip.
    """
    # Only the normal runtime owner may cold-start Direct. Allow a concurrently
    # starting first turn to do so without blocking it or holding a database row.
    async with asyncio.timeout(5):
        while ProviderRegistry.initialized_instance() is None:
            await asyncio.sleep(0.1)
    async with database.AsyncSessionLocal() as session:
        result = await session.execute(_owned_statement(owner))
        rows = result.all()
    return await asyncio.to_thread(_select_connection, owner, model_id, rows)


def _select_connection(owner: UUID, model_id: str, rows: list[Any]) -> tuple[dict[str, Any], str]:
    registry = llm_connection_manifests(require_runtime=True)
    for row in rows:
        if not _same_user(getattr(row, "user_id", None), owner):
            continue
        try:
            projected = _project(getattr(row, "config", None), owner=owner, registry=registry)
        except Exception as exc:
            logger.debug("[AuxiliaryModels] skipping unreadable processor: %s", type(exc).__name__)
            continue
        if projected is not None and projected[0] == model_id:
            return projected[1], _public_text(getattr(row, "name", None), projected[1])
    raise AuxiliaryModelError("unknown_model")


def _bind_output_cap(llm: Any, limit: int) -> None:
    """Force the output cap onto the dict the provider reads at request time.

    The managed assembly path forwards only reasoning keys to ``DirectLLM``, and
    ``DirectLLM`` copies its config, so the cap has to land on
    ``provider.config`` after assembly. If that dict is not writable the call is
    refused rather than run unbounded.
    """
    provider = getattr(llm, "provider", None)
    config = getattr(provider, "config", None)
    if not isinstance(config, dict):
        raise AuxiliaryModelError("model_unavailable")
    config["max_tokens"] = limit
    config["max_output_tokens"] = limit
    if config.get("max_tokens") != limit:
        raise AuxiliaryModelError("model_unavailable")


def _assemble(call_config: dict[str, Any], *, owner: UUID, name: str, max_tokens: int) -> Any:
    """Build the Direct client through the existing factory port."""
    config = dict(call_config)
    config["reasoning"] = {"enabled": False, "show_reasoning": False}
    config["max_tokens"] = max_tokens
    config["max_retries"] = 0
    processor = SimpleNamespace(
        require_owner_credential=True,
        user_id=owner,
        name=name or "auxiliary_model",
        processor_type="llm",
        config=config,
    )
    try:
        llm = get_llm_for_processor(processor, db=None)
    except Exception as exc:  # noqa: BLE001 - provider construction is third-party
        logger.warning("[AuxiliaryModels] factory assembly failed: %s", type(exc).__name__)
        raise AuxiliaryModelError("model_unavailable") from None
    if llm is None:
        raise AuxiliaryModelError("model_unavailable")
    _bind_output_cap(llm, max_tokens)
    # Custom snapshots retries on its per-call adapter, not the shared SDK client.
    if config["provider"] == "custom" and hasattr(llm.provider, "max_retries"):
        llm.provider.max_retries = 0
    return llm


def _project_output(response: Any) -> str:
    metadata = getattr(response, "metadata", None)
    finish_reason = ""
    if isinstance(metadata, dict):
        finish_reason = str(metadata.get("finish_reason") or "").strip().lower()
    if finish_reason in _REJECTED_FINISH_REASONS:
        raise AuxiliaryModelError("output_rejected")
    if getattr(response, "tool_calls", None):
        # No tool was ever bound, so a tool call is not an auxiliary answer.
        raise AuxiliaryModelError("output_rejected")
    content = extract_text(getattr(response, "content", None))
    if not isinstance(content, str) or not content.strip():
        raise AuxiliaryModelError("empty_output")
    return content


async def invoke_auxiliary_model(
    *,
    user_id: UUID,
    model_id: str,
    system: str,
    text: str,
    max_tokens: int,
    before_send: Callable[[], Awaitable[bool]] | None = None,
) -> str:
    """Run one bounded, single-turn, tool-free call on an auxiliary connection.

    Returns the assistant text verbatim. Raises ``AuxiliaryModelError`` with a
    stable code; the message never carries a credential, request body, endpoint
    or raw provider exception.
    """
    owner = _require_uuid(user_id)
    target = _require_model_id(model_id)
    system_text = _require_bounded_text(system, limit=MAX_SYSTEM_CHARS, required=False)
    user_text = _require_bounded_text(text, limit=MAX_TEXT_CHARS, required=True)
    limit = _require_max_tokens(max_tokens)
    _assert_runtime_user_scope(owner)

    call_config, name = await _load_call_config(owner, target)
    llm = await asyncio.to_thread(_assemble, call_config, owner=owner, name=name, max_tokens=limit)
    try:
        if before_send is not None and not await before_send():
            raise AuxiliaryModelError("superseded")
        return await _send(llm, system_text, user_text)
    finally:
        # Only the managed factory replaces the pooled client with a private one.
        if MANAGED_CONNECTION_KEY in call_config:
            client = getattr(llm.provider, "client", None)
            if client is not None:
                await client.close()


async def _send(llm: Any, system_text: str, user_text: str) -> str:
    messages: list[Any] = []
    if system_text:
        messages.append(Message.system(system_text))
    messages.append(Message.user(user_text))

    try:
        response = await llm.ainvoke(messages)
    except Exception as exc:  # noqa: BLE001 - provider errors must not leak
        logger.warning("[AuxiliaryModels] provider call failed: %s", type(exc).__name__)
        raise AuxiliaryModelError("provider_failure") from None
    return _project_output(response)


async def resolve_model_connection(*, user_id: UUID, model_id: str) -> dict[str, Any]:
    """Resolve one owner-usable connection config for a session model override.

    Returns the same whitelisted call config the auxiliary surface would execute
    (provider/model/auth/endpoint only). Callers must keep it invocation-local:
    the config can carry an ``api_key`` reference and must never be persisted.
    """
    owner = _require_uuid(user_id)
    target = _require_model_id(model_id)
    call_config, _name = await _load_call_config(owner, target)
    return call_config
