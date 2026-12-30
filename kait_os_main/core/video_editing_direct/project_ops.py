from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

from kait_os_main.core.system import path_provider

from .contracts import VIDEO_EXTENSIONS, VideoEditingError
from .formatting import coerce_path as _path
from .formatting import slug as _slug
from .process import require_success as _check
from .process import run_command as _run
from .serialization import write_json as _write_json

class ProjectOperationsMixin:
    def _project_dir(self, params: dict[str, Any], *, create: bool = True) -> Path:
        project_dir = _path(params.get("project_dir") or params.get("edit_dir"), field="project_dir")
        source_dir = _path(params.get("source_dir") or params.get("videos_dir"), field="source_dir")
        if project_dir is None:
            if source_dir is not None:
                project_dir = source_dir / "edit"
            else:
                root = path_provider.get_app_data_root() / "video_edit_projects"
                project_dir = root / _slug(params.get("project_id") or f"project_{uuid.uuid4().hex[:12]}")
        if create:
            for rel in ("", "transcripts", "verify", "clips_graded", "downloads", "animations"):
                (project_dir / rel).mkdir(parents=True, exist_ok=True)
        return project_dir

    def _source_dir(self, params: dict[str, Any]) -> Path | None:
        return _path(params.get("source_dir") or params.get("videos_dir"), field="source_dir")

    def _videos(self, params: dict[str, Any]) -> list[Path]:
        out: list[Path] = []
        raw = params.get("sources") or params.get("source_paths") or []
        if isinstance(raw, (str, os.PathLike)):
            raw = [raw]
        else:
            raw = list(raw) if isinstance(raw, list) else []
        single_source = params.get("source") or params.get("video") or params.get("video_path")
        if single_source:
            raw.insert(0, single_source)
        for item in raw:
            if isinstance(item, dict):
                item = item.get("path") or item.get("value") or item.get("source")
            path = _path(item, field="sources[]")
            if path is not None:
                out.append(path)
        source_dir = self._source_dir(params)
        if source_dir and source_dir.exists():
            iterator = source_dir.rglob("*") if bool(params.get("recursive", False)) else source_dir.iterdir()
            out.extend(sorted(path for path in iterator if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS))
        seen = set()
        deduped = []
        for path in out:
            key = str(path).lower()
            if key not in seen:
                seen.add(key)
                deduped.append(path)
        return deduped

    def _create_project(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._project_dir(params)
        project_md = project_dir / "project.md"
        if not project_md.exists():
            project_md.write_text("# Video edit project\n\n- contract: Ask -> confirm -> execute -> self-eval -> persist.\n", encoding="utf-8")
        return {"project_id": params.get("project_id") or project_dir.name, "project_dir": str(project_dir), "layout": {"project_md": str(project_md), "transcripts_dir": str(project_dir / "transcripts"), "takes_packed_md": str(project_dir / "takes_packed.md"), "phrase_index_json": str(project_dir / "phrase_index.json"), "edl_json": str(project_dir / "edl.json"), "verify_dir": str(project_dir / "verify")}}

    def _inventory(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._project_dir(params)
        videos = []
        for path in self._videos(params):
            item = {"name": path.name, "stem": path.stem, "path": str(path), "exists": path.exists(), "extension": path.suffix.lower(), "size_bytes": path.stat().st_size if path.exists() else None}
            if bool(params.get("probe", True)) and path.exists():
                item["probe"] = self._probe(path, fail_closed=False)
            videos.append(item)
        payload = {"project_dir": str(project_dir), "source_dir": str(self._source_dir(params)) if self._source_dir(params) else None, "videos": videos}
        _write_json(project_dir / "inventory.json", payload)
        return payload

    def _probe(self, path: Path, *, fail_closed: bool) -> dict[str, Any]:
        cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration,bit_rate:stream=index,codec_type,codec_name,width,height,r_frame_rate,duration,channels,sample_rate", "-of", "json", str(path)]
        try:
            res = _run(cmd, timeout=60)
            if res.returncode != 0:
                if fail_closed:
                    _check(res, name="ffprobe")
                return {"available": False, "error": (res.stderr or res.stdout or "ffprobe failed")[-1000:]}
            data = json.loads(res.stdout or "{}")
            data["available"] = True
            return data
        except VideoEditingError:
            if fail_closed:
                raise
            return {"available": False, "error": "ffprobe unavailable"}

    def _duration(self, path: Path) -> float:
        probe = self._probe(path, fail_closed=True)
        return float((probe.get("format") or {}).get("duration") or 0.0)
