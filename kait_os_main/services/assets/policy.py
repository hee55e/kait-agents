"""Resource-scoped filesystem policy for asset operations."""
from __future__ import annotations

from typing import Any, Iterable

from kait_os_main.core.filesystem import FileService

from kait_os_main.services.assets.contracts import (
    AssetContractError,
    INTERNAL_SOURCE_KIND_LOCAL_PATH,
    SOURCE_KIND_ATTACHMENT_URL,
    SOURCE_KIND_DATA_URL,
    SOURCE_KIND_FILES_URL,
    SOURCE_KIND_HTTP_URL,
    SOURCE_KIND_PROFILE_UPLOAD_URL,
    SOURCE_KIND_RUNTIME_ASSET_URL,
    SOURCE_KIND_WORKSPACE_PATH,
    infer_asset_source_kind,
    parse_source_descriptor_compat,
)

_SOURCE_ACTIONS = frozenset({"ingest", "analyze", "provision", "materialize", "perceive", "deliver_result"})
_DESTINATION_ACTIONS = frozenset({"materialize"})


def _iter_sources(args: dict[str, Any]) -> Iterable[Any]:
    if args.get("source") is not None:
        yield args.get("source")
    for source in args.get("sources") or ():
        yield source
    for item in args.get("items") or ():
        if isinstance(item, dict) and item.get("source") is not None:
            yield item.get("source")


def _iter_destinations(args: dict[str, Any]) -> Iterable[Any]:
    if args.get("destination") is not None:
        yield args.get("destination")
    for item in args.get("items") or ():
        if isinstance(item, dict) and item.get("destination") is not None:
            yield item.get("destination")


def _infer_untyped_source_kind(value: str) -> str:
    try:
        inferred = infer_asset_source_kind(value)
    except AssetContractError:
        return INTERNAL_SOURCE_KIND_LOCAL_PATH
    return INTERNAL_SOURCE_KIND_LOCAL_PATH if inferred == SOURCE_KIND_WORKSPACE_PATH else inferred


def _source_kind_and_value(source: Any) -> tuple[str, str | None]:
    descriptor_state, explicit_kind, value = parse_source_descriptor_compat(source)
    if descriptor_state == "invalid":
        return INTERNAL_SOURCE_KIND_LOCAL_PATH, str(source).strip() or None
    if explicit_kind:
        if explicit_kind not in {
            INTERNAL_SOURCE_KIND_LOCAL_PATH,
            SOURCE_KIND_WORKSPACE_PATH,
            SOURCE_KIND_ATTACHMENT_URL,
            SOURCE_KIND_FILES_URL,
            SOURCE_KIND_RUNTIME_ASSET_URL,
            SOURCE_KIND_HTTP_URL,
            SOURCE_KIND_PROFILE_UPLOAD_URL,
            SOURCE_KIND_DATA_URL,
        }:
            return INTERNAL_SOURCE_KIND_LOCAL_PATH, value
        return explicit_kind, value
    if not value:
        return "", None
    return _infer_untyped_source_kind(value), value


def _source_uses_local_filesystem(source: Any) -> bool:
    kind, _value = _source_kind_and_value(source)
    return kind in {INTERNAL_SOURCE_KIND_LOCAL_PATH, SOURCE_KIND_WORKSPACE_PATH}


def _destination_uses_local_filesystem(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def call_uses_local_filesystem(args: dict[str, Any]) -> bool:
    action = str(args.get("action") or "").strip().lower()
    if action in _SOURCE_ACTIONS and any(_source_uses_local_filesystem(v) for v in _iter_sources(args)):
        return True
    if action in _DESTINATION_ACTIONS and any(_destination_uses_local_filesystem(v) for v in _iter_destinations(args)):
        return True
    return False


def iter_local_filesystem_claims(args: dict[str, Any]) -> Iterable[tuple[str, str, bool]]:
    action = str(args.get("action") or "").strip().lower()
    if action in _SOURCE_ACTIONS:
        for source in _iter_sources(args):
            if not _source_uses_local_filesystem(source):
                continue
            kind, value = _source_kind_and_value(source)
            if not value:
                continue
            yield value, "read", kind == SOURCE_KIND_WORKSPACE_PATH
    if action in _DESTINATION_ACTIONS:
        for destination in _iter_destinations(args):
            if isinstance(destination, str) and destination.strip():
                raw = destination.strip()
                yield raw, "write", True


async def admit_local_filesystem_resources(
    args: dict[str, Any],
    context: dict[str, Any],
) -> None:
    file_service = FileService.from_context(context)
    for raw_path, operation, default_to_allowed in iter_local_filesystem_claims(args):
        await file_service.admit_path(
            raw_path,
            default_to_allowed=default_to_allowed,
            operation=operation,
        )
