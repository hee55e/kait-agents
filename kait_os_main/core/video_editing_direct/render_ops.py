from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from .artifacts import artifact_record, video_generation_segment
from .contracts import VideoEditingError
from .formatting import coerce_path as _path
from .formatting import coerce_project_path as _project_path
from .formatting import grade_filter as _grade
from .formatting import slug as _slug
from .process import require_success as _check
from .process import run_command as _run

_IMAGE_OVERLAY_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
_VIDEO_OVERLAY_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}


class RenderOperationsMixin:
    def _render(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._project_dir(params)
        edl = self._load_edl(params, project_dir)
        output = _path(params.get("output") or params.get("out"), field="output") or project_dir / ("preview.mp4" if params.get("preview") or params.get("draft") else "final.mp4")
        ranges = list(edl.get("ranges") or [])
        if not ranges:
            raise VideoEditingError("EDL has no ranges", error_code="invalid_edl")
        if params.get("strict_cut_validation") is not False:
            cut_issues = self._validate_edl_cut_boundaries(edl, project_dir)
            if cut_issues:
                raise VideoEditingError(
                    "EDL cut boundary falls inside transcript word timing",
                    error_code="invalid_cut_boundary",
                    detail={"issues": cut_issues},
                )
        segments = []
        for idx, item in enumerate(ranges):
            source_name = str(item.get("source") or "")
            source = self._source_from_edl(source_name, edl, project_dir)
            start = float(item.get("start") or 0.0)
            end = float(item.get("end") or 0.0)
            if end <= start:
                raise VideoEditingError("EDL range end must be greater than start", error_code="invalid_edl_range", detail={"index": idx, "range": item})
            seg = project_dir / "clips_graded" / f"seg_{idx:03d}_{_slug(source_name)}.mp4"
            scale = "scale=1280:-2" if params.get("draft") else "scale=1920:-2"
            vf = ",".join([part for part in (scale, _grade(item.get("grade", edl.get("grade", "auto")))) if part])
            dur = end - start
            fade_out = max(0.0, dur - 0.03)
            af = f"afade=t=in:st=0:d=0.03,afade=t=out:st={fade_out:.3f}:d=0.03"
            res = _run(["ffmpeg", "-y", "-ss", f"{start:.3f}", "-i", str(source), "-t", f"{dur:.3f}", "-vf", vf, "-af", af, "-c:v", "libx264", "-preset", "fast", "-crf", "22" if params.get("preview") else "20", "-pix_fmt", "yuv420p", "-r", "24", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(seg)], timeout=3600)
            _check(res, name="ffmpeg segment extraction")
            segments.append(seg)
        concat = project_dir / "_concat.txt"
        concat.write_text("".join(f"file '{seg.as_posix()}'\n" for seg in segments), encoding="utf-8")
        base = project_dir / "_base_concat.mp4"
        res = _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", "-movflags", "+faststart", str(base)], timeout=3600)
        _check(res, name="ffmpeg concat")
        concat.unlink(missing_ok=True)

        warnings: list[str] = []
        render_stage = base
        overlays = list(edl.get("overlays") or [])
        overlay_path = None
        if overlays:
            candidate_overlay_path = project_dir / "_with_overlays.mp4"
            applied = self._apply_overlays(render_stage, candidate_overlay_path, overlays, project_dir=project_dir)
            if applied:
                overlay_path = candidate_overlay_path
                render_stage = candidate_overlay_path
            else:
                warnings.append("overlays were declared but no supported overlay assets were found")

        subtitle_path = None
        subtitles_enabled = bool((edl.get("subtitles") or {}).get("enabled", params.get("subtitles", False)))
        if subtitles_enabled:
            subtitle_path = project_dir / "master.srt"
            self._build_srt(edl, project_dir, subtitle_path)
            if subtitle_path.read_text(encoding="utf-8").strip():
                self._apply_subtitles_last(render_stage, output, subtitle_path)
            else:
                warnings.append("subtitles requested but no transcript words were available; copied render stage")
                shutil.copyfile(render_stage, output)
        else:
            shutil.copyfile(render_stage, output)
        try:
            duration = self._duration(output)
        except Exception:
            duration = None
        artifacts = [artifact_record(output, role="rendered_video", title=output.name)]
        if subtitle_path:
            artifacts.append(artifact_record(subtitle_path, role="subtitles", title="Master subtitles"))
        return {
            "project_dir": str(project_dir),
            "output_path": str(output),
            "base_path": str(base),
            "overlay_path": str(overlay_path) if overlay_path else None,
            "segment_paths": [str(seg) for seg in segments],
            "subtitle_path": str(subtitle_path) if subtitle_path else None,
            "warnings": warnings,
            "artifacts": artifacts,
            "studio_segments": [video_generation_segment(output, title=output.name, duration=duration)],
        }

    def _apply_overlays(self, base_path: Path, output_path: Path, overlays: list[dict[str, Any]], *, project_dir: Path) -> bool:
        supported: list[dict[str, Any]] = []
        for overlay in overlays:
            if not isinstance(overlay, dict):
                continue
            path = _project_path(
                overlay.get("path") or overlay.get("source") or overlay.get("asset_path"),
                field="overlay.path",
                project_dir=project_dir,
                extra_roots=(project_dir / "animations",),
            )
            if path is None:
                continue
            if not path.exists() or path.suffix.lower() not in (_IMAGE_OVERLAY_SUFFIXES | _VIDEO_OVERLAY_SUFFIXES):
                continue
            supported.append({**overlay, "_resolved_path": path})
        if not supported:
            return False

        cmd: list[str] = ["ffmpeg", "-y", "-i", str(base_path)]
        input_index = 1
        filters: list[str] = ["[0:v]format=rgba[base0]"]
        current_base = "base0"
        for idx, overlay in enumerate(supported, 1):
            path: Path = overlay["_resolved_path"]
            start = max(0.0, float(overlay.get("start") or overlay.get("t") or 0.0))
            duration = float(overlay.get("duration") or 0.0)
            end = float(overlay.get("end") or (start + duration if duration > 0 else start + 999999.0))
            if path.suffix.lower() in _IMAGE_OVERLAY_SUFFIXES:
                cmd.extend(["-loop", "1", "-t", f"{max(0.05, end-start):.3f}", "-i", str(path)])
            else:
                cmd.extend(["-i", str(path)])
            x = str(overlay.get("x", 0))
            y = str(overlay.get("y", 0))
            scale = overlay.get("scale")
            width = overlay.get("width")
            height = overlay.get("height")
            scale_filter = ""
            if width or height:
                scale_filter = f",scale={int(width) if width else -1}:{int(height) if height else -1}"
            elif scale:
                scale_value = float(scale)
                scale_filter = f",scale=iw*{scale_value}:ih*{scale_value}"
            filters.append(f"[{input_index}:v]setpts=PTS-STARTPTS+{start}/TB{scale_filter},format=rgba[ov{idx}]")
            filters.append(f"[{current_base}][ov{idx}]overlay=x={x}:y={y}:enable='between(t,{start:.3f},{end:.3f})':shortest=0[base{idx}]")
            current_base = f"base{idx}"
            input_index += 1
        cmd.extend(["-filter_complex", ";".join(filters), "-map", f"[{current_base}]", "-map", "0:a?", "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-c:a", "copy", "-movflags", "+faststart", str(output_path)])
        res = _run(cmd, timeout=3600)
        _check(res, name="ffmpeg overlay composition")
        return True
