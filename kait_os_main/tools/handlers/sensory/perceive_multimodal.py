from __future__ import annotations

from typing import Any

from kait_os_main.services.assets import AssetContractError, get_assets_service


class PerceiveMultimodalError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        error_code: str | None = None,
        detail: dict[str, Any] | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.detail = dict(detail or {})
        self.status_code = status_code


async def perceive_multimodal(params: dict[str, Any], context: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    targets = params.get("targets")
    if not isinstance(targets, list) or not targets:
        raise ValueError("targets must be a non-empty array")

    payload_sources: list[dict[str, Any]] = []
    explicit_target_types: set[str] = set()
    service = get_assets_service()
    for index, target in enumerate(targets):
        if not isinstance(target, dict):
            raise ValueError(f"target[{index}] must be an object")
        source = str(target.get("source") or "").strip()
        if not source:
            raise ValueError(f"target[{index}] source is required")
        inferred_kind = service.infer_source_kind(source)
        target_type = str(target.get("type") or "auto").strip().lower()
        if target_type != "auto":
            explicit_target_types.add(target_type)
        payload_sources.append(
            {
                "kind": inferred_kind,
                "value": source,
            }
        )

    requested_target_type = next(iter(explicit_target_types)) if len(explicit_target_types) == 1 else "auto"

    try:
        result = await service.perceive(
            {
                "action": "perceive",
                "sources": payload_sources,
                "target_type": requested_target_type,
                "detail": str(params.get("detail") or "auto"),
                "max_bytes_per_source": params.get("max_bytes_per_target"),
                "max_total_bytes": params.get("max_total_bytes"),
                "download_timeout_seconds": params.get("download_timeout_seconds"),
            },
            context=context,
        )
    except AssetContractError as exc:
        raise PerceiveMultimodalError(
            str(exc),
            error_code=exc.error_code,
            detail=dict(exc.detail or {}),
            status_code=exc.status_code,
        ) from exc

    segments = result.get("segments")
    if not isinstance(segments, list) or not segments:
        raise PerceiveMultimodalError(
            "No target could be perceived",
            error_code="perception_failed",
            detail={"result_keys": sorted(result.keys()) if isinstance(result, dict) else None},
            status_code=400,
        )
    failures = result.get("failures") if isinstance(result, dict) else None
    if result.get("partial_success") is True or failures:
        raise PerceiveMultimodalError(
            "Some targets could not be perceived; use assets(action='perceive') for structured partial-failure output.",
            error_code="perception_partial_failure",
            detail={
                "segments": segments,
                "failures": failures if isinstance(failures, list) else [],
            },
            status_code=207,
        )
    return segments


async def look_and_listen(params: dict[str, Any], context: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    return await perceive_multimodal(params, context)


__all__ = ["PerceiveMultimodalError", "look_and_listen", "perceive_multimodal"]
