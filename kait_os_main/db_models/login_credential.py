"""Durable owner login credentials, encrypted at rest (``services/identity/login_credential_vault.py`` is the only reader).

One row = one saved sign-in for one Owner account on one exact HTTPS origin. Both halves are
sealed with ``SecretEncryption`` under the Owner-scoped derived key, so a row is unreadable
without the Owner's master key and a different Owner can never decrypt it.

**Several accounts may share one origin.** A site is not an identity: the Owner's primary and
secondary Google accounts are two saved sign-ins for ``https://accounts.google.com`` and both
must survive. The natural key is therefore ``(user_id, origin, account_key)``, where
``account_key`` is a keyed digest of the identifier (``SecretEncryption.fingerprint``) rather
than the identifier itself — the same account saved twice still replaces, a different account
coexists, and no plaintext identifier is added to the table just to tell them apart.

This table deliberately has **no expiry column**. A saved sign-in is not a live transaction:
the Owner either saved it or did not. Nothing here is bound to an execution, a lease, or a
process generation, so a restart cannot invalidate it and no card has to be reissued.

``status='revoked'`` is a tombstone kept so a deleted credential cannot be silently recreated
by a stale client; the vault deletes the sealed material at the same time.
"""

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, String, Text, UniqueConstraint

from kait_os_main.db_models.database import Base
from kait_os_main.db_models.types import UUIDType
from kait_os_main.utils.datetime_utils import get_utc_now


class LoginCredential(Base):
    __tablename__ = "login_credentials"

    credential_id = Column(UUIDType(), primary_key=True)
    user_id = Column(UUIDType(), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    # Exact canonical origin ("https://accounts.spotify.com"). Never a path, query or wildcard:
    # a saved sign-in may only ever be replayed at the site that received it.
    origin = Column(String(270), nullable=False)
    # Keyed digest of the identifier, never the identifier itself. Empty only for rows written
    # before multi-account support; the vault adopts those on their next save of the same account.
    account_key = Column(String(64), nullable=False, default="")
    label = Column(String(255), nullable=False, default="")
    description = Column(String(500), nullable=False, default="")
    identifier_encrypted = Column(Text, nullable=False)
    password_encrypted = Column(Text, nullable=False)
    status = Column(String(16), nullable=False, default="active")
    created_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=get_utc_now)
    last_used_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("user_id", "origin", "account_key", name="uq_login_credentials_user_origin_account"),
        CheckConstraint("status IN ('active', 'revoked')", name="ck_login_credentials_status"),
        Index("ix_login_credentials_user_status", "user_id", "status"),
    )
