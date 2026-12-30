from __future__ import annotations

import array
import math
import tempfile
import wave
from pathlib import Path
from typing import Any

from .artifacts import artifact_record, timeline_visual_block
from .contracts import VideoEditingError
from .formatting import coerce_path as _path
from .formatting import word_text as _word_text
from .process import require_success as _check
from .process import run_command as _run


class TimelineOperationsMixin:
    def _timeline_view(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._project_dir(params)
        source = _path(params.get("source") or params.get("video") or params.get("video_path"), field="source", required=True)
        assert source is not None
        start = float(params.get("start") or 0.0)
        end = float(params.get("end") or 0.0)
        if end <= start:
            end = start + float(params.get("duration") or 6.0)
        out = _path(params.get("output"), field="output") or project_dir / "verify" / f"timeline_{source.stem}_{start:.2f}_{end:.2f}.png"
        transcript = _path(params.get("transcript"), field="transcript") or project_dir / "transcripts" / f"{source.stem}.json"
        n_frames = max(1, int(params.get("n_frames") or 10))
        timeline_meta = self._timeline_png(source, start, end, out, transcript=transcript, n_frames=n_frames)
        artifact = artifact_record(out, role="timeline_view", title=f"Timeline {source.name} {start:.2f}-{end:.2f}")
        return {
            "project_dir": str(project_dir),
            "video_path": str(source),
            "start": start,
            "end": end,
            "timeline_png_path": str(out),
            "transcript_path": str(transcript) if transcript.exists() else None,
            "timeline": timeline_meta,
            "artifacts": [artifact],
            "studio_segments": [timeline_visual_block(out, title=artifact["title"], start=start, end=end)],
        }

    def _timeline_png(self, source: Path, start: float, end: float, out: Path, *, transcript: Path | None, n_frames: int) -> dict[str, Any]:
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError as exc:
            raise VideoEditingError("Pillow is required for timeline_view", error_code="missing_dependency", detail={"package": "pillow"}) from exc
        out.parent.mkdir(parents=True, exist_ok=True)
        span = max(0.001, end - start)
        # FFmpeg cannot extract a frame exactly at EOF. Keep visual sampling inside
        # the readable media range while preserving the requested timeline labels.
        latest_frame_timestamp = max(0.0, end - 0.1)
        try:
            source_duration = self._duration(source)
            if source_duration > 0:
                latest_frame_timestamp = min(latest_frame_timestamp, max(0.0, source_duration - 0.1))
        except Exception:
            pass
        with tempfile.TemporaryDirectory() as tmp:
            frame_paths = []
            for idx in range(n_frames):
                timestamp = start + span * idx / max(1, n_frames - 1)
                timestamp = max(0.0, min(timestamp, latest_frame_timestamp))
                frame = Path(tmp) / f"frame_{idx:03d}.jpg"
                res = _run(["ffmpeg", "-y", "-ss", f"{timestamp:.3f}", "-i", str(source), "-frames:v", "1", "-q:v", "4", "-vf", "scale=320:-2", str(frame)], timeout=120)
                _check(res, name="ffmpeg frame extraction")
                frame_paths.append(frame)
            frames = [Image.open(frame).convert("RGB") for frame in frame_paths]
            frame_h = 180
            resized = [frame.resize((max(1, int(frame.width * frame_h / max(1, frame.height))), frame_h)) for frame in frames]
            w = max(1540, sum(frame.width for frame in resized) + 70)
            h = 620
            canvas = Image.new("RGB", (w, h), (18, 18, 22))
            draw = ImageDraw.Draw(canvas)
            font = ImageFont.load_default()
            draw.text((30, 18), f"{source.name}  {start:.2f}s -> {end:.2f}s", fill=(238, 238, 238), font=font)
            x = 30
            for frame in resized:
                canvas.paste(frame, (x, 56))
                x += frame.width + 4
            track_x0, track_x1 = 30, w - 30
            speaker_y0, speaker_y1 = 252, 282
            wave_y0, wave_y1 = 292, 452
            label_y = 478
            draw.rectangle((track_x0, speaker_y0, track_x1, speaker_y1), outline=(70, 70, 80), fill=(26, 26, 34))
            draw.rectangle((track_x0, wave_y0, track_x1, wave_y1), outline=(70, 70, 80), fill=(24, 24, 30))
            envelope = self._audio_envelope(source, start, end, samples=1200)
            self._draw_waveform(draw, envelope, track_x0, wave_y0, track_x1 - track_x0, wave_y1 - wave_y0)
            words = self._words_in_range(transcript, start, end)
            silences = self._silences(words, start, end)
            speaker_lanes = self._speaker_lanes(words)
            for speaker, lane in speaker_lanes.items():
                y = speaker_y0 + 3 + lane * 11
                draw.text((track_x0 + 4, y), speaker, fill=(180, 180, 190), font=font)
            for word in words:
                if word.get("type") == "spacing":
                    continue
                ws = float(word.get("start", start))
                we = float(word.get("end", ws))
                sx = track_x0 + int((ws - start) / span * (track_x1 - track_x0))
                ex = track_x0 + int((we - start) / span * (track_x1 - track_x0))
                speaker = str(word.get("speaker_id") or "speaker_0").replace("speaker_", "S")
                lane = speaker_lanes.get(speaker, 0)
                sy = speaker_y0 + 5 + lane * 11
                draw.rectangle((sx, sy, max(sx + 2, ex), sy + 7), fill=(92, 135, 255))
            for gap_start, gap_end in silences:
                gx0 = track_x0 + int((gap_start - start) / span * (track_x1 - track_x0))
                gx1 = track_x0 + int((gap_end - start) / span * (track_x1 - track_x0))
                draw.rectangle((gx0, wave_y0, gx1, wave_y1), fill=(34, 62, 95))
                draw.text((gx0 + 2, wave_y0 + 4), "CUT", fill=(95, 255, 170), font=font)
                draw.text((gx0 + 2, wave_y1 - 18), f"{(gap_end-gap_start)*1000:.0f}ms", fill=(190, 210, 235), font=font)
            for word in words:
                if word.get("type") == "spacing":
                    continue
                ws = float(word.get("start", start))
                wx = track_x0 + int((ws - start) / span * (track_x1 - track_x0))
                draw.text((wx, label_y), _word_text(word)[:24], fill=(235, 235, 235), font=font)
            draw.text((30, h - 42), "Filmstrip + waveform + speaker lanes + word labels. Silences >=400ms are cut candidates.", fill=(155, 155, 165), font=font)
            canvas.save(out)
            return {"word_count": len(words), "silence_count": len(silences), "has_waveform": any(value > 0 for value in envelope), "speaker_lanes": speaker_lanes}

    def _audio_envelope(self, source: Path, start: float, end: float, *, samples: int) -> list[float]:
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "segment.wav"
            res = _run(["ffmpeg", "-y", "-ss", f"{start:.3f}", "-i", str(source), "-t", f"{max(0.001, end-start):.3f}", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_path)], timeout=120)
            if res.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size == 0:
                return [0.0] * samples
            try:
                with wave.open(str(wav_path), "rb") as handle:
                    frames = handle.readframes(handle.getnframes())
                pcm = array.array("h")
                pcm.frombytes(frames)
            except Exception:
                return [0.0] * samples
            if not pcm:
                return [0.0] * samples
            chunk = max(1, len(pcm) // samples)
            values = []
            for idx in range(0, len(pcm), chunk):
                part = pcm[idx:idx + chunk]
                if part:
                    values.append(math.sqrt(sum(float(v) * float(v) for v in part) / len(part)))
            max_value = max(values) if values else 0.0
            if max_value <= 0:
                return [0.0] * samples
            normalized = [min(1.0, value / max_value) for value in values[:samples]]
            normalized.extend([0.0] * max(0, samples - len(normalized)))
            return normalized[:samples]

    def _draw_waveform(self, draw: Any, envelope: list[float], x0: int, y0: int, width: int, height: int) -> None:
        mid = y0 + height // 2
        for idx, value in enumerate(envelope):
            x = x0 + int(idx * width / max(1, len(envelope) - 1))
            amp = int(float(value) * (height / 2 - 4))
            draw.line((x, mid - amp, x, mid + amp), fill=(128, 178, 255))

    def _silences(self, words: list[dict[str, Any]], start: float, end: float, threshold: float = 0.4) -> list[tuple[float, float]]:
        gaps: list[tuple[float, float]] = []
        prev_end = start
        for word in words:
            if word.get("type") == "spacing":
                continue
            ws = max(start, float(word.get("start", start)))
            if ws - prev_end >= threshold:
                gaps.append((prev_end, ws))
            prev_end = max(prev_end, float(word.get("end", ws)))
        if end - prev_end >= threshold:
            gaps.append((prev_end, end))
        return gaps

    def _speaker_lanes(self, words: list[dict[str, Any]]) -> dict[str, int]:
        lanes: dict[str, int] = {}
        for word in words:
            speaker = str(word.get("speaker_id") or "speaker_0").replace("speaker_", "S")
            if speaker not in lanes:
                lanes[speaker] = len(lanes)
        return lanes
