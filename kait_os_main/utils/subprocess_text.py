from __future__ import annotations

import locale
import subprocess
import sys
from typing import Any


def _count_replacements(text: str) -> int:
    return text.count("\ufffd")


def _candidate_encodings(preferred_encoding: str | None, platform: str) -> list[str]:
    candidates: list[str] = []
    if preferred_encoding and preferred_encoding != "auto":
        candidates.append(preferred_encoding)

    locale_encoding = locale.getpreferredencoding(False) or None
    if platform == "win32":
        candidates.extend(["utf-8", locale_encoding or "", "cp949"])
    else:
        candidates.extend(["utf-8", locale_encoding or ""])

    unique: list[str] = []
    for candidate in candidates:
        normalized = str(candidate or "").strip()
        if normalized and normalized not in unique:
            unique.append(normalized)
    return unique or ["utf-8"]


def choose_subprocess_output_encoding(
    data: bytes | None,
    *,
    preferred_encoding: str | None = None,
    platform: str | None = None,
) -> str:
    platform_name = platform or sys.platform
    candidates = _candidate_encodings(preferred_encoding, platform_name)
    if not data:
        return candidates[0]

    best_encoding = candidates[0]
    best_score: int | None = None
    for candidate in candidates:
        try:
            decoded = data.decode(candidate, errors="replace")
        except LookupError:
            continue
        score = _count_replacements(decoded)
        if best_score is None or score < best_score:
            best_encoding = candidate
            best_score = score
        if score == 0:
            return candidate
    return best_encoding


def decode_subprocess_output(
    data: bytes | str | None,
    *,
    preferred_encoding: str | None = None,
    errors: str = "replace",
    platform: str | None = None,
) -> str | None:
    if data is None or isinstance(data, str):
        return data

    resolved_errors = errors or "replace"
    encoding = choose_subprocess_output_encoding(
        data,
        preferred_encoding=preferred_encoding,
        platform=platform,
    )
    try:
        return data.decode(encoding, errors=resolved_errors)
    except (LookupError, UnicodeDecodeError):
        return data.decode("utf-8", errors="replace")


def _encode_subprocess_input(
    raw_input: Any,
    *,
    preferred_encoding: str | None = None,
    errors: str = "replace",
) -> Any:
    if not isinstance(raw_input, str):
        return raw_input

    input_encoding = preferred_encoding if preferred_encoding and preferred_encoding != "auto" else "utf-8"
    try:
        return raw_input.encode(input_encoding, errors=errors or "replace")
    except LookupError:
        return raw_input.encode("utf-8", errors="replace")


def run_subprocess_text(
    *popenargs: Any,
    encoding: str | None = None,
    errors: str = "replace",
    platform: str | None = None,
    **kwargs: Any,
) -> subprocess.CompletedProcess[str]:
    run_kwargs = dict(kwargs)
    preferred_encoding = run_kwargs.pop("encoding", None) or encoding
    decode_errors = run_kwargs.pop("errors", None) or errors
    run_kwargs.pop("text", None)
    run_kwargs.pop("universal_newlines", None)
    if "input" in run_kwargs:
        run_kwargs["input"] = _encode_subprocess_input(
            run_kwargs.get("input"),
            preferred_encoding=preferred_encoding,
            errors=decode_errors,
        )
    run_kwargs["text"] = False

    try:
        completed = subprocess.run(*popenargs, **run_kwargs)
    except subprocess.TimeoutExpired as exc:
        exc.output = decode_subprocess_output(
            exc.output,
            preferred_encoding=preferred_encoding,
            errors=decode_errors,
            platform=platform,
        )
        exc.stderr = decode_subprocess_output(
            exc.stderr,
            preferred_encoding=preferred_encoding,
            errors=decode_errors,
            platform=platform,
        )
        raise
    except subprocess.CalledProcessError as exc:
        exc.output = decode_subprocess_output(
            exc.output,
            preferred_encoding=preferred_encoding,
            errors=decode_errors,
            platform=platform,
        )
        exc.stderr = decode_subprocess_output(
            exc.stderr,
            preferred_encoding=preferred_encoding,
            errors=decode_errors,
            platform=platform,
        )
        raise

    return subprocess.CompletedProcess(
        args=completed.args,
        returncode=completed.returncode,
        stdout=decode_subprocess_output(
            completed.stdout,
            preferred_encoding=preferred_encoding,
            errors=decode_errors,
            platform=platform,
        ),
        stderr=decode_subprocess_output(
            completed.stderr,
            preferred_encoding=preferred_encoding,
            errors=decode_errors,
            platform=platform,
        ),
    )


def check_output_text(
    *popenargs: Any,
    encoding: str | None = None,
    errors: str = "replace",
    platform: str | None = None,
    **kwargs: Any,
) -> str:
    run_kwargs = dict(kwargs)
    preferred_encoding = run_kwargs.pop("encoding", None) or encoding
    decode_errors = run_kwargs.pop("errors", None) or errors
    run_kwargs.pop("text", None)
    run_kwargs.pop("universal_newlines", None)
    if "input" in run_kwargs:
        run_kwargs["input"] = _encode_subprocess_input(
            run_kwargs.get("input"),
            preferred_encoding=preferred_encoding,
            errors=decode_errors,
        )
    run_kwargs["text"] = False

    try:
        raw_output = subprocess.check_output(*popenargs, **run_kwargs)
    except subprocess.TimeoutExpired as exc:
        exc.output = decode_subprocess_output(
            exc.output,
            preferred_encoding=preferred_encoding,
            errors=decode_errors,
            platform=platform,
        )
        exc.stderr = decode_subprocess_output(
            exc.stderr,
            preferred_encoding=preferred_encoding,
            errors=decode_errors,
            platform=platform,
        )
        raise
    except subprocess.CalledProcessError as exc:
        exc.output = decode_subprocess_output(
            exc.output,
            preferred_encoding=preferred_encoding,
            errors=decode_errors,
            platform=platform,
        )
        exc.stderr = decode_subprocess_output(
            exc.stderr,
            preferred_encoding=preferred_encoding,
            errors=decode_errors,
            platform=platform,
        )
        raise

    decoded = decode_subprocess_output(
        raw_output,
        preferred_encoding=preferred_encoding,
        errors=decode_errors,
        platform=platform,
    )
    return decoded or ""


__all__ = [
    "check_output_text",
    "choose_subprocess_output_encoding",
    "decode_subprocess_output",
    "run_subprocess_text",
]
