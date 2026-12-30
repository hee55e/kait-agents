from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any


from .contracts import SCRIBE_URL, VideoEditingError
from .formatting import coerce_path as _path
from .formatting import fmt as _fmt
from .formatting import word_text as _word_text
from .process import require_success as _check
from .process import run_command as _run
from .serialization import read_json as _read_json
from .serialization import write_json as _write_json

class TranscriptOperationsMixin:
    def _resolve_elevenlabs_api_key(self, params: dict[str, Any], context: dict[str, Any] | None = None) -> str:
        key_names = ("ELEVENLABS_API_KEY", "api_key", "elevenlabs_api_key")
        for key in ("api_key", "elevenlabs_api_key", "ELEVENLABS_API_KEY"):
            value = str(params.get(key) or "").strip()
            if value:
                return value

        for source in (context or {},):
            if not isinstance(source, dict):
                continue
            for container_key in ("client_secrets", "env", "env_variables", "encrypted_secrets", "_user_env_cache"):
                container = source.get(container_key)
                if not isinstance(container, dict):
                    continue
                for key in key_names:
                    value = str(container.get(key) or "").strip()
                    if value:
                        return value
            for key in key_names:
                value = str(source.get(key) or "").strip()
                if value:
                    return value

        try:
            from kait_os_main.tools.tool_context import get_client_secrets, get_tool_execution_context

            client_secrets = get_client_secrets() or {}
            for key in key_names:
                value = str(client_secrets.get(key) or "").strip()
                if value:
                    return value

            tool_context = get_tool_execution_context() or {}
            if isinstance(tool_context, dict):
                for container_key in ("client_secrets", "env", "env_variables", "encrypted_secrets", "_user_env_cache"):
                    container = tool_context.get(container_key)
                    if not isinstance(container, dict):
                        continue
                    for key in key_names:
                        value = str(container.get(key) or "").strip()
                        if value:
                            return value
                for key in key_names:
                    value = str(tool_context.get(key) or "").strip()
                    if value:
                        return value
        except Exception:
            pass

        return str(os.environ.get("ELEVENLABS_API_KEY") or "").strip()

    def _transcribe(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._project_dir(params)
        source = _path(params.get("source") or params.get("video") or params.get("video_path"), field="source", required=True)
        assert source is not None
        out_path = project_dir / "transcripts" / f"{source.stem}.json"
        if out_path.exists() and not bool(params.get("force", False)):
            return {"cached": True, "video_path": str(source), "transcript_path": str(out_path)}
        api_key = self._resolve_elevenlabs_api_key(params, context)
        if not api_key:
            raise VideoEditingError("ELEVENLABS_API_KEY is required for transcription", error_code="missing_secret", detail={"env_key": "ELEVENLABS_API_KEY"})
        try:
            import requests
        except ImportError as exc:
            raise VideoEditingError("requests is required for transcription", error_code="missing_dependency", detail={"package": "requests"}) from exc
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / f"{source.stem}.wav"
            res = _run(["ffmpeg", "-y", "-i", str(source), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)], timeout=1800)
            _check(res, name="ffmpeg audio extraction")
            data = {"model_id": str(params.get("model_id") or "scribe_v1"), "diarize": "true", "tag_audio_events": "true", "timestamps_granularity": "word"}
            if params.get("language"):
                data["language_code"] = str(params["language"])
            if params.get("num_speakers"):
                data["num_speakers"] = str(params["num_speakers"])
            with wav.open("rb") as handle:
                response = requests.post(SCRIBE_URL, headers={"xi-api-key": api_key}, files={"file": (wav.name, handle, "audio/wav")}, data=data, timeout=int(params.get("timeout_seconds") or 1800))
            if response.status_code != 200:
                raise VideoEditingError("ElevenLabs Scribe failed", error_code="transcription_provider_error", detail={"status_code": response.status_code, "body_tail": response.text[-2000:]})
            payload = response.json()
        _write_json(out_path, payload)
        return {"cached": False, "video_path": str(source), "transcript_path": str(out_path), "word_count": len(payload.get("words") or []) if isinstance(payload, dict) else None}

    def _transcribe_batch(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        outputs, failures = [], []
        project_dir = self._project_dir(params)
        for video in self._videos(params):
            try:
                outputs.append(self._transcribe({**params, "project_dir": str(project_dir), "source": str(video)}, context))
            except VideoEditingError as exc:
                failures.append({"video_path": str(video), "error": str(exc), "error_code": exc.error_code, "detail": exc.detail})
                if bool(params.get("fail_fast", False)):
                    raise
        if not outputs and not failures:
            raise VideoEditingError("no source videos found", error_code="no_sources")
        if failures and not outputs:
            raise VideoEditingError(
                "all transcriptions failed",
                error_code="transcribe_batch_failed",
                detail={"project_dir": str(project_dir), "failures": failures},
            )
        return {"project_dir": str(project_dir), "transcribed": outputs, "failures": failures, "partial_success": bool(outputs and failures)}

    def _phrases(self, words: list[dict[str, Any]], silence_threshold: float) -> list[dict[str, Any]]:
        phrases, current = [], []
        current_start, current_speaker, prev_end = None, None, None
        def flush():
            nonlocal current, current_start, current_speaker
            if not current:
                return
            text = " ".join(filter(None, (_word_text(w) for w in current))).strip().replace(" ,", ",").replace(" .", ".").replace(" ?", "?").replace(" !", "!")
            if text:
                phrases.append({"start": float(current_start or 0.0), "end": float(current[-1].get("end", current[-1].get("start", current_start or 0.0)) or 0.0), "speaker_id": current_speaker, "text": text})
            current, current_start, current_speaker = [], None, None
        for word in words:
            if word.get("type") == "spacing":
                if word.get("start") is not None and word.get("end") is not None and float(word["end"]) - float(word["start"]) >= silence_threshold:
                    flush()
                continue
            start = word.get("start")
            if start is None:
                continue
            speaker = word.get("speaker_id")
            if current_speaker is not None and speaker is not None and speaker != current_speaker:
                flush()
            if prev_end is not None and float(start) - float(prev_end) >= silence_threshold:
                flush()
            if current_start is None:
                current_start, current_speaker = float(start), speaker
            current.append(word)
            prev_end = float(word.get("end", start) or start)
        flush()
        return phrases

    def _pack(self, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._project_dir(params)
        threshold = float(params.get("silence_threshold") or 0.5)
        raw = params.get("transcripts") or []
        if isinstance(raw, (str, os.PathLike)):
            raw = [raw]
        paths = [_path(p, field="transcripts[]") for p in raw]
        paths = [p for p in paths if p is not None] or sorted((project_dir / "transcripts").glob("*.json"))
        if not paths:
            raise VideoEditingError("no transcript JSON files found", error_code="no_transcripts", detail={"transcripts_dir": str(project_dir / "transcripts")})
        md = ["# Packed transcripts", "", f"Phrase-level, grouped on silences ≥ {threshold:.1f}s or speaker change.", "Use `[start-end]` ranges to address cuts in the EDL.", ""]
        index: dict[str, Any] = {"sources": {}, "silence_threshold": threshold}
        phrase_count = 0
        for path in paths:
            data = _read_json(path)
            phrases = self._phrases(list((data or {}).get("words") or []), threshold)
            index["sources"][path.stem] = {"phrase_count": len(phrases), "duration": phrases[-1]["end"] - phrases[0]["start"] if phrases else 0.0, "phrases": phrases}
            md.append(f"## {path.stem}  (duration: {index['sources'][path.stem]['duration']:.1f}s, {len(phrases)} phrases)")
            for phrase in phrases:
                spk = phrase.get("speaker_id")
                spk_text = ""
                if spk is not None:
                    spk_text = str(spk).removeprefix("speaker_")
                    spk_text = f" S{spk_text}"
                md.append(f"  [{_fmt(phrase['start'])}-{_fmt(phrase['end'])}]{spk_text} {phrase['text']}")
                phrase_count += 1
            md.append("")
        out_path = _path(params.get("output"), field="output") or project_dir / "takes_packed.md"
        out_path.write_text("\n".join(md), encoding="utf-8")
        phrase_index_path = project_dir / "phrase_index.json"
        _write_json(phrase_index_path, index)
        return {"project_dir": str(project_dir), "takes_packed_path": str(out_path), "phrase_index_path": str(phrase_index_path), "transcript_count": len(paths), "phrase_count": phrase_count}

    def _words_in_range(self, transcript: Path | None, start: float, end: float) -> list[dict[str, Any]]:
        if not transcript or not transcript.exists():
            return []
        data = _read_json(transcript)
        out = []
        for word in (data or {}).get("words") or []:
            ws, we = word.get("start"), word.get("end")
            if ws is not None and we is not None and float(we) > start and float(ws) < end:
                out.append(word)
        return out
