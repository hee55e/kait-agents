"""Fail-closed screening of user-profile text before it becomes model context.

``User.full_name`` / ``User.username`` / ``User.description`` are free-form and
are projected into every model request (the ``user_profile`` filter, the request
identity block, prompt-variable speaker bindings, and the ``user_profile`` tool).
A credential pasted into a bio therefore becomes part of every prompt.

This owner answers exactly one question: **may this field be projected at all?**
It never rewrites, masks or truncates the value, and it never returns or logs the
value. A field that is credential-bearing is excluded as a whole (fail closed),
because a partially masked credential is still a credential and a redaction
marker invites the model to ask for the rest.

The credential decision itself is not re-implemented here: ``scan_value`` owns
credential-shaped values and ``classify_key`` owns credential labels. This module
adds only the profile policy on top of those two decisions:

* any credential-shaped value anywhere in the text (provider key prefixes, JWT,
  PEM block, service-account JSON, signed URL parameters, webhook URLs, bearer);
* an explicit credential label followed by a value in Korean/English free text
  (``비밀번호는 ...``, ``password: ...``, ``api key = ...``);
* a ``name: value`` / ``name=value`` pair whose name classifies as a credential
  (``client_secret=``, ``x-api-key:``, ``refresh_token=``) — this is what covers
  aliases that no fixed label list would enumerate.

False positives are accepted and are the intended direction: an excluded field
only removes context, while an included credential is unrecoverable. Ordinary
profile prose (``KAIT builder & owner``, ``백엔드 개발자입니다``) matches nothing.
"""

from __future__ import annotations

import re
from html import unescape
from typing import TYPE_CHECKING

from kait_os_main.core.common.secret_classifier import KeyClass, classify_key, sanitize_url, scan_value

if TYPE_CHECKING:
    from kait_os_main.schemas.context import ContextPart

_PROFILE_SOURCE = 'user_profile_filter'
_URL = re.compile(r"(?:[a-z][a-z0-9+.-]{0,31}:)?//[^\s<>\"'`]+", re.I)
_MAX_FIELD = 64_000

# ASCII credential labels. The trailing lookahead keeps ordinary words that only
# start with a label out of the match ("tokens", "tokenizing", "secrets").
_ASCII_LABEL = (
    r"(?<![\w])(?:password|passwd|pwd|passphrase|passcode|secret|credential|credentials|"
    r"api[\s_\-]*key|access[\s_\-]*key|secret[\s_\-]*key|private[\s_\-]*key|signing[\s_\-]*key|"
    r"client[\s_\-]*secret|auth[\s_\-]*token|access[\s_\-]*token|refresh[\s_\-]*token|"
    r"bearer|otp)(?![\w])"
)
# Korean has no word boundary, so the only excluded continuation is the
# nominalizer 화: 암호화/토큰화 mean encryption/tokenization, not a credential.
_KOREAN_LABEL = (
    r"(?:비밀번호|비번|패스워드|암호|인증번호|인증키|접근키|시크릿|토큰|비밀\s*키|공용\s*키|"
    r"api\s*키|액세스\s*키|서비스\s*키)(?!화)"
)
_LABEL = rf"(?:{_ASCII_LABEL}|{_KOREAN_LABEL})"
# Korean particles, an explicit separator or up to a few spaces may sit between
# the label and its value: "비밀번호는 hunter2", "password: hunter2", "api key=x".
_GAP = r"(?:은|는|이|가|을|를|의|에|도|만|과|와|로|으로|값|정보|키)?[\s:=：\-–—>»]{0,4}"
_VALUE = r"[^\s,;'\"<>]{3,}"

_LABELED_VALUE = re.compile(rf"{_LABEL}(?P<gap>{_GAP})(?P<value>{_VALUE})", re.IGNORECASE)
_EXPLICIT_SEPARATOR = re.compile(r"[:=：]")
# Match the header only: 'note: client_secret=...' must inspect both keys.
_KEY_VALUE = re.compile(r"(?<!\w)(?P<key>[A-Za-z][\w.\-]{0,64})['\"]?\s*[:=：]\s*(?=['\"]?[^\s,;'\"<>])")
_QUOTED_LABEL = re.compile(rf"{_LABEL}['\"]?{_GAP}['\"][^'\"\s]", re.I)


def _value_is_credential_like(token: str) -> bool:
    """A value token that is not a plain word (digit, symbol or mixed script).

    Without an explicit separator this is what separates ``비밀번호는 hunter2``
    from prose such as ``비밀번호 정책이 엄격합니다``.
    """

    return any(not character.isalpha() for character in token)


def is_credential_bearing_text(value: object) -> bool:
    """Whether this profile text must be excluded from model context."""

    if not isinstance(value, str) or not value.strip():
        return False
    if len(value) > _MAX_FIELD or scan_value(value) or _QUOTED_LABEL.search(value):
        return True
    if '//' in value and any(sanitize_url(m[0])[1] for m in _URL.finditer(value)):
        return True
    for match in _LABELED_VALUE.finditer(value):
        if _EXPLICIT_SEPARATOR.search(match.group("gap")) or _value_is_credential_like(match.group("value")):
            return True
    for match in _KEY_VALUE.finditer(value):
        if classify_key(match.group("key")) is KeyClass.SECRET:
            return True
    return False


def screen_rendered_profile(parts: list[ContextPart], slots: dict | None) -> list[ContextPart]:
    """Check pre-existing cached or pinned profile XML before any size clipping.

    Old renders have no reliable field boundaries. Drop the entire suspect part
    and invalidate its delivery slot, never edit the shared part or source row.
    """
    kept = []
    for part in parts:
        if (part.metadata or {}).get('source_filter') == _PROFILE_SOURCE:
            rendered = part.content
            if (not isinstance(rendered, str) or is_credential_bearing_text(rendered)
                    or ('&' in rendered and is_credential_bearing_text(unescape(rendered)))):
                if slots is not None and _PROFILE_SOURCE in slots:
                    slots[_PROFILE_SOURCE] = {'state': 'suspended'}
                continue
        kept.append(part)
    return parts if len(kept) == len(parts) else kept


__all__ = ["is_credential_bearing_text", "screen_rendered_profile"]
