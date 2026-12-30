from __future__ import annotations

from pathlib import Path
from typing import Any


from kait_os_main.core.runtime import service_ports
from .artifacts import artifact_record, video_generation_segment


def _iter_worker_output_paths(result: dict[str, Any]) -> list[Path]:
    paths: list[Path] = []
    for item in result.get("results") or []:
        if not isinstance(item, dict):
            continue
        raw = item.get("output_path")
        if raw:
            path = Path(str(raw))
            if path.exists():
                paths.append(path)
    return paths


async def enrich_overlay_worker_completion(
    result: dict[str, Any],
    *,
    context: dict[str, Any] | None = None,
    auto_ingest_assets: bool = True,
    auto_provision_assets: bool = False,
) -> dict[str, Any]:
    enriched = dict(result or {})
    output_paths = _iter_worker_output_paths(enriched)
    artifacts = [artifact_record(path, role="overlay_worker_output", title=path.name) for path in output_paths]
    studio_segments = [
        video_generation_segment(path, title=f"Overlay worker output: {path.name}")
        for path in output_paths
        if path.suffix.lower() in {".mp4", ".m4v", ".mov", ".webm"}
    ]
    asset_results: list[dict[str, Any]] = []
    provision_results: list[dict[str, Any]] = []
    if auto_ingest_assets and output_paths:
        try:
            AssetContractError = service_ports.get_asset_contract_error_type()
            service = service_ports.get_assets_service()
            for path in output_paths:
                try:
                    ingested = await service.materialize(
                        {
                            "action": "materialize",
                            "source": {"kind": "local_path", "value": str(path)},
                            "destination": f"video-editing/overlays/{path.name}",
                            "overwrite": False,
                        },
                        context=context,
                    )
                    asset_results.append({"path": str(path), **ingested})
                    asset = ingested.get("asset") if isinstance(ingested, dict) else None
                    canonical_url = asset.get("canonical_url") if isinstance(asset, dict) else None
                    if canonical_url:
                        artifacts.append({**artifact_record(path, role="overlay_worker_output", title=path.name), "canonical_url": canonical_url})
                    if auto_provision_assets and canonical_url:
                        try:
                            provisioned = await service.provision(
                                {
                                    "action": "provision",
                                    "source": {"kind": "files_url", "value": canonical_url},
                                    "delivery": "absolute_url",
                                    "consumer": "video_overlay_worker",
                                },
                                context=context,
                            )
                            provision_results.append({"path": str(path), **provisioned})
                        except AssetContractError as exc:
                            provision_results.append({"path": str(path), "success": False, "error": str(exc), "error_code": exc.error_code})
                except AssetContractError as exc:
                    asset_results.append({"path": str(path), "success": False, "error": str(exc), "error_code": exc.error_code})
        except Exception as exc:  # pragma: no cover - asset service may be unavailable in isolated runtimes
            asset_results.append({"success": False, "error": str(exc), "error_code": "asset_enrichment_failed"})
    enriched["artifacts"] = artifacts
    enriched["studio_segments"] = studio_segments
    enriched["asset_results"] = asset_results
    enriched["provision_results"] = provision_results
    return enriched
