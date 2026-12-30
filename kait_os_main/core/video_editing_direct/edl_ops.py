from __future__ import annotations

from pathlib import Path
from typing import Any


from .contracts import VideoEditingError
from .formatting import coerce_path as _path
from .formatting import word_text as _word_text
from .serialization import read_json as _read_json
from .serialization import write_json as _write_json

class EdlOperationsMixin:
    def _draft_edl(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._project_dir(params)
        index = _read_json(_path(params.get("phrase_index"), field="phrase_index") or project_dir / "phrase_index.json")
        source_dir = self._source_dir(params)
        videos = {path.stem: path for path in self._videos(params)}
        sources, ranges = {}, []
        elapsed = 0.0
        target = float(params.get("target_duration") or params.get("max_duration") or 0.0)
        pad_before = self._cut_padding(params.get("pad_before"), default=0.05, field="pad_before")
        pad_after = self._cut_padding(params.get("pad_after"), default=0.08, field="pad_after")
        for name, data in (index.get("sources") or {}).items():
            sources[name] = str(videos.get(name) or ((source_dir / f"{name}.mp4") if source_dir else name))
            for phrase in data.get("phrases") or []:
                start = max(0.0, float(phrase.get("start") or 0.0) - pad_before); end = max(start + 0.05, float(phrase.get("end") or start) + pad_after)
                dur = end - start
                if target and elapsed + dur > target:
                    break
                ranges.append({"source": name, "start": round(start, 3), "end": round(end, 3), "beat": str(phrase.get("text") or "")[:160]})
                elapsed += dur
            if target and elapsed >= target:
                break
        edl = {"version": "1.0", "sources": sources, "ranges": ranges, "grade": params.get("grade") or "auto", "subtitles": {"enabled": bool(params.get("subtitles", True)), "style": "two_word_uppercase"}, "overlays": list(params.get("overlays") or []), "notes": "Review strategy before render."}
        out = _path(params.get("output"), field="output") or project_dir / "edl.json"
        _write_json(out, edl)
        return {"project_dir": str(project_dir), "edl_path": str(out), "range_count": len(ranges), "duration_estimate": round(elapsed, 3), "edl": edl}

    def _cut_padding(self, value: Any, *, default: float, field: str) -> float:
        padding = default if value in (None, "") else float(value)
        if not 0.03 <= padding <= 0.2:
            raise VideoEditingError(
                "cut padding must stay within the 30-200ms working window",
                error_code="invalid_cut_padding",
                detail={"field": field, "value": padding, "minimum": 0.03, "maximum": 0.2},
            )
        return padding

    def _validate_edl_cut_boundaries(self, edl: dict[str, Any], project_dir: Path) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        for index, item in enumerate(edl.get("ranges") or []):
            source_name = str(item.get("source") or "")
            transcript = project_dir / "transcripts" / f"{source_name}.json"
            if not transcript.exists():
                continue
            try:
                words = self._words_in_range(transcript, 0.0, float("inf"))
            except Exception:
                continue
            for edge_name in ("start", "end"):
                edge = float(item.get(edge_name) or 0.0)
                for word in words:
                    if word.get("type") != "word":
                        continue
                    word_start = word.get("start")
                    word_end = word.get("end")
                    if word_start is None or word_end is None:
                        continue
                    ws = float(word_start)
                    we = float(word_end)
                    if ws < edge < we:
                        issues.append({
                            "range_index": index,
                            "edge": edge_name,
                            "time": edge,
                            "source": source_name,
                            "word": _word_text(word),
                            "word_start": ws,
                            "word_end": we,
                        })
                        break
        return issues

    def _load_edl(self, params: dict[str, Any], project_dir: Path) -> dict[str, Any]:
        if isinstance(params.get("edl"), dict):
            return dict(params["edl"])
        return _read_json(_path(params.get("edl_path"), field="edl_path") or project_dir / "edl.json")

    def _source_from_edl(self, name: str, edl: dict[str, Any], project_dir: Path) -> Path:
        raw = (edl.get("sources") or {}).get(name) or name
        path = Path(str(raw))
        if not path.is_absolute():
            candidates = [project_dir / path, project_dir.parent / path]
            if project_dir.name == "edit":
                candidates.insert(0, project_dir.parent / path)
            for candidate in candidates:
                if candidate.exists():
                    return candidate.resolve()
        path = path.expanduser().resolve()
        if not path.exists():
            raise VideoEditingError("source video referenced by EDL not found", error_code="file_not_found", detail={"source": name, "path": str(path)})
        return path
