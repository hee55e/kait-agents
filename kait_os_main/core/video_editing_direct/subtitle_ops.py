from __future__ import annotations

from pathlib import Path
from typing import Any

from .formatting import srt_time as _srt_time
from .formatting import word_text as _word_text
from .process import require_success as _check
from .process import run_command as _run


class SubtitleOperationsMixin:
    def _build_srt(self, edl: dict[str, Any], project_dir: Path, out_path: Path) -> None:
        entries: list[tuple[float, float, str]] = []
        offset = 0.0
        for item in edl.get("ranges") or []:
            source_name = str(item.get("source") or "")
            start = float(item.get("start") or 0.0)
            end = float(item.get("end") or 0.0)
            transcript = project_dir / "transcripts" / f"{source_name}.json"
            words = self._words_in_range(transcript, start, end) if transcript.exists() else []
            buffer: list[dict[str, Any]] = []
            for word in words:
                if word.get("type") != "word":
                    continue
                buffer.append(word)
                if len(buffer) >= 2:
                    entries.append(self._srt_chunk(buffer, start, offset))
                    buffer = []
            if buffer:
                entries.append(self._srt_chunk(buffer, start, offset))
            offset += max(0.0, end - start)
        lines: list[str] = []
        for idx, (start_time, end_time, text) in enumerate(entries, 1):
            lines.extend([str(idx), f"{_srt_time(start_time)} --> {_srt_time(end_time)}", text.upper(), ""])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("\n".join(lines), encoding="utf-8")

    def _srt_chunk(self, words: list[dict[str, Any]], segment_start: float, segment_offset: float) -> tuple[float, float, str]:
        start = float(words[0].get("start") or segment_start) - segment_start + segment_offset
        end = float(words[-1].get("end") or words[-1].get("start") or segment_start) - segment_start + segment_offset
        text = " ".join(_word_text(word) for word in words if _word_text(word))
        return max(0.0, start), max(start + 0.05, end), text

    def _apply_subtitles_last(self, base_path: Path, output: Path, subtitle_path: Path) -> None:
        escaped = subtitle_path.as_posix().replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        force_style = "FontName=Helvetica,FontSize=18,Bold=1,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=0,Alignment=2,MarginV=35"
        cmd = [
            "ffmpeg", "-y", "-i", str(base_path),
            "-vf", f"subtitles='{escaped}':force_style='{force_style}'",
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-c:a", "copy", "-movflags", "+faststart", str(output),
        ]
        res = _run(cmd, timeout=3600)
        _check(res, name="ffmpeg subtitle burn")
