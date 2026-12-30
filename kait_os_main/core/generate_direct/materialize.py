from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kait_os_main.core.runtime.service_ports import get_assets_service


class GenerateOutputMaterializeError(Exception):
    def __init__(self, message: str, *, code: str = "output_materialize_failed", detail: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail or {}


def generate_output_destination_options(options: object) -> dict[str, object] | None:
    if not isinstance(options, Mapping):
        return None
    output_options = options.get("output")
    if not isinstance(output_options, Mapping):
        return None
    destination = output_options.get("destination")
    if destination in (None, ""):
        return None
    if not isinstance(destination, str):
        raise GenerateOutputMaterializeError(
            "options.output.destination must be a workspace-relative string path",
            code="invalid_output_destination",
            detail={"field": "options.output.destination", "expected": "string"},
        )
    normalized_destination = destination.strip()
    if not normalized_destination:
        return None
    materialize_options: dict[str, object] = {"destination": normalized_destination}
    overwrite = output_options.get("overwrite")
    if overwrite not in (None, ""):
        materialize_options["overwrite"] = overwrite
    return materialize_options


def _primary_output_url(primary_output: object) -> str | None:
    if not isinstance(primary_output, Mapping):
        return None
    modality = str(primary_output.get("modality") or "").strip().upper()
    if modality == "IMAGE":
        preferred_keys = ("image_url", "url", "file_url", "canonical_url")
    elif modality == "VIDEO":
        preferred_keys = ("video_url", "url", "file_url", "canonical_url")
    elif modality in {"AUDIO", "TTS"}:
        preferred_keys = ("audio_url", "url", "file_url", "canonical_url")
    else:
        preferred_keys = ("image_url", "video_url", "audio_url", "url", "file_url", "canonical_url")
    for key in preferred_keys:
        value = primary_output.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


async def materialize_generate_output_payload(
    payload: dict[str, object],
    *,
    options: object = None,
    context: dict[str, object] | None = None,
) -> dict[str, object]:
    destination_options = generate_output_destination_options(options)
    if destination_options is None:
        return payload

    primary_output = payload.get("primary_output")
    source_url = _primary_output_url(primary_output)
    if not source_url:
        raise GenerateOutputMaterializeError(
            "generated output does not include a materializable URL",
            code="provider_output_missing",
            detail={"field": "primary_output"},
        )

    materialize_params: dict[str, Any] = {
        "action": "materialize",
        "source": source_url,
        "destination": destination_options["destination"],
    }
    if "overwrite" in destination_options:
        materialize_params["overwrite"] = destination_options["overwrite"]

    try:
        result = await get_assets_service().materialize(materialize_params, context=context)
    except Exception as exc:  # assets owns path validation/write details; GENERATE exposes compact failure
        raise GenerateOutputMaterializeError(
            "generated output could not be saved to options.output.destination",
            detail={
                "destination": destination_options["destination"],
                "source": source_url,
                "error_type": type(exc).__name__,
                "message": str(exc),
            },
        ) from exc

    if not isinstance(result, Mapping) or result.get("success") is False:
        nested_error = result.get("error") if isinstance(result, Mapping) else None
        details: dict[str, object] = {
            "destination": destination_options["destination"],
            "source": source_url,
        }
        if isinstance(nested_error, Mapping):
            details["assets_error"] = dict(nested_error)
        raise GenerateOutputMaterializeError(
            "generated output could not be saved to options.output.destination",
            detail=details,
        )

    materialized = result.get("materialized") if isinstance(result.get("materialized"), Mapping) else None
    if not materialized or not str(materialized.get("workspace_path") or "").strip():
        raise GenerateOutputMaterializeError(
            "assets materialize completed without a workspace_path",
            detail={"destination": destination_options["destination"], "source": source_url},
        )

    projected = dict(payload)
    projected["materialized"] = dict(materialized)
    return projected


__all__ = [
    "GenerateOutputMaterializeError",
    "generate_output_destination_options",
    "materialize_generate_output_payload",
]
