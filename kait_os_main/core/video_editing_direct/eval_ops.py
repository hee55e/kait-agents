from __future__ import annotations

from pathlib import Path
from typing import Any

from .formatting import coerce_path as _path
from .formatting import coerce_project_path as _project_path
from .contracts import VideoEditingError


class EvalOperationsMixin:
    def _self_eval(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._project_dir(params)
        output = _path(params.get("output") or params.get("video") or params.get("rendered_video"), field="output") or project_dir / "preview.mp4"
        issues: list[dict[str, Any]] = []
        views: list[str] = []
        overlay_checks: list[dict[str, Any]] = []
        if not output.exists():
            issues.append({"code": "rendered_output_missing", "path": str(output)})
        else:
            probe = self._probe(output, fail_closed=False)
            if not probe.get("available"):
                issues.append({"code": "probe_failed", "detail": probe})
            try:
                edl = self._load_edl(params, project_dir)
                expected_duration = sum(max(0.0, float(item.get("end") or 0.0) - float(item.get("start") or 0.0)) for item in edl.get("ranges") or [])
                actual_duration = float((probe.get("format") or {}).get("duration") or 0.0) if probe.get("available") else 0.0
                tolerance = max(0.5, expected_duration * 0.1)
                if expected_duration > 0 and actual_duration > 0 and abs(actual_duration - expected_duration) > tolerance:
                    issues.append({
                        "code": "duration_mismatch",
                        "expected_duration": round(expected_duration, 3),
                        "actual_duration": round(actual_duration, 3),
                        "tolerance": round(tolerance, 3),
                    })
                offset = 0.0
                for item in list(edl.get("ranges") or [])[:-1][: int(params.get("max_boundaries") or 50)]:
                    offset += max(0.0, float(item.get("end") or 0.0) - float(item.get("start") or 0.0))
                    view = project_dir / "verify" / f"rendered_boundary_{offset:.2f}.png"
                    self._timeline_png(output, max(0.0, offset - 1.5), offset + 1.5, view, transcript=None, n_frames=8)
                    views.append(str(view))
                overlay_checks = self._overlay_alignment_checks(edl, project_dir=project_dir, rendered_output=output, max_views=int(params.get("max_overlay_views") or 20))
                for check in overlay_checks:
                    if not check.get("ok"):
                        issues.append({"code": "overlay_alignment_issue", "detail": check})
            except VideoEditingError as exc:
                issues.append({"code": exc.error_code, "message": str(exc), "detail": exc.detail})
        return {
            "project_dir": str(project_dir),
            "rendered_video": str(output),
            "passed": not issues,
            "issues": issues,
            "timeline_view_paths": views,
            "overlay_checks": overlay_checks,
            "note": "Structural self-eval creates boundary/overlay evidence; reviewing intelligence should inspect returned PNGs for aesthetic defects.",
        }

    def _overlay_alignment_checks(self, edl: dict[str, Any], *, project_dir: Path, rendered_output: Path, max_views: int) -> list[dict[str, Any]]:
        checks: list[dict[str, Any]] = []
        overlays = list(edl.get("overlays") or [])
        for idx, overlay in enumerate(overlays):
            path = _project_path(
                overlay.get("path") or overlay.get("source") or overlay.get("asset_path"),
                field="overlay.path",
                project_dir=project_dir,
                extra_roots=(project_dir / "animations",),
            )
            exists = bool(path and path.exists())
            start = float(overlay.get("start") or 0.0)
            end = float(overlay.get("end") or 0.0)
            ok = exists and end > start
            evidence: list[str] = []
            if rendered_output.exists() and ok and idx < max_views:
                for marker_name, marker in (("start", start), ("end", end)):
                    view = project_dir / "verify" / f"overlay_{idx:02d}_{marker_name}_{marker:.2f}.png"
                    self._timeline_png(rendered_output, max(0.0, marker - 1.0), marker + 1.0, view, transcript=None, n_frames=6)
                    evidence.append(str(view))
            checks.append({
                "index": idx,
                "ok": ok,
                "path": str(path) if path else None,
                "exists": exists,
                "start": start,
                "end": end,
                "slot_id": overlay.get("slot_id"),
                "engine": overlay.get("engine"),
                "evidence_timeline_views": evidence,
            })
        return checks
