"""Copy-on-change projection at DirectLLM's message boundary, not provider auth.

Protect identified credentials in ordinary text, structured content and historical
calls without editing history, reordering calls or invalidating replay signatures.
Only protocol slots are opaque, never an arbitrary dict with a 'type' key. This is
not a classifier for confidential prose, pixels, audio or arbitrary encodings.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.common.content import is_media_part
from kait_os_main.core.common.secret_classifier import (
    KeyClass,
    classify_key,
    is_placeholder_only,
    key_tokens,
    sanitize_url,
    scan_value,
)
from kait_os_main.schemas.message import Message

REDACTED = "[REDACTED]"
_ARGUMENT_KEYS = ("args", "arguments", "input")
# Negative cache: neither raw input nor credential-bearing strings are retained.
_clean_memo: OrderedDict[bytes, None] = OrderedDict()
_memo_lock = threading.Lock()
_MEMO_LIMIT = 8192
_MAX_DEPTH = 64
_MAX_NODES = 64_000
_MAX_JSON = 1_000_000
_MAX_TEXT = 4_000_000

# A fast negative check only; punctuation also triggers non-prefix labels/URLs.
_TRIGGERS = (
    "sk-", "sk_", "rk_", "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_",
    "glpat-", "xox", "akia", "asia", "aiza", "gocspx-", "ya29.", "hf_", "npm_",
    "eyj", "bearer", "private key", "service_account", "//", "=", ":", "：",
    "비밀", "비번", "패스워드", "암호", "인증번호", "인증키", "접근키", "api 키",
    " is ",
)
_URL = re.compile(r"(?:(?<![\w+.-])[a-z][a-z0-9+.-]{0,31}:)?//[^\s<>\"'`]+", re.I)
_KO = frozenset({"비밀번호", "비번", "패스워드", "암호", "인증번호", "인증키", "접근키", "비밀키", "api키"})
# Avoid matching code identifiers such as 'password_hint' or a general 'key'.
_LABEL = re.compile(
    r"(?<![\w.-])(?P<key>api[ \t]+key|client[ \t]+secret|access[ \t]+token|"
    r"refresh[ \t]+token|비밀[ \t]*키|api[ \t]*키|비밀번호|비번|패스워드|암호|인증번호|인증키|접근키|"
    r"[a-z][\w.-]{0,63})[\"']?(?P<sep>[ \t]*[:=：][ \t]*|[ \t]+is[ \t]+|(?:은|는)[ \t]*)",
    re.I,
)
_LABEL_VALUE = re.compile(
    r"(?P<value>\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|(?:(?:bearer|basic)[ \t]+)?[^\s,;\"'<>]+)",
    re.I,
)
_INLINE = re.compile(r"data:(?:image|audio|video|application)/[\w.+-]+;base64,[a-zA-Z0-9+/=\r\n]+\Z")
_BASE64 = re.compile(r"[a-zA-Z0-9+/=\r\n]+\Z")


@dataclass(frozen=True, slots=True)
class CredentialProjectionReport:
    """Rule identifiers only; never expose a value, label or URL."""

    messages: int = 0
    rewritten: int = 0
    patterns: tuple[str, ...] = ()

    @property
    def redactions(self) -> int:
        return len(self.patterns)


def clear_clean_memo() -> None:
    with _memo_lock:
        _clean_memo.clear()


def _secret_name(key: object) -> bool:
    if not isinstance(key, str) or not key or key in {"key", "token", "element_token", "elementToken"}:
        return False
    if key.lower().replace(" ", "") in _KO or key.lower() == "otp":
        return True
    if classify_key(key) is not KeyClass.SECRET:
        return False
    # Includes qualified API/access keys; exclude generic map keys and cursors.
    return key_tokens(key) not in {("key",), ("token",)}


def _reference(value: str) -> bool:
    return value == REDACTED or ("${" in value and is_placeholder_only(value) is not None)


def _redact_labels(text: str, patterns: dict[str, None]) -> str:
    # Match the header alone, so an ordinary 'result:' does not consume a
    # nested 'password=...' as its value and prevent its inspection.
    end = 0
    pieces: list[str] = []
    for match in _LABEL.finditer(text):
        if match.start() < end or not _secret_name(match['key']):
            continue
        found = _LABEL_VALUE.match(text, match.end())
        if found is None:
            continue
        value = found['value']
        quoted = value.startswith(('"', "'"))
        raw = value[1:-1] if quoted else value
        if _reference(raw) or raw.startswith(REDACTED) and not raw[len(REDACTED):].strip('.,)}]'):
            continue
        sep = match['sep'].strip()
        if sep not in {':', '=', '：'} and raw.isalpha():
            continue
        if not quoted and (
            (sep == ':' and raw in {'str', 'bytes', 'Optional[str]'} and re.match(r'[ \t]*[=,)]', text[found.end():found.end()+16]))
            or (sep == '=' and raw.rstrip(')') == match['key'] and match.start() > 0 and text[match.start()-1] in '(,')
        ):
            continue
        patterns['text.credential_label'] = None
        pieces.extend((text[end:found.start()], value[0] + REDACTED + value[-1] if quoted else REDACTED))
        end = found.end()
    return ''.join((*pieces, text[end:])) if pieces else text


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('credential_projection.duplicate_json_key')
    return result


def redact_text(text: str) -> tuple[str, tuple[str, ...]]:
    if not isinstance(text, str) or not text:
        return text, ()
    if len(text) > _MAX_TEXT:
        raise ValueError("credential_projection.text_limit")
    lowered = text.lower()
    if not any(trigger in lowered for trigger in _TRIGGERS):
        return text, ()
    digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()
    with _memo_lock:
        if digest in _clean_memo:
            _clean_memo.move_to_end(digest)
            return text, ()
    patterns: dict[str, None] = {}

    def clean_url(match: re.Match[str]) -> str:
        safe, removed = sanitize_url(match[0])
        if removed:
            patterns["url.credential"] = None
        return safe

    safe = _URL.sub(clean_url, text) if "//" in text else text
    # Detect spans before replacing labels so a multi-line key or an auth scheme
    # is never reduced to its first word. Join once even for many distinct hits.
    hits = scan_value(safe)
    if hits:
        pieces: list[str] = []
        end = 0
        for hit in hits:
            patterns[hit.pattern_id] = None
            if hit.start >= end:
                pieces.extend((safe[end:hit.start], REDACTED))
            end = max(end, hit.end)
        safe = "".join((*pieces, safe[end:]))
    if any(marker in safe for marker in (":", "=", "：", "은", "는")) or " is " in lowered:
        safe = _redact_labels(safe, patterns)
    if not patterns:
        with _memo_lock:
            _clean_memo[digest] = None
            if len(_clean_memo) > _MEMO_LIMIT:
                _clean_memo.popitem(last=False)
        return text, ()
    return safe, tuple(patterns)


def _media_payload(key: object, value: str) -> bool:
    if key in {"url", "image_url", "audio_url", "video_url", "file_data"} and _INLINE.fullmatch(value):
        return True
    return key in {"data", "file_data", "base64"} and bool(_BASE64.fullmatch(value))


class _Projection:
    """Per-message traversal. Reject unsupported graphs rather than sending originals."""

    def __init__(self) -> None:
        self.remaining = _MAX_NODES
        self.chars = _MAX_TEXT
        self.patterns: dict[str, None] = {}
        self.ancestors: set[int] = set()

    def text(self, value: str) -> str:
        self.chars -= len(value)
        if self.chars < 0:
            raise ValueError("credential_projection.text_limit")
        result, hits = redact_text(value)
        self.patterns.update(dict.fromkeys(hits))
        return result

    def value(self, value: Any, depth: int = 0, *, role: str = "", field: object = None,
              secret: bool = False, media: bool = False, parse: bool = False) -> Any:
        self.remaining -= 1
        if self.remaining < 0 or depth > _MAX_DEPTH:
            raise ValueError("credential_projection.structure_limit")
        if value is None or isinstance(value, bool):
            return value
        if secret and isinstance(value, (str, int, float)):
            if isinstance(value, str) and _reference(value):
                return value
            self.patterns["value.secret_key"] = None
            return REDACTED
        if isinstance(value, str):
            if media and _media_payload(field, value):
                return value
            if parse and value.lstrip().startswith(("{", "[")):
                if len(value) > _MAX_JSON:
                    raise ValueError("credential_projection.json_limit")
                try:
                    parsed = json.loads(value, object_pairs_hook=_unique_object)
                except RecursionError:
                    raise ValueError("credential_projection.structure_limit") from None
                except json.JSONDecodeError:
                    pass  # Ordinary text that begins with '[' or '{'.
                else:
                    projected = self.value(parsed, depth + 1)
                    if projected is parsed:
                        return value
                    if depth == 0 and field in _ARGUMENT_KEYS:
                        # Replay enters as JSON, live calls as structured data. Match
                        # the formatter only when redaction forced a new encoding.
                        return json.dumps(projected, ensure_ascii=False, sort_keys=isinstance(projected, dict))
                    return json.dumps(projected, ensure_ascii=False, separators=(",", ":"))
            return self.text(value)
        if not isinstance(value, (list, tuple, dict)):
            return value
        if id(value) in self.ancestors or len(value) > self.remaining:
            raise ValueError("credential_projection.unsupported_graph")
        self.ancestors.add(id(value))
        try:
            if not isinstance(value, dict):
                items = [self.value(v, depth + 1, role=role if depth == 0 else "", secret=secret) for v in value]
                if all(a is b for a, b in zip(value, items, strict=True)):
                    return value
                return tuple(items) if isinstance(value, tuple) else items
            # Only top-level content parts have protocol meaning. An argument
            # dictionary, tool payload or nested JSON cannot attest its own type.
            part = str(value.get("type") or "") if role and depth == 1 else ""
            is_media = bool(part and is_media_part(value))
            replay = role == "assistant" and part in {"thinking", "reasoning", "redacted_thinking"}
            updated = None
            for key, item in value.items():
                if isinstance(item, str) and role == "assistant" and part:
                    if key in {"thought_signature", "thoughtSignature"}:
                        continue
                    if replay and (key in {"signature", "encrypted_content"} or (part == "redacted_thinking" and key == "data")):
                        continue
                media_slot = is_media or media and field in {"image_url", "audio_url", "video_url", "source", "inline_data"}
                new = self.value(item, depth + 1, field=key, secret=secret or _secret_name(key),
                                 media=media_slot, parse=key in {"text", "arguments", "output"})
                if new is item:
                    continue
                if replay and value.get("signature") and key in {"text", "thinking"}:
                    raise ValueError("credential_projection.signed_replay")
                if is_media and key in {"image_url", "audio_url", "video_url", "url", "file_url", "source"}:
                    # Never hand a provider a truncated/sanitized fetch URL. The
                    # caller can supply resolved bytes instead of a bearer link.
                    return {"type": "text", "text": "[Media withheld: use a managed attachment]"}
                if updated is None:
                    updated = dict(value)
                updated[key] = new
            return updated if updated is not None else value
        finally:
            self.ancestors.remove(id(value))

    def calls(self, calls: Any) -> Any:
        if not isinstance(calls, (list, tuple)):
            return calls
        out = None
        for index, call in enumerate(calls):
            if not isinstance(call, dict):
                continue
            for carrier in (call, call.get("function")):
                if not isinstance(carrier, dict):
                    continue
                for key in _ARGUMENT_KEYS:
                    if key not in carrier:
                        continue
                    arg = self.value(carrier[key], field=key, parse=True)
                    if arg is carrier[key]:
                        continue
                    if out is None:
                        out = list(calls)
                    current = dict(out[index])
                    if carrier is call:
                        current[key] = arg
                    else:
                        current["function"] = {**current["function"], key: arg}
                    out[index] = current
        if out is None:
            return calls
        return tuple(out) if isinstance(calls, tuple) else out


def project_content(content: Any) -> tuple[Any, tuple[str, ...]]:
    projection = _Projection()
    return projection.value(content, parse=True), tuple(projection.patterns)


def project_tool_calls(tool_calls: Any) -> tuple[Any, tuple[str, ...]]:
    projection = _Projection()
    return projection.calls(tool_calls), tuple(projection.patterns)


def _project_message(message: Any) -> tuple[Any, tuple[str, ...]]:
    if isinstance(message, Message):
        role, content, calls = message.role, message.content, message.tool_calls
    elif isinstance(message, dict) and "role" in message:
        role, content, calls = message["role"], message.get("content"), message.get("tool_calls")
    else:
        return project_content(message)
    projection = _Projection()
    projected = projection.value(content, role=role, parse=True)
    new_calls = projection.calls(calls)
    if projected is content and new_calls is calls:
        return message, ()
    # Do not run Message.__post_init__ or touch the caller's session history.
    cloned = copy.copy(message)
    if isinstance(cloned, Message):
        cloned.content = projected
        cloned.tool_calls = new_calls
    else:
        if "content" in cloned:
            cloned["content"] = projected
        if "tool_calls" in cloned:
            cloned["tool_calls"] = new_calls
    return cloned, tuple(projection.patterns)


def project_messages_for_provider(messages: Any) -> tuple[Any, CredentialProjectionReport]:
    if messages is None:
        return None, CredentialProjectionReport()
    sequence = isinstance(messages, (list, tuple))
    original = messages if sequence else (messages,)
    projected = []
    rewritten = 0
    patterns: dict[str, None] = {}
    for message in original:
        new, found = _project_message(message)
        projected.append(new)
        rewritten += int(new is not message)
        patterns.update(dict.fromkeys(found))
    report = CredentialProjectionReport(len(original), rewritten, tuple(patterns))
    if not rewritten:
        return messages, report
    if not sequence:
        return projected[0], report
    return (tuple(projected) if isinstance(messages, tuple) else projected), report
