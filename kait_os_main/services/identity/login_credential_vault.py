"""Durable encrypted Owner login vault — the only place a sign-in is ever held.

Three things live here and nothing else:

1. **The abstraction place.** A saved sign-in is sealed with ``SecretEncryption`` under the
   Owner-scoped derived key and stored in ``login_credentials``. There is no expiry column,
   no execution binding, no lease and no process generation. A restart cannot invalidate it,
   which is the whole point: a saved sign-in is not a live transaction.

2. **The AI-facing boundary.** ``list_saved`` returns metadata only (origin, label, when it
   was last used). ``open_for_fill`` is the single call that yields plaintext, and it is
   meant for the pinned browser recipient — never for a model context. A caller that is not
   the recipient has no business here, so the plaintext never crosses a tool result.

   One origin may hold several saved sign-ins (a primary and a secondary account). Nothing
   here guesses: ``open_for_fill`` takes an explicit ``credential_id`` when the caller knows
   which account it means, and otherwise resolves the most recently used one, then the most
   recently saved. That default is a stated rule, not a silent pick between equals.

3. **The Owner-facing read surface.** ``describe_for_owner`` returns the identifier in the
   clear — the Owner has to be able to tell which account is saved — and the password only
   as a fixed decorative mask that does not encode its real length. It is not a second
   plaintext exit: the password half is never decrypted on this path.

Nothing in this module writes to the journal, logs a secret, or returns one to the AI.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy import select

from kait_os_main.core.security.encryption import SecretEncryption
from kait_os_main.db_models.login_credential import LoginCredential
from kait_os_main.utils.datetime_utils import get_utc_now

MAX_IDENTIFIER = 512
MAX_PASSWORD = 1024
MAX_ORIGIN = 270
MAX_LABEL = 255
MAX_DESCRIPTION = 500
# A host label is letters/digits/hyphen; the last label is alphabetic. This rejects
# wildcards, underscores, spaces and other shapes a URL parser tolerates but a browser
# would not treat as the same site a credential was saved for.
_HOST = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$|^[0-9]{1,3}(?:\.[0-9]{1,3}){3}$")


def canonical_origin(origin: str) -> str | None:
    """Exact HTTPS origin only: no path, query, credentials, fragment or wildcard.

    A saved sign-in may only ever be replayed at the site that received it, so a looser
    match (subdomain, suffix, any path) would be a credential leak, not a convenience.
    """
    if type(origin) is not str or not origin or len(origin) > MAX_ORIGIN:
        return None
    parts = urlsplit(origin)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    host = parts.hostname
    # ``urlsplit`` accepts ``*.example.test`` and ``exa_mple.test``; neither is a site that
    # can receive this credential, so a stored row must never be keyed by one.
    if not _HOST.match(host):
        return None
    return f"{parts.scheme}://{parts.netloc}"


def _account_key(user_id: UUID, identifier: str) -> str:
    """Which account this is, without storing the account.

    A keyed digest of the identifier, so the same account is recognised again while the
    identifier stays sealed. Case and surrounding space are folded: sites treat an e-mail
    address as one identity regardless of case, so two spellings of one address are the same
    saved sign-in rather than two rows that make the fill-time choice ambiguous.
    """
    return SecretEncryption.fingerprint(str(user_id), identifier.strip().casefold())


def _seal(user_id: UUID, identifier: str, password: str) -> tuple[str, str]:
    key = str(user_id)
    return (
        SecretEncryption.encrypt_secrets(key, {"identifier": identifier}),
        SecretEncryption.encrypt_secrets(key, {"password": password}),
    )


def _open(user_id: UUID, identifier_encrypted: str, password_encrypted: str) -> tuple[str, str] | None:
    key = str(user_id)
    try:
        identifier = SecretEncryption.decrypt_secrets(key, identifier_encrypted).get("identifier")
        password = SecretEncryption.decrypt_secrets(key, password_encrypted).get("password")
    except Exception:
        # A row sealed under a different master key is unusable, not a retry prompt.
        return None
    if type(identifier) is not str or type(password) is not str:
        return None
    if not 0 < len(identifier) <= MAX_IDENTIFIER or not 0 < len(password) <= MAX_PASSWORD:
        return None
    return identifier, password


async def save(db, *, user_id: UUID, origin: str, identifier: str, password: str,
               label: str = "", description: str = "") -> UUID | None:
    saved_id = await stage_save(db, user_id=user_id, origin=origin, identifier=identifier,
                                password=password, label=label, description=description)
    if saved_id is not None:
        await db.commit()
    return saved_id


async def stage_save(db, *, user_id: UUID, origin: str, identifier: str, password: str,
                     label: str = "", description: str = "") -> UUID | None:
    """Create or replace the Owner's saved sign-in for one account on one exact origin.

    Replacing is deliberate *per account*: the Owner correcting a password should not have to
    delete a row first. A different account on the same origin is a different saved sign-in
    and coexists -- the Owner's primary and secondary accounts are both real.
    """
    canonical = canonical_origin(origin)
    if canonical is None:
        return None
    if type(identifier) is not str or type(password) is not str:
        return None
    if not 0 < len(identifier) <= MAX_IDENTIFIER or not 0 < len(password) <= MAX_PASSWORD:
        return None
    identifier_encrypted, password_encrypted = _seal(user_id, identifier, password)
    account_key = _account_key(user_id, identifier)
    row = await db.scalar(select(LoginCredential).filter_by(
        user_id=user_id, origin=canonical, account_key=account_key))
    if row is None:
        # A row saved before multi-account support has no account_key. Adopt it when its
        # sealed identifier is this same account, so re-saving does not fork a duplicate.
        for legacy in (await db.scalars(select(LoginCredential).filter_by(
                user_id=user_id, origin=canonical, account_key=""))).all():
            if _open_identifier(user_id, legacy.identifier_encrypted) == identifier:
                row = legacy
                break
    now = get_utc_now()
    if row is None:
        row = LoginCredential(
            credential_id=uuid4(), user_id=user_id, origin=canonical, account_key=account_key,
            label=(label or "")[:MAX_LABEL], description=(description or "")[:MAX_DESCRIPTION],
            identifier_encrypted=identifier_encrypted, password_encrypted=password_encrypted,
            status="active", created_at=now, updated_at=now,
        )
        db.add(row)
    else:
        row.account_key = account_key
        row.identifier_encrypted = identifier_encrypted
        row.password_encrypted = password_encrypted
        row.label = (label or row.label or "")[:MAX_LABEL]
        row.description = (description or row.description or "")[:MAX_DESCRIPTION]
        row.status = "active"
        row.updated_at = now
    return row.credential_id


async def list_saved(db, *, user_id: UUID) -> list[dict]:
    """Metadata only. This is what an AI surface is allowed to see."""
    rows = (await db.scalars(select(LoginCredential).filter_by(user_id=user_id, status="active")
                             .order_by(LoginCredential.updated_at.desc()))).all()
    return [
        {
            "credential_id": str(row.credential_id),
            "origin": row.origin,
            "label": row.label or "",
            "description": row.description or "",
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        }
        for row in rows
    ]


async def has_saved(db, *, user_id: UUID, origin: str) -> bool:
    canonical = canonical_origin(origin)
    if canonical is None:
        return False
    return await db.scalar(select(LoginCredential.credential_id)
                           .filter_by(user_id=user_id, origin=canonical, status="active")) is not None


async def accounts_for(db, *, user_id: UUID, origin: str) -> list[dict]:
    """Which saved sign-ins share this origin, in the order fill would resolve them.

    Metadata only, so a caller can tell "one account" from "several, and here is the default"
    without opening the vault.
    """
    canonical = canonical_origin(origin)
    if canonical is None:
        return []
    rows = await _active_rows(db, user_id=user_id, origin=canonical)
    return [
        {
            "credential_id": str(row.credential_id),
            "label": row.label or "",
            "description": row.description or "",
            "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }
        for row in rows
    ]


async def _active_rows(db, *, user_id: UUID, origin: str) -> list[LoginCredential]:
    """Active rows for one origin, most recently used first, then most recently saved."""
    rows = (await db.scalars(select(LoginCredential).filter_by(
        user_id=user_id, origin=origin, status="active"))).all()
    # Sorted in Python rather than SQL: NULL ordering differs between SQLite and PostgreSQL,
    # and the row count per origin is a handful of accounts, not a scan.
    return sorted(rows, key=lambda row: (row.last_used_at is not None,
                                         row.last_used_at or row.updated_at,
                                         row.updated_at), reverse=True)


async def open_for_fill(db, *, user_id: UUID, origin: str,
                        credential_id: UUID | None = None) -> tuple[str, str] | None:
    """The single plaintext exit. Recipient only -- never project this into a tool result.

    ``credential_id`` names the account when the caller knows it. Without it the default is
    the most recently used saved sign-in for the origin, then the most recently saved -- so a
    secondary account is reachable by naming it, and never by accident.
    """
    canonical = canonical_origin(origin)
    if canonical is None:
        return None
    if credential_id is not None:
        row = await db.scalar(select(LoginCredential).filter_by(
            user_id=user_id, origin=canonical, credential_id=credential_id, status="active"))
    else:
        rows = await _active_rows(db, user_id=user_id, origin=canonical)
        row = rows[0] if rows else None
    if row is None:
        return None
    opened = _open(user_id, row.identifier_encrypted, row.password_encrypted)
    if opened is None:
        return None
    row.last_used_at = get_utc_now()
    await db.commit()
    return opened


async def update_metadata(db, *, user_id: UUID, credential_id: UUID,
                          label: str | None = None,
                          description: str | None = None) -> bool:
    """Rename or describe a saved sign-in without touching the sealed secret.

    A name is the Owner's own bookkeeping (which account is which), so changing it must not
    require re-entering the password. ``None`` means "leave this field alone"; an empty string
    means "clear it".
    """
    row = await db.scalar(select(LoginCredential).filter_by(
        user_id=user_id, credential_id=credential_id, status="active"))
    if row is None:
        return False
    if label is not None:
        row.label = label[:MAX_LABEL]
    if description is not None:
        row.description = description[:MAX_DESCRIPTION]
    row.updated_at = get_utc_now()
    await db.commit()
    return True


async def revoke(db, *, user_id: UUID, credential_id: UUID) -> bool:
    """Delete the sealed material and keep a tombstone so a stale client cannot recreate it."""
    row = await db.scalar(select(LoginCredential).filter_by(user_id=user_id, credential_id=credential_id))
    if row is None:
        return False
    row.status = "revoked"
    row.identifier_encrypted = ""
    row.password_encrypted = ""
    row.updated_at = get_utc_now()
    await db.commit()
    return True


PASSWORD_MASK = "\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022"


def _open_identifier(user_id: UUID, identifier_encrypted: str) -> str | None:
    """Decrypt only the identifier half. The password half is never touched on this path."""
    try:
        identifier = SecretEncryption.decrypt_secrets(str(user_id), identifier_encrypted).get("identifier")
    except Exception:
        return None
    if type(identifier) is not str or not 0 < len(identifier) <= MAX_IDENTIFIER:
        return None
    return identifier


async def describe_for_owner(db, *, user_id: UUID) -> list[dict]:
    """Owner-facing read surface for the vault UI.

    The Owner must be able to see which account is saved for a site, so the identifier is
    returned in the clear. The password is returned as a fixed mask: a real length would
    leak a little, and the Owner does not need it to recognise their own sign-in.
    """
    rows = (await db.scalars(select(LoginCredential).filter_by(user_id=user_id, status="active")
                             .order_by(LoginCredential.updated_at.desc()))).all()
    described: list[dict] = []
    for row in rows:
        identifier = _open_identifier(user_id, row.identifier_encrypted)
        described.append(
            {
                "credential_id": str(row.credential_id),
                "origin": row.origin,
                "label": row.label or "",
                "description": row.description or "",
                "identifier": identifier or "",
                # False when the sealed row cannot be opened under the current master key, so
                # the UI can ask for a re-save instead of silently showing a blank field.
                "identifier_readable": identifier is not None,
                "password_masked": PASSWORD_MASK,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
            }
        )
    return described
