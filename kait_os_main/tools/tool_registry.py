# 파일명: tools/tool_registry.py

import hashlib
import json
import logging
from collections.abc import MutableMapping
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterable, cast

from kait_os_main.config.provider_contract import is_unsafe_provider
from kait_os_main.core.common.registry_base import RegistryBase
from kait_os_main.core.config_modules.lazy_loading import USE_LAZY_LOADING
from kait_os_main.core.llm_direct.utils import sanitize_tool_schema_for_model
from kait_os_main.tools.lazy_tool_registry import lazy_registry
from kait_os_main.utils.json_utils import clone_json_value

from .tool_aliases import resolve_tool_lookup_candidates

from .tool_visibility import is_public_tool_manual, is_public_tool_metadata
from .tool_registry_factory import StructuredTool
from .tool_registry_factory import create_tool_from_manual as _create_tool_from_manual_impl
from .tool_registry_loader import (
    load_direct_tools_into_registry as _load_direct_tools_into_registry_impl,
)
from .tool_registry_loader import (
    load_utcp_manuals_from_disk as _load_utcp_manuals_from_disk_impl,
)
from .tool_registry_loader import register_utcp_manuals as _register_utcp_manuals_impl
from .tool_registry_request import merge_user_utcp_manuals as _merge_user_utcp_manuals_impl
from .tool_registry_request import (
    seed_request_user_utcp_manuals_for_names as _seed_request_user_utcp_manuals_for_names_impl,
)
from .tool_registry_request import set_request_custom_tools as _set_request_custom_tools_impl

logger = logging.getLogger(__name__)

# 상수 공유 (중복 정의 방지)
# 보안 정책 서비스 임포트
_is_unsafe_provider = is_unsafe_provider

# NOTE: 호환성 목적으로 export는 유지하되, SSOT는 core.config_modules.lazy_loading이다.
logger.debug("[ToolRegistry] Lazy loading mode: %s", "enabled" if USE_LAZY_LOADING else "disabled")


class ToolRegistry(RegistryBase[dict]):
    """
    Global Tool Registry (Facade for Lazy and User tools)
    Standardized according to RegistryBase pattern.
    """

    _base_class = dict

    def _get_discovery_paths(self) -> list[Path]:
        return []

    def __init__(self):
        super().__init__()
        # Global storage for loaded UTCP manuals
        if not hasattr(self, "utcp_manuals"):
            self.utcp_manuals = {}
        self._complete_init()


def _get_registry() -> ToolRegistry:
    return ToolRegistry.get_instance()


class _UtcpManualsProxy(MutableMapping[str, dict[str, Any]]):
    """SSOT proxy that always points to current singleton registry data."""

    def _mapping(self) -> dict[str, dict[str, Any]]:
        return _get_registry().utcp_manuals

    def __getitem__(self, key: str) -> dict[str, Any]:
        return self._mapping()[key]

    def __setitem__(self, key: str, value: dict[str, Any]) -> None:
        self._mapping()[key] = value

    def __delitem__(self, key: str) -> None:
        del self._mapping()[key]

    def __iter__(self):
        return iter(self._mapping())

    def __len__(self) -> int:
        return len(self._mapping())

    def clear(self) -> None:  # type: ignore[override]
        self._mapping().clear()

    def copy(self) -> dict[str, dict[str, Any]]:
        return dict(self._mapping())


# 글로벌 레지스트리 인스턴스
_registry = _get_registry()

# Backward compatibility (Global dict sharing the same object)
utcp_manuals: MutableMapping[str, dict[str, Any]] = _UtcpManualsProxy()

# 중요: mutable default(dict)를 ContextVar default로 두면 컨텍스트 간 오염 위험이 있습니다.
_request_manuals_var: ContextVar[dict[str, dict[str, Any]] | None] = ContextVar(
    "kait_request_utcp_manuals",
    default=None,
)

REQUEST_UTCP_MANUAL_SNAPSHOT_FILTER_KEY = "_utcp_request_manual_snapshot"
REQUEST_UTCP_MANUAL_SNAPSHOT_SIZE_FILTER_KEY = "_utcp_request_manual_snapshot_size"
REQUEST_UTCP_USER_TOOL_COUNT_FILTER_KEY = "_utcp_request_user_tool_count"
REQUEST_UTCP_MANUAL_SNAPSHOT_FINGERPRINT_FILTER_KEY = "_utcp_request_manual_snapshot_fingerprint"
REQUEST_UTCP_MANUAL_FILTER_PARAM_KEYS = (
    REQUEST_UTCP_MANUAL_SNAPSHOT_FILTER_KEY,
    REQUEST_UTCP_MANUAL_SNAPSHOT_SIZE_FILTER_KEY,
    REQUEST_UTCP_USER_TOOL_COUNT_FILTER_KEY,
    REQUEST_UTCP_MANUAL_SNAPSHOT_FINGERPRINT_FILTER_KEY,
)


def _normalize_tool_names_for_snapshot(names: Iterable[str] | None) -> frozenset[str] | None:
    if names is None:
        return None

    normalized: set[str] = set()
    for name in names:
        if not isinstance(name, str):
            continue
        for candidate in resolve_tool_lookup_candidates(name):
            candidate_name = str(candidate).strip()
            if candidate_name:
                normalized.add(candidate_name)

    return frozenset(sorted(normalized))


def set_request_utcp_manuals(manuals: dict[str, dict[str, Any]] | None) -> None:
    try:
        _request_manuals_var.set(dict(manuals or {}))
    except Exception as e:
        logger.error("[UTCP] Failed to set request manuals: %s", e, exc_info=True)
        _request_manuals_var.set(None)


def _peek_request_utcp_manuals() -> dict[str, dict[str, Any]]:
    try:
        value = _request_manuals_var.get()
        return value if isinstance(value, dict) else {}
    except Exception as e:
        logger.debug("[UTCP] Failed to peek request manuals (likely no context): %s", e)
        return {}


def clear_request_utcp_manuals() -> None:
    """요청 스코프 UTCP 매뉴얼 초기화."""
    _request_manuals_var.set(None)


def get_request_utcp_manuals() -> dict[str, dict[str, Any]]:
    return dict(_peek_request_utcp_manuals())


def _is_user_tool_manual(manual: Any) -> bool:
    return isinstance(manual, dict) and manual.get("_source") == "user_tool"


def has_request_user_utcp_manuals() -> bool:
    """Return whether the current request scope already contains user-tool manuals.

    This deliberately checks the canonical user-tool marker instead of treating a
    non-empty request registry as user-tool preload evidence. Request scope can
    also contain custom tools or frozen system manuals, and those must not suppress
    the GraphExecutor's defensive DB seed across async/task boundaries.
    """
    return any(_is_user_tool_manual(manual) for manual in _peek_request_utcp_manuals().values())


def count_user_utcp_manuals(manuals: dict[str, dict[str, Any]] | None) -> int:
    if not isinstance(manuals, dict):
        return 0
    return sum(1 for manual in manuals.values() if _is_user_tool_manual(manual))


def _request_manual_snapshot_fingerprint(manuals: dict[str, dict[str, Any]]) -> str:
    digest_rows: list[dict[str, Any]] = []
    for name in sorted(str(key) for key in manuals.keys()):
        manual = manuals.get(name)
        metadata = manual.get("metadata") if isinstance(manual, dict) and isinstance(manual.get("metadata"), dict) else {}
        digest_rows.append(
            {
                "name": name,
                "source": manual.get("_source") if isinstance(manual, dict) else None,
                "tool_id": manual.get("_tool_id") if isinstance(manual, dict) else None,
                "connector_id": metadata.get("connector_id"),
            }
        )
    payload = json.dumps(digest_rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def build_request_utcp_manual_filter_params() -> dict[str, Any]:
    """Copy request-scoped UTCP manuals into explicit graph filter params.

    ContextVars can be lost across stream/ARQ/task boundaries.  This payload is
    the explicit handoff used by GraphExecutor to restore preflight user/custom
    manuals without repeating the database user-tool load.
    """
    manuals = get_request_utcp_manuals()
    if not manuals:
        return {}
    snapshot = cast(dict[str, dict[str, Any]], clone_json_value(manuals))
    if not snapshot:
        return {}
    return {
        REQUEST_UTCP_MANUAL_SNAPSHOT_FILTER_KEY: snapshot,
        REQUEST_UTCP_MANUAL_SNAPSHOT_SIZE_FILTER_KEY: len(snapshot),
        REQUEST_UTCP_USER_TOOL_COUNT_FILTER_KEY: count_user_utcp_manuals(snapshot),
        REQUEST_UTCP_MANUAL_SNAPSHOT_FINGERPRINT_FILTER_KEY: _request_manual_snapshot_fingerprint(snapshot),
    }


def _coerce_manual_snapshot(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict):
        return {}
    snapshot: dict[str, dict[str, Any]] = {}
    for name, manual in value.items():
        if not isinstance(manual, dict):
            continue
        snapshot[str(name)] = cast(dict[str, Any], clone_json_value(manual))
    return snapshot


def restore_request_utcp_manuals_from_filter_params(
    *,
    filter_params: dict[str, Any] | None = None,
    request_input_data: dict[str, Any] | None = None,
) -> tuple[int, int]:
    """Restore request manuals from explicit graph handoff carriers.

    Returns ``(manual_count, user_tool_count)``.  The first valid carrier wins;
    filter params are preferred because they are the ContextBuilder/runtime
    handoff owner for preflight snapshots.
    """
    for carrier in (filter_params, request_input_data):
        if not isinstance(carrier, dict):
            continue
        snapshot = _coerce_manual_snapshot(carrier.get(REQUEST_UTCP_MANUAL_SNAPSHOT_FILTER_KEY))
        if not snapshot:
            continue
        set_request_utcp_manuals(snapshot)
        return len(snapshot), count_user_utcp_manuals(snapshot)
    return 0, 0


def _peek_runtime_utcp_manuals() -> dict[str, dict[str, Any]]:
    try:
        from kait_os_main.tools.tool_context import get_tool_execution_context

        tool_context = get_tool_execution_context()
        snapshot = tool_context.get("utcp_manual_snapshot") if isinstance(tool_context, dict) else None
        return snapshot if isinstance(snapshot, dict) else {}
    except Exception as exc:
        logger.debug("[UTCP] Failed to peek runtime manual snapshot: %s", exc)
        return {}


def _capture_request_manual_snapshot_data(
    *,
    include_system_tools: bool = True,
    tool_names: Iterable[str] | None = None,
) -> dict[str, dict[str, Any]]:
    snapshot: dict[str, dict[str, Any]] = {}
    try:
        existing_request_manuals = _peek_request_utcp_manuals()
        if existing_request_manuals:
            snapshot.update(cast(dict[str, dict[str, Any]], clone_json_value(existing_request_manuals)))
    except Exception as exc:
        logger.warning("[UTCP] Failed to copy existing request manuals for snapshot: %s", exc)

    if include_system_tools:
        normalized = _normalize_tool_names_for_snapshot(tool_names)
        source = list(lazy_registry.metadata_registry.keys()) if normalized is None else list(sorted(normalized))

        for tool_name in source:
            if tool_name in snapshot:
                continue
            try:
                manual = lazy_registry.load_implementation(tool_name)
            except Exception as exc:
                logger.debug("[UTCP] Failed to load tool '%s' for snapshot: %s", tool_name, exc)
                continue
            if manual is None:
                continue

            if not is_public_tool_manual(manual):
                continue
            snapshot[tool_name] = cast(dict[str, Any], clone_json_value(manual))

    set_request_utcp_manuals(snapshot)
    logger.info("[UTCP] Captured request manual snapshot: %d manuals", len(snapshot))
    return snapshot


def capture_request_manual_snapshot(
    *,
    include_system_tools: bool = True,
    tool_names: Iterable[str] | None = None,
    return_snapshot: bool = False,
) -> int | tuple[int, dict[str, dict[str, Any]]]:
    """
    Freeze UTCP manuals for the current request context.

    - Existing request manuals(user/custom)을 보존
    - lazy registry의 시스템 매뉴얼을 현재 시점으로 확정
    - ``return_snapshot=True``이면 runtime context가 같은 frozen snapshot을
      재사용할 수 있게 하여 snapshot 직후의 중복 deepcopy를 피한다.
    """
    snapshot = _capture_request_manual_snapshot_data(
        include_system_tools=include_system_tools,
        tool_names=tool_names,
    )
    if return_snapshot:
        return len(snapshot), snapshot
    return len(snapshot)


def set_request_custom_tools(custom_tools: list[dict[str, Any]] | None) -> None:
    """Set custom tools for the current request (stateless approach)."""
    _set_request_custom_tools_impl(
        custom_tools,
        get_request_manuals=get_request_utcp_manuals,
        set_request_manuals=set_request_utcp_manuals,
        logger=logger,
    )


async def seed_request_user_utcp_manuals_for_names(db, user_id, tool_names: list[str]) -> int:
    """Lazy-seed only requested user-tool manuals into request scope."""
    return await _seed_request_user_utcp_manuals_for_names_impl(
        db,
        user_id,
        tool_names,
        set_request_manuals=set_request_utcp_manuals,
        is_unsafe_provider=_is_unsafe_provider,
        logger=logger,
        get_request_manuals=get_request_utcp_manuals,
    )


async def merge_user_utcp_manuals(db, user_id, ai_instance_id, processor_id: str | None = None) -> int:
    """Load user's UTCP manuals and merge them into the request-scoped snapshot."""
    return await _merge_user_utcp_manuals_impl(
        db,
        user_id,
        ai_instance_id,
        processor_id,
        set_request_manuals=set_request_utcp_manuals,
        is_unsafe_provider=_is_unsafe_provider,
        logger=logger,
        get_request_manuals=get_request_utcp_manuals,
    )


def get_utcp_manual(name: str, *, enforce_policy: bool = True) -> dict[str, Any] | None:
    """
    Get UTCP manual by name.

    Args:
        name: tool name
        enforce_policy: If True, Runtime Capability Profile may hide certain tools.
                        (Execution blocking is enforced separately in ToolExecutor)
    """
    resolved_name, manual = _resolve_utcp_manual_with_candidate(name)

    if manual and enforce_policy:
        try:
            from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
            from kait_os_main.tools.tool_policy import decide_tool_allowed

            profile = get_active_capability_profile()
            decision = decide_tool_allowed(manual, tool_name=(resolved_name or name), profile=profile)
            if not decision.allowed and profile.hide_denied_tools:
                logger.info(
                    "[UTCP] Tool hidden by profile '%s': %s (%s)",
                    profile.name,
                    (resolved_name or name),
                    decision.reason,
                )
                return None
        except Exception as e:
            # cloud_strict는 정책 계층 오류 시에도 노출 차단 (fail-closed)
            try:
                from kait_os_main.core.permissions.capability_profile import (
                    PROFILE_CLOUD_STRICT,
                    get_active_capability_profile,
                )

                profile = get_active_capability_profile()
                if profile.name == PROFILE_CLOUD_STRICT:
                    logger.warning(
                        "[UTCP] Policy evaluation failed for '%s' in cloud_strict (fail-closed): %s",
                        (resolved_name or name),
                        e,
                    )
                    return None
            except Exception:
                pass

            # 기본 프로필은 운영 안정성 우선 (fail-open)
            logger.debug("[UTCP] Policy evaluation failed for '%s': %s", (resolved_name or name), e)

    return manual


def _resolve_utcp_manual_with_candidate(name: str) -> tuple[str | None, dict[str, Any] | None]:
    """Return resolved tool name and manual (candidate-first lookup order)."""
    lookup_names = resolve_tool_lookup_candidates(name)
    request_manuals = {}
    runtime_manuals = {}
    try:
        request_manuals = get_request_utcp_manuals()
    except Exception as e:
        logger.debug("[UTCP] Error accessing request-scoped manuals for '%s': %s", name, e)
        request_manuals = {}
    runtime_manuals = _peek_runtime_utcp_manuals()

    for candidate in lookup_names:
        manual = request_manuals.get(candidate) if request_manuals else None
        if manual is None:
            manual = runtime_manuals.get(candidate) if runtime_manuals else None
        if manual is None:
            manual = lazy_registry.load_implementation(candidate)
        if manual:
            return candidate, manual

    return None, None



def register_utcp_manuals(
    manuals: dict[str, dict[str, Any]],
    *,
    source: str,
    file_paths: dict[str, str] | None = None,
    category: str | None = None,
) -> int:
    """Merge external UTCP manuals into the global registry."""
    return _register_utcp_manuals_impl(
        manuals,
        source=source,
        file_paths=file_paths,
        category=category,
        registry=_get_registry(),
        lazy_registry=lazy_registry,
    )


def load_utcp_manuals_from_disk(directory: str | None = None) -> None:
    """Load UTCP manuals from JSON files and merge into registry."""
    _load_utcp_manuals_from_disk_impl(
        registry=_get_registry(),
        lazy_registry=lazy_registry,
        is_unsafe_provider=_is_unsafe_provider,
        logger=logger,
        directory=directory,
    )


def load_direct_tools_into_registry() -> int:
    """Direct Provider들을 UTCP 도구로 로드합니다."""
    return _load_direct_tools_into_registry_impl(_get_registry(), logger, lazy_registry=lazy_registry)


# NOTE:
# - import-time side effect를 피하기 위해 reload_all()은 여기서 호출하지 않는다.
# - Tool metadata loading은 startup/tool_initialization.py 경로에서 명시적으로 수행한다.


def create_tool_from_manual(
    name: str,
    manual: dict[str, Any],
    *,
    schema_projection_mode: Any = None,
) -> StructuredTool:
    """Create a UTCP tool from manual definition."""
    return _create_tool_from_manual_impl(
        name,
        manual,
        schema_projection_mode=schema_projection_mode,
    )


def get_tools_by_names(names: list[str]) -> list[callable]:
    """Get UTCP tools by names using lazy registry."""
    if not names:
        return []

    logger.info("[get_tools_by_names] Requested tools: %s", names)

    request_manuals = get_request_utcp_manuals()
    if request_manuals:
        logger.debug("[get_tools_by_names] Request-scoped tools available: %s", list(request_manuals.keys()))
    runtime_manuals = _peek_runtime_utcp_manuals()
    if runtime_manuals:
        logger.debug("[get_tools_by_names] Runtime tool snapshot available: %s", list(runtime_manuals.keys()))

    tools: list[callable] = []
    for name in names:
        if name.endswith(".*"):
            prefix = name[:-2]
            for tool_name, metadata in lazy_registry.metadata_registry.items():
                if tool_name.startswith(prefix) and is_public_tool_metadata(metadata):
                    tools.extend(lazy_registry.convert_to_structured_tools([tool_name]))
            continue

        if name == "*":
            all_names = [
                tool_name
                for tool_name, metadata in lazy_registry.metadata_registry.items()
                if is_public_tool_metadata(metadata)
            ]
            tools.extend(lazy_registry.convert_to_structured_tools(all_names))
            continue

        resolved_name, manual = _resolve_utcp_manual_with_candidate(name)
        if manual and is_public_tool_manual(manual):
            # The callable must retain the resolved execution manual, not a schema-only projection.
            tools.append(create_tool_from_manual(resolved_name or name, manual))
        else:
            logger.debug("[get_tools_by_names] Tool not found: %s", name)

    return tools


def get_lazy_registry():
    """Backward-compatible lazy registry accessor."""
    return lazy_registry


def get_all_tool_names() -> list[str]:
    """Return all public tool names; internal dependencies stay owner-resolvable only."""
    names = {
        name
        for name, metadata in lazy_registry.metadata_registry.items()
        if is_public_tool_metadata(metadata)
    }
    for manual_map in (utcp_manuals, get_request_utcp_manuals(), _peek_runtime_utcp_manuals()):
        names.update(
            name
            for name, manual in manual_map.items()
            if is_public_tool_manual(manual)
        )
    return sorted(names)


def get_tool_definition_for_llm(
    tool_name: str,
    *,
    schema_projection_mode: Any = None,
) -> dict[str, Any] | None:
    """Return tool schema in function-calling friendly format."""
    manual = get_utcp_manual(tool_name)
    if not manual or not is_public_tool_manual(manual):
        return None

    parameters = manual.get("inputs") or manual.get("parameters") or {"type": "object", "properties": {}}
    parameters = sanitize_tool_schema_for_model(
        parameters,
        projection_mode=schema_projection_mode,
        action_contract=(manual.get("metadata") or {}).get("action_contract") if isinstance(manual.get("metadata"), dict) else None,
    )
    return {
        "type": "function",
        "function": {
            "name": tool_name,
            "description": manual.get("description", ""),
            "parameters": parameters,
        },
    }
