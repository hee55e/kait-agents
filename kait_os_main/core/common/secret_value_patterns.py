"""Credential value patterns of the secret classifier.

Private table of ``core.common.secret_classifier``: import ``scan_value`` and
``ValueHit`` through that module. It recognizes credential-shaped strings
anywhere in text - provider key prefixes (``sk-``, ``sk-ant-``, ``sk_live_``,
``AIza``, ``ghp_``/``github_pat_``, ``glpat-``, ``xox*-``, ``AKIA``/``ASIA``,
``GOCSPX-``, ``ya29.``, ``hf_``, ``npm_``), JWTs with a JSON header, PEM private
key blocks, service-account JSON, Slack/Discord/Telegram webhook URLs, signed
URL parameters and ``Bearer`` credentials. A hit carries a pattern id and
offsets, never the matched text.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass


@dataclass(frozen=True)
class ValueHit:
    """One credential-shaped span in a string. Never holds the matched text."""

    pattern_id: str
    start: int
    end: int


_BEARER_SYMBOLS = frozenset("._~+/=-")


_BEARER_MIN_ALPHA_TOKEN = 20


def _bearer_credential(match: re.Match[str]) -> bool:
    token = match.group(1)
    if any(character.isdigit() for character in token) or any(character in _BEARER_SYMBOLS for character in token):
        return True
    # A letters-only word after "Bearer" is prose ("Bearer authentication",
    # "bearer instruments") unless the HTTP spelling is followed by something
    # word-like only in length or case: 20+ letters or mixed case inside
    # ("Bearer AbCdEfGhIjKl").
    if match.group(0)[:6] not in {"Bearer", "BEARER"}:
        return False
    inner = token[1:]
    mixed_case = any(character.isupper() for character in inner) and any(character.islower() for character in token)
    return len(token) >= _BEARER_MIN_ALPHA_TOKEN or mixed_case


def _not_kebab_words(match: re.Match[str]) -> bool:
    body = match.group(0)[3:]
    return re.fullmatch(r"[a-z]+(?:-[a-z]+)+", body) is None


def _jwt_header_is_json(match: re.Match[str]) -> bool:
    segment = match.group(1)
    padded = segment + "=" * (-len(segment) % 4)
    try:
        header = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return False
    return isinstance(header, dict)


_JWT = re.compile(r"(?<![A-Za-z0-9_-])(eyJ[A-Za-z0-9_-]{5,})\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{16,}(?![A-Za-z0-9_-])")


def redact_jwts(text: str) -> str:
    """Redact a whole compact JWT before a blob filter can split its segments."""
    if 'eyJ' not in text:
        return text
    return _JWT.sub(lambda match: '[REDACTED]' if _jwt_header_is_json(match) else match[0], text)


_PatternCheck = Callable[[re.Match[str]], bool]

_VALUE_PATTERNS: tuple[tuple[str, re.Pattern[str], _PatternCheck | None], ...] = (
    (
        "github_token",
        re.compile(r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{20,}(?![A-Za-z0-9])"),
        None,
    ),
    (
        "github_fine_grained_pat",
        re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{20,}(?![A-Za-z0-9_])"),
        None,
    ),
    (
        "gitlab_pat",
        re.compile(r"(?<![A-Za-z0-9])glpat-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])"),
        None,
    ),
    (
        "anthropic_api_key",
        re.compile(r"(?<![A-Za-z0-9])sk-ant-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])"),
        None,
    ),
    (
        "openai_style_secret_key",
        re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])"),
        _not_kebab_words,
    ),
    (
        "stripe_secret_key",
        re.compile(r"(?<![A-Za-z0-9])(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}(?![A-Za-z0-9])"),
        None,
    ),
    (
        "slack_token",
        re.compile(r"(?<![A-Za-z0-9])xox[abpors]-[A-Za-z0-9-]{16,}(?![A-Za-z0-9-])"),
        None,
    ),
    (
        "aws_access_key_id",
        re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Z0-9])"),
        None,
    ),
    (
        "google_api_key",
        re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{30,}(?![0-9A-Za-z_-])"),
        None,
    ),
    (
        "google_oauth_client_secret",
        re.compile(r"(?<![A-Za-z0-9])GOCSPX-[0-9A-Za-z_-]{20,}(?![0-9A-Za-z_-])"),
        None,
    ),
    (
        "google_oauth_access_token",
        re.compile(r"(?<![A-Za-z0-9])ya29\.[0-9A-Za-z_-]{20,}(?![0-9A-Za-z_-])"),
        None,
    ),
    (
        "huggingface_token",
        re.compile(r"(?<![A-Za-z0-9])hf_[A-Za-z0-9]{30,}(?![A-Za-z0-9])"),
        None,
    ),
    (
        "npm_token",
        re.compile(r"(?<![A-Za-z0-9])npm_[A-Za-z0-9]{30,}(?![A-Za-z0-9])"),
        None,
    ),
    (
        "jwt",
        _JWT,
        _jwt_header_is_json,
    ),
    (
        "slack_webhook_url",
        re.compile(r"https?://hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9_/-]{16,}", re.IGNORECASE),
        None,
    ),
    (
        "discord_webhook_url",
        re.compile(
            r"https?://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/[0-9]{5,}/[A-Za-z0-9._-]{20,}",
            re.IGNORECASE,
        ),
        None,
    ),
    (
        "telegram_bot_token_url",
        re.compile(r"https?://api\.telegram\.org/(?:file/)?bot[0-9]{5,}:[A-Za-z0-9_-]{30,}", re.IGNORECASE),
        None,
    ),
    (
        "signed_url_parameter",
        re.compile(
            r"[?&](?:x-amz-(?:signature|credential|security-token)|x-goog-(?:signature|credential)|sig)"
            r"=[^&#\s\"'<>]{8,}",
            re.IGNORECASE,
        ),
        None,
    ),
    (
        "bearer_credential",
        re.compile(r"\bbearer\s+([A-Za-z0-9._~+/=-]{8,})", re.IGNORECASE),
        _bearer_credential,
    ),
)

_PEM_BEGIN = re.compile(r"-----BEGIN ([A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?)-----", re.IGNORECASE)
_SERVICE_ACCOUNT_TYPE = re.compile(r"\"type\"\s*:\s*\"service_account\"")
_SERVICE_ACCOUNT_PRIVATE_KEY = re.compile(r"\"private_key\"\s*:")

_PATTERN_ORDER = {
    pattern_id: index
    for index, pattern_id in enumerate(
        ("pem_private_key", "gcp_service_account_json", *(entry[0] for entry in _VALUE_PATTERNS))
    )
}

VALUE_PATTERN_IDS: tuple[str, ...] = tuple(_PATTERN_ORDER)


_PEM_BODY = re.compile(r"\s*(?:[A-Za-z-]+:[^\n]*\n\s*)*([A-Za-z0-9+/=]{8,})")


def _pem_body_end(text: str, marker_end: int) -> int | None:
    """End of the key material after a BEGIN marker: a base64 run on a later line or with base64 symbols."""

    body = _PEM_BODY.match(text, marker_end)
    if body is None:
        return None
    run = body.group(1)
    on_new_line = "\n" in text[marker_end : body.start(1)]
    base64_symbols = any(character.isdigit() or character in "+/" for character in run)
    mixed_case = len(run) >= 16 and not run.islower() and not run.isupper()
    if on_new_line or base64_symbols or mixed_case:
        return body.end()
    return None


def _pem_hits(text: str) -> Iterator[ValueHit]:
    for begin in _PEM_BEGIN.finditer(text):
        label = re.escape(begin.group(1))
        end = re.compile(rf"-----END {label}-----", re.IGNORECASE).search(text, begin.end())
        if end is not None:
            yield ValueHit("pem_private_key", begin.start(), end.end())
            continue
        # A truncated block still carries key material after the marker; a bare
        # BEGIN marker quoted in prose ("never print the BEGIN line") does not.
        # The literal marker text is deliberately not reproduced here: the
        # repository hygiene gate scans this file too, and a quoted marker is
        # indistinguishable from a real one to a line-oriented scanner.
        body_end = _pem_body_end(text, begin.end())
        if body_end is not None:
            yield ValueHit("pem_private_key", begin.start(), body_end)


def _service_account_hits(text: str) -> Iterator[ValueHit]:
    kind = _SERVICE_ACCOUNT_TYPE.search(text)
    private_key = _SERVICE_ACCOUNT_PRIVATE_KEY.search(text)
    if kind is None or private_key is None:
        return
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            document = json.loads(stripped)
        except ValueError:
            document = None
        if isinstance(document, dict) and document.get("type") == "service_account" and "private_key" in document:
            start = len(text) - len(text.lstrip())
            yield ValueHit("gcp_service_account_json", start, start + len(stripped))
            return
    yield ValueHit(
        "gcp_service_account_json",
        min(kind.start(), private_key.start()),
        max(kind.end(), private_key.end()),
    )


def scan_value(text: str) -> list[ValueHit]:
    """Credential-shaped spans in ``text``, ordered by position.

    A span contained in another reported span is dropped; for identical spans
    the more specific (earlier-listed) pattern id is kept, so an ``sk-ant-`` key
    is reported as ``anthropic_api_key`` only.
    """

    if not isinstance(text, str) or not text:
        return []
    found: list[ValueHit] = [*_pem_hits(text), *_service_account_hits(text)]
    for pattern_id, pattern, check in _VALUE_PATTERNS:
        for match in pattern.finditer(text):
            if check is None or check(match):
                found.append(ValueHit(pattern_id, match.start(), match.end()))
    if not found:
        return []
    found.sort(key=lambda hit: (hit.start, -hit.end, _PATTERN_ORDER[hit.pattern_id]))
    kept: list[ValueHit] = []
    for hit in found:
        if any(other.start <= hit.start and hit.end <= other.end for other in kept):
            continue
        kept.append(hit)
    return kept


__all__ = [
    "VALUE_PATTERN_IDS",
    "ValueHit",
    "redact_jwts",
    "scan_value",
]
