"""Sensitive (password / PIN / one-time code) fields: the single owner.

Two separate questions, never mixed:

* **Is this a secure field?** (decides ``COMPUTER_USE_CONFIG.
  allow_sensitive_field_input``): only a platform fact. Either the backend's
  own per-element report (``reported``: e.g. UI Automation ``IsPassword`` or a
  classic edit control's password style, as the binding supplies it), or a
  secure-text *role* token from a closed list (macOS ``AXSecureTextField``,
  AT-SPI ``password text``, XAML ``PasswordBox``). Roles are platform
  identifiers, not UI language, so this is locale-independent. Labels, names
  and titles never decide: an English substring rule refused "Shopping cart"
  and "Spinner" and still missed "비밀번호".
* **Should this text be hidden from the model?** (redaction only): a
  whole-word hint over a label or an accessibility-tree line
  (:func:`mentions_credential`). It may hide more than the secure fields; it
  never refuses input.

Imports nothing outside the standard library.
"""

from __future__ import annotations

import re

# Casefolded, whitespace-trimmed role tokens that *are* secure text fields on
# some platform. A closed list: anything else is not a secure-field fact.
SECURE_TEXT_FIELD_ROLES = frozenset(
    {
        "axsecuretextfield",  # macOS accessibility role / subrole
        "securetextfield",
        "password text",  # AT-SPI ROLE_PASSWORD_TEXT (Linux)
        "password_text",
        "passwordtext",
        "passwordbox",  # XAML PasswordBox (Windows)
    }
)

# Redaction hint terms (English and Korean). Whole words only: "PIN" but not
# "Spinner", "암호" but not "암호화".
CREDENTIAL_HINT_TERMS: tuple[str, ...] = (
    "password", "passwords", "passwd", "passcode", "passphrase", "pin", "otp", "cvv", "cvc",
    "credential", "credentials", "one-time code", "one time code", "onetime code",
    "verification code", "security code", "authentication code",
    "비밀번호", "암호", "인증번호", "보안코드", "보안 코드", "비번",
)

_HINT = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(term).replace(r"\ ", r"\s+") for term in CREDENTIAL_HINT_TERMS) + r")(?!\w)",
    re.IGNORECASE,
)


def is_secure_text_field(*, reported: object = None, role: str | None = None) -> bool:
    """Whether the platform says this element is a secure (password) field.

    ``reported`` is the backend's own per-element fact; any truthy report
    counts (fail closed). ``role`` counts only as an exact secure-text role
    token. There is deliberately no label parameter.
    """
    if reported:
        return True
    if not isinstance(role, str):
        return False
    return role.strip().casefold() in SECURE_TEXT_FIELD_ROLES


def mentions_credential(text: str | None) -> bool:
    """Redaction hint only: does ``text`` name a credential as a whole word?"""
    if not isinstance(text, str) or not text:
        return False
    return _HINT.search(text) is not None


__all__ = [
    "CREDENTIAL_HINT_TERMS",
    "SECURE_TEXT_FIELD_ROLES",
    "is_secure_text_field",
    "mentions_credential",
]
