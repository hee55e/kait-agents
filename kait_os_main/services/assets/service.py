from __future__ import annotations

import re
from functools import lru_cache
from pathlib import PurePosixPath
from typing import Any

from .analyze import analyze_asset
from .contracts import (
    DEFAULT_ASSET_IMPORT_SUBDIR,
    DELIVERY_SIGNED_URL,
    INTERNAL_SOURCE_KIND_LOCAL_PATH,
    MAX_ASSET_DELIVERY_BYTES,
    SOURCE_KIND_ATTACHMENT_URL,
    SOURCE_KIND_FILES_URL,
    SOURCE_KIND_RUNTIME_ASSET_URL,
    SOURCE_KIND_WORKSPACE_PATH,
    AssetContractError,
    ensure_analysis_profiles,
    ensure_delivery_type,
    infer_asset_source_kind,
    parse_asset_uri,
    parse_source_descriptor_compat,
)
from .ingest import (
    export_attachment_to_workspace_via_assets,
    ingest_asset,
    materialize_asset,
    persist_resolved_asset_to_files,
    preflight_asset_persistence,
)
from .perceive import perceive_asset_sources
from .provision import provision_asset
from .source_resolver import resolve_source

_ALLOWED_PROVISION_SOURCE_KINDS = {
    SOURCE_KIND_RUNTIME_ASSET_URL,
    SOURCE_KIND_FILES_URL,
    SOURCE_KIND_ATTACHMENT_URL,
    SOURCE_KIND_WORKSPACE_PATH,
    INTERNAL_SOURCE_KIND_LOCAL_PATH,
}

_ALLOWED_FIELDS_BY_ACTION: dict[str, set[str]] = {
    "ingest": {"action", "source"},
    "analyze": {"action", "source", "profiles"},
    "provision": {"action", "source", "delivery", "consumer", "expires_in_seconds"},
    "materialize": {"action", "source", "items", "destination", "overwrite"},
    "perceive": {
        "action",
        "source",
        "sources",
        "target_type",
        "detail",
        "max_bytes_per_source",
        "max_total_bytes",
        "download_timeout_seconds",
        "contact_sheet",
        "video_window",
        "pages",
    },
}

_SOURCE_DESCRIPTOR_FIELDS = frozenset({"kind", "value"})

MAX_MATERIALIZE_BATCH_ITEMS = 20
_MATERIALIZE_ITEM_FIELDS = frozenset({"source", "destination", "overwrite"})

_WINDOWS_ABSOLUTE_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
_WSL_ABSOLUTE_PATH_RE = re.compile(r"^/mnt/[A-Za-z](?:/|$)")
_CONTENT_HASH_LOCATOR_RE = re.compile(r"^sha256:[0-9a-fA-F]{64}$")

_EXTENSIONLESS_DESTINATION_MODE_DIRECTORY = "directory"
_EXTENSIONLESS_DESTINATION_MODE_FILENAME = "filename"


class AssetsService:
    @staticmethod
    def _reject_content_hash_locator(source_value: str) -> None:
        normalized = str(source_value or "").strip()
        if not _CONTENT_HASH_LOCATOR_RE.fullmatch(normalized):
            return
        raise AssetContractError(
            "content_hash is integrity metadata, not an asset locator",
            error_code="content_hash_not_a_locator",
            detail={
                "content_hash": normalized,
                "supported_locators": ["assets://...", "/files/...", "runtime asset URL", "local/workspace path"],
            },
        )

    @staticmethod
    def _reject_unexpected_fields(action: str, params: dict[str, Any]) -> None:
        allowed = _ALLOWED_FIELDS_BY_ACTION.get(action)
        if not allowed:
            return
        unexpected = sorted(key for key in params.keys() if key not in allowed)
        if unexpected:
            raise AssetContractError(
                f"Unexpected arguments for action '{action}': {unexpected}",
                error_code="invalid_arguments",
                detail={
                    "action": action,
                    "unexpected_fields": unexpected,
                    "allowed_fields": sorted(allowed),
                },
            )

    @staticmethod
    def _looks_like_absolute_local_path(source: str) -> bool:
        raw = str(source or "").strip()
        if not raw:
            return False
        lowered = raw.lower()
        if lowered.startswith(("http://", "https://", "data:", "assets://")):
            return False
        if raw.startswith("/files/") or raw.startswith("/api/v1/"):
            return False
        if lowered.startswith("file://"):
            return True
        if raw.startswith("\\\\"):
            return True
        if _WINDOWS_ABSOLUTE_PATH_RE.match(raw):
            return True
        if _WSL_ABSOLUTE_PATH_RE.match(raw):
            return True
        return raw.startswith("/")

    @classmethod
    def _normalize_explicit_source_kind(cls, source_kind: str, source_value: str) -> str:
        normalized_kind = str(source_kind or "").strip()
        if normalized_kind == SOURCE_KIND_WORKSPACE_PATH and cls._looks_like_absolute_local_path(source_value):
            return INTERNAL_SOURCE_KIND_LOCAL_PATH
        return normalized_kind

    @staticmethod
    def _parse_json_string_source_descriptor(source: str) -> dict[str, Any] | None:
        """Project the contracts-owned exact {kind, value} compatibility grammar."""
        raw = str(source or "").strip()
        if not raw.startswith("{"):
            return None
        descriptor_state, kind, value = parse_source_descriptor_compat(raw)
        if descriptor_state == "plain":
            return None
        if descriptor_state == "invalid" or value is None:
            raise AssetContractError(
                "source JSON descriptor must contain a non-empty string value and optional string kind",
                error_code="invalid_source",
                detail={"source": "json_descriptor"},
            )
        descriptor: dict[str, Any] = {"value": value}
        if kind:
            descriptor["kind"] = kind
        return descriptor

    @staticmethod
    def _parse_destination_path_string(
        raw_path: str,
        *,
        extensionless_mode: str = _EXTENSIONLESS_DESTINATION_MODE_DIRECTORY,
    ) -> tuple[str | None, str | None]:
        normalized = str(raw_path or "").strip().replace("\\", "/")
        if not normalized or normalized in {".", "./"}:
            return None, None

        treat_as_dir = normalized.endswith("/")
        normalized = normalized.rstrip("/")
        if not normalized:
            return None, None

        pure_path = PurePosixPath(normalized)
        name = pure_path.name
        if treat_as_dir or not name:
            return normalized, None

        if extensionless_mode == _EXTENSIONLESS_DESTINATION_MODE_DIRECTORY and not PurePosixPath(name).suffix:
            return normalized, None
        if extensionless_mode != _EXTENSIONLESS_DESTINATION_MODE_FILENAME and extensionless_mode != _EXTENSIONLESS_DESTINATION_MODE_DIRECTORY:
            raise ValueError(f"Unsupported extensionless destination mode: {extensionless_mode}")

        parent = str(pure_path.parent)
        if parent in {"", "."}:
            parent = "."
        return parent, name

    @staticmethod
    def _coerce_bool(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)

    @classmethod
    def _normalize_destination(
        cls,
        destination: Any,
        *,
        default_workspace_dir: str,
        overwrite: Any = None,
        extensionless_mode: str = _EXTENSIONLESS_DESTINATION_MODE_DIRECTORY,
    ) -> dict[str, Any]:
        normalized: dict[str, Any] = {
            "workspace_dir": default_workspace_dir,
        }

        if destination in (None, ""):
            if overwrite not in (None, ""):
                normalized["overwrite"] = cls._coerce_bool(overwrite)
            return normalized

        if not isinstance(destination, str):
            raise AssetContractError(
                "destination must be a filesystem path string",
                error_code="invalid_destination",
                detail={"expected": "string"},
            )

        workspace_dir, filename = cls._parse_destination_path_string(
            destination,
            extensionless_mode=extensionless_mode,
        )
        if workspace_dir:
            normalized["workspace_dir"] = workspace_dir
        if filename:
            normalized["filename"] = filename
        if overwrite not in (None, ""):
            normalized["overwrite"] = cls._coerce_bool(overwrite)
        return normalized

    @classmethod
    def _normalize_source_value_kind(cls, source_kind: str | None, source_value: str) -> tuple[str, str]:
        normalized_value = str(source_value or "").strip()
        if not normalized_value:
            raise AssetContractError("source.value is required", error_code="invalid_source")
        cls._reject_content_hash_locator(normalized_value)

        asset_uri = parse_asset_uri(normalized_value)
        if asset_uri is not None:
            return asset_uri

        normalized_kind = str(source_kind or "").strip()
        if not normalized_kind:
            normalized_kind = cls.infer_source_kind(normalized_value)
        else:
            normalized_kind = cls._normalize_explicit_source_kind(normalized_kind, normalized_value)
        return normalized_kind, normalized_value

    @classmethod
    def _normalize_source_descriptor(cls, source: Any) -> dict[str, Any]:

        if isinstance(source, dict):
            unexpected = sorted(str(key) for key in source.keys() if str(key) not in _SOURCE_DESCRIPTOR_FIELDS)
            if unexpected:
                raise AssetContractError(
                    "source only accepts kind and value",
                    error_code="invalid_source",
                    detail={"unexpected_fields": unexpected, "allowed_fields": sorted(_SOURCE_DESCRIPTOR_FIELDS)},
                )
        descriptor_state, raw_kind, raw_value = parse_source_descriptor_compat(source)
        if descriptor_state == "invalid":
            detail_source = "json_descriptor" if isinstance(source, str) and source.strip().startswith("{") else "descriptor"
            raise AssetContractError(
                "source descriptor must contain a non-empty string value and optional string kind",
                error_code="invalid_source",
                detail={"source": detail_source},
            )
        if descriptor_state == "plain":
            source_kind, source_value = cls._normalize_source_value_kind("", raw_value or "")
            return {"kind": source_kind, "value": source_value}
        source_kind, source_value = cls._normalize_source_value_kind(raw_kind or "", raw_value or "")
        return {"kind": source_kind, "value": source_value}

    @classmethod
    def _normalize_sources_list(cls, sources: list[Any]) -> list[dict[str, Any]]:
        normalized_sources: list[dict[str, Any]] = []
        for item in sources:
            normalized_sources.append(cls._normalize_source_descriptor(item))
        return normalized_sources

    @staticmethod
    def _normalize_expiry(value: Any) -> int | None:
        if value in (None, ""):
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise AssetContractError(
                "expires_in_seconds must be a positive integer",
                error_code="invalid_expiry",
                detail={"expires_in_seconds": value},
            )
        return value

    @classmethod
    def _preflight_validate_provision_args(cls, params: dict[str, Any]) -> None:
        cls._reject_unexpected_fields("provision", params)
        normalized_source = cls._normalize_source_descriptor(params.get("source"))
        source_kind = str(normalized_source.get("kind") or "")
        if source_kind not in _ALLOWED_PROVISION_SOURCE_KINDS:
            raise AssetContractError(
                "Provision supports managed asset references and local/workspace file paths",
                error_code="invalid_source_kind",
                detail={"source_kind": source_kind},
            )
        ensure_delivery_type(params.get("delivery") or DELIVERY_SIGNED_URL)

    async def ingest(self, params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
        self._reject_unexpected_fields("ingest", params)
        normalized_source = self._normalize_source_descriptor(params.get("source"))
        return await ingest_asset(
            source_kind=str(normalized_source.get("kind") or ""),
            source_value=str(normalized_source.get("value") or ""),
            context=context,
        )

    async def analyze(self, params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
        self._reject_unexpected_fields("analyze", params)
        profiles = params.get("profiles") or ["basic"]
        if not isinstance(profiles, list) or not profiles:
            raise AssetContractError("profiles must be a non-empty array", error_code="invalid_profiles")
        if any(not isinstance(item, str) for item in profiles):
            raise AssetContractError(
                "profiles must contain only strings",
                error_code="invalid_profiles",
                detail={"expected_items": "string"},
            )
        normalized_profiles = ensure_analysis_profiles(profiles)
        normalized_source = self._normalize_source_descriptor(params.get("source"))
        return await analyze_asset(
            source_kind=str(normalized_source.get("kind") or ""),
            source_value=str(normalized_source.get("value") or ""),
            profiles=normalized_profiles,
            context=context,
        )

    async def provision(self, params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
        self._reject_unexpected_fields("provision", params)
        expires_in_seconds = self._normalize_expiry(params.get("expires_in_seconds"))
        normalized_source = self._normalize_source_descriptor(params.get("source"))
        source_kind = str(normalized_source.get("kind") or "")
        source_value = str(normalized_source.get("value") or "")
        if source_kind not in _ALLOWED_PROVISION_SOURCE_KINDS:
            raise AssetContractError(
                "Provision supports managed asset references and local/workspace file paths",
                error_code="invalid_source_kind",
                detail={"source_kind": source_kind},
            )
        normalized_delivery = ensure_delivery_type(params.get("delivery") or DELIVERY_SIGNED_URL)
        if source_kind in {SOURCE_KIND_WORKSPACE_PATH, INTERNAL_SOURCE_KIND_LOCAL_PATH}:
            await preflight_asset_persistence(
                workspace_dir=DEFAULT_ASSET_IMPORT_SUBDIR,
                context=context,
            )
        resolved = await resolve_source(
            source_kind=source_kind,
            source_value=source_value,
            context=context,
            max_bytes=MAX_ASSET_DELIVERY_BYTES,
        )
        provision_source_kind = source_kind
        canonical_url = resolved.canonical_url
        if not canonical_url and source_kind in {SOURCE_KIND_WORKSPACE_PATH, INTERNAL_SOURCE_KIND_LOCAL_PATH}:
            persisted = await persist_resolved_asset_to_files(
                resolved,
                workspace_dir=DEFAULT_ASSET_IMPORT_SUBDIR,
                context=context,
                collision_mode="reuse_or_hash_suffix",
            )
            resolved = persisted
            provision_source_kind = SOURCE_KIND_FILES_URL
            canonical_url = persisted.canonical_url
        if not canonical_url:
            raise AssetContractError(
                "Provision requires a canonical runtime/files/attachment asset URL",
                error_code="invalid_canonical_url",
            )
        return await provision_asset(
            source_kind=provision_source_kind,
            source_value=canonical_url,
            resolved_source=resolved,
            delivery=normalized_delivery,
            consumer=str(params.get("consumer") or "").strip() or None,
            expires_in_seconds=expires_in_seconds,
            context=context,
        )

    @staticmethod
    def _batch_error_payload(*, index: int, exc: Exception) -> dict[str, Any]:
        if isinstance(exc, AssetContractError):
            return {
                "index": index,
                "error": {
                    "code": exc.error_code,
                    "message": str(exc),
                    "details": dict(exc.detail or {}),
                },
                "status_code": exc.status_code,
            }
        if isinstance(exc, PermissionError):
            return {
                "index": index,
                "error": {
                    "code": "permission_denied",
                    "message": "Permission denied",
                    "details": {"exception_type": type(exc).__name__},
                },
                "status_code": 403,
            }
        return {
            "index": index,
            "error": {
                "code": "materialize_failed",
                "message": str(exc),
                "details": {"exception_type": type(exc).__name__},
            },
            "status_code": 500,
        }

    @classmethod
    def _normalize_materialize_items(cls, params: dict[str, Any]) -> list[dict[str, Any]] | None:
        raw_items = params.get("items")
        if raw_items in (None, ""):
            return None
        if not isinstance(raw_items, list) or not raw_items:
            raise AssetContractError("items must be a non-empty array", error_code="invalid_items")
        if len(raw_items) > MAX_MATERIALIZE_BATCH_ITEMS:
            raise AssetContractError(
                f"items supports at most {MAX_MATERIALIZE_BATCH_ITEMS} materialize requests",
                error_code="too_many_items",
                detail={"max_items": MAX_MATERIALIZE_BATCH_ITEMS, "count": len(raw_items)},
            )
        normalized_items: list[dict[str, Any]] = []
        for index, item in enumerate(raw_items):
            if not isinstance(item, dict):
                raise AssetContractError(
                    "materialize item must be an object",
                    error_code="invalid_item",
                    detail={"index": index},
                )
            unexpected = sorted(str(key) for key in item if str(key) not in _MATERIALIZE_ITEM_FIELDS)
            if unexpected:
                raise AssetContractError(
                    "materialize item has unsupported fields",
                    error_code="invalid_item",
                    detail={"index": index, "unexpected_fields": unexpected, "allowed_fields": sorted(_MATERIALIZE_ITEM_FIELDS)},
                )
            if item.get("source") in (None, ""):
                raise AssetContractError(
                    "materialize item.source is required",
                    error_code="invalid_item",
                    detail={"index": index, "field": "source"},
                )
            normalized_item = dict(item)
            if normalized_item.get("destination") in (None, "") and params.get("destination") not in (None, ""):
                normalized_item["destination"] = params.get("destination")
            if normalized_item.get("overwrite") in (None, "") and params.get("overwrite") not in (None, ""):
                normalized_item["overwrite"] = params.get("overwrite")
            normalized_items.append(normalized_item)
        return normalized_items

    async def _materialize_one(self, item: dict[str, Any], *, context: dict[str, Any] | None = None) -> dict[str, Any]:
        normalized_source = self._normalize_source_descriptor(item.get("source"))
        destination = self._normalize_destination(
            item.get("destination"),
            default_workspace_dir=DEFAULT_ASSET_IMPORT_SUBDIR,
            overwrite=item.get("overwrite"),
        )
        return await materialize_asset(
            source_kind=str(normalized_source.get("kind") or ""),
            source_value=str(normalized_source.get("value") or ""),
            destination=destination,
            context=context,
        )

    async def materialize(self, params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
        self._reject_unexpected_fields("materialize", params)
        items = self._normalize_materialize_items(params)
        if items is None:
            return await self._materialize_one(params, context=context)

        materialized_items: list[dict[str, Any]] = []
        failures: list[dict[str, Any]] = []
        for index, item in enumerate(items):
            try:
                result = await self._materialize_one(item, context=context)
                materialized = result.get("materialized") if isinstance(result.get("materialized"), dict) else {}
                asset = result.get("asset") if isinstance(result.get("asset"), dict) else {}
                materialized_items.append(
                    {
                        "index": index,
                        "success": True,
                        "asset": asset,
                        "materialized": materialized,
                    }
                )
            except Exception as exc:  # per-item structured batch failure
                failures.append(self._batch_error_payload(index=index, exc=exc))

        succeeded = len(materialized_items)
        failed = len(failures)
        return {
            "success": succeeded > 0,
            "batch": {
                "kind": "materialize",
                "count": len(items),
                "succeeded": succeeded,
                "failed": failed,
                "max_items": MAX_MATERIALIZE_BATCH_ITEMS,
            },
            "materialized_items": materialized_items,
            "partial_success": bool(succeeded and failed),
            "failures": failures,
        }

    async def perceive(self, params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
        self._reject_unexpected_fields("perceive", params)
        sources = params.get("sources")
        source = params.get("source")
        if isinstance(sources, list) and sources:
            payload_sources = list(sources)
        elif source not in (None, ""):
            payload_sources = [source]
        else:
            raise AssetContractError(
                "perceive requires source or a non-empty sources array",
                error_code="invalid_sources",
            )

        normalized_sources = self._normalize_sources_list(payload_sources)
        if "video_window" in params and not isinstance(params["video_window"], dict):
            raise AssetContractError("video_window must be an object", error_code="invalid_video_window")
        return await perceive_asset_sources(
            sources=normalized_sources,
            target_type=params.get("target_type") or "auto",
            detail=params.get("detail") or "auto",
            context=context,
            max_bytes_per_source=params.get("max_bytes_per_source"),
            max_total_bytes=params.get("max_total_bytes"),
            download_timeout_seconds=params.get("download_timeout_seconds"),
            pages=params.get("pages"),
            **({"contact_sheet": params["contact_sheet"]} if "contact_sheet" in params else {}),
            **({"video_window": params["video_window"]} if "video_window" in params else {}),
        )

    async def export_attachment_to_workspace(
        self,
        *,
        source_url: str,
        destination: str,
        overwrite: bool = False,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await export_attachment_to_workspace_via_assets(
            source_url=source_url,
            destination=destination,
            overwrite=overwrite,
            context=context,
        )

    @staticmethod
    def infer_source_kind(source: str) -> str:
        raw = str(source or "").strip()
        AssetsService._reject_content_hash_locator(raw)
        inferred = infer_asset_source_kind(raw)
        if inferred == SOURCE_KIND_WORKSPACE_PATH and AssetsService._looks_like_absolute_local_path(raw):
            return INTERNAL_SOURCE_KIND_LOCAL_PATH
        return inferred


@lru_cache(maxsize=1)
def get_assets_service() -> AssetsService:
    return AssetsService()


__all__ = ["AssetsService", "get_assets_service"]
