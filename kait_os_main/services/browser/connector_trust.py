"""Database-backed pairing trusts for the browser connector hub (table ``browser_connector_trusts``).

Implements ``user_chrome_relay.trust_store.TrustStore``. The pairing key K is stored only as
``SecretEncryption.encrypt_secrets(user_id, {"k": <base64url K>, "g": "1"})`` - the same per-user
at-rest encryption as the user environment secrets - and is decrypted only inside this module to
build a :class:`TrustRecord` for the hub. No API, event or log ever carries it.

Honest limit (documented for the owner as well): at-rest encryption protects the key from someone
who copies the database alone. Code running as the owner's own OS user can read both the
database and the master key file of a packaged install, exactly as it can read the browser's
profile where the extension keeps its copy.

Every method raises ``TrustStoreUnavailableError`` when the table is missing (a backend that has
not run the migration yet) or the database fails, so the hub and Studio report
``trust_store_unavailable`` instead of pretending there are no pairings.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.browser_connector_trust import BrowserConnectorTrust
from kait_os_main.services.browser.user_chrome_relay.connector_crypto import (
    ConnectorCryptoError,
    b64u,
    unb64u,
)
from kait_os_main.services.browser.user_chrome_relay.trust_store import (
    REVOKED_BY_VALUES,
    TRUST_STATUS_ACTIVE,
    TRUST_STATUS_PENDING,
    TRUST_STATUS_REVOKED,
    TrustRecord,
    TrustStoreUnavailableError,
)

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
Encrypt = Callable[[str, dict[str, str]], str]
Decrypt = Callable[[str, str], dict[str, str]]


def _default_session_factory() -> AbstractAsyncContextManager[AsyncSession]:
    # The database module can rebind its session factory at runtime; resolve it per call.
    from kait_os_main.db_models import database as database_module

    return database_module.AsyncSessionLocal()


def _default_encrypt(user_id: str, secrets_map: dict[str, str]) -> str:
    from kait_os_main.core.security.encryption import SecretEncryption

    return SecretEncryption.encrypt_secrets(user_id, secrets_map)


def _default_decrypt(user_id: str, encrypted: str) -> dict[str, str]:
    from kait_os_main.core.security.encryption import SecretEncryption

    return SecretEncryption.decrypt_secrets(user_id, encrypted)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _parse_preferred_at(value: object) -> datetime | None:
    """The owner's default-browser choice, kept in the row's ``metadata`` as an ISO timestamp."""
    if not isinstance(value, str):
        return None
    try:
        return _aware(datetime.fromisoformat(value))
    except ValueError:
        return None


class DatabaseTrustStore:
    """``TrustStore`` over ``browser_connector_trusts`` (one short transaction per call)."""

    def __init__(
        self,
        *,
        session_factory: SessionFactory | None = None,
        encrypt: Encrypt | None = None,
        decrypt: Decrypt | None = None,
    ) -> None:
        self._session_factory = session_factory or _default_session_factory
        self._encrypt = encrypt or _default_encrypt
        self._decrypt = decrypt or _default_decrypt

    async def _run(self, operation: Callable[[AsyncSession], Awaitable[object]]) -> object:
        try:
            async with self._session_factory() as db:
                result = await operation(db)
                await db.commit()
                return result
        except SQLAlchemyError as exc:
            logger.warning("[ConnectorTrust] trust store unavailable: %s", type(exc).__name__)
            raise TrustStoreUnavailableError("browser connector trusts could not be read or written") from exc

    def _to_record(self, row: BrowserConnectorTrust) -> TrustRecord | None:
        user_id = str(row.user_id)
        try:
            secrets_map = self._decrypt(user_id, str(row.key_encrypted))
            key = unb64u(secrets_map.get("k"), length=32)
        except (ConnectorCryptoError, ValueError, TypeError, KeyError) as exc:
            # A key that no longer decrypts (master key changed) is not a usable trust.
            logger.warning("[ConnectorTrust] trust %s key could not be decrypted (%s)", str(row.trust_id)[:6], type(exc).__name__)
            return None
        except Exception as exc:  # cryptography.fernet.InvalidToken and friends
            logger.warning("[ConnectorTrust] trust %s key could not be decrypted (%s)", str(row.trust_id)[:6], type(exc).__name__)
            return None
        details = row.details if isinstance(row.details, dict) else {}
        hint = details.get("account_hint")
        return TrustRecord(
            preferred_at=_parse_preferred_at(details.get("preferred_at")),
            trust_id=str(row.trust_id),
            user_id=user_id,
            install_id=str(row.install_id),
            extension_id=str(row.extension_id),
            browser_family=str(row.browser_family),
            profile_directory=row.profile_directory,
            status=str(row.status),
            key=key,
            created_at=_aware(row.created_at) or datetime.now(UTC),
            key_created_at=_aware(row.key_created_at) or datetime.now(UTC),
            activated_at=_aware(row.activated_at),
            last_auth_at=_aware(row.last_auth_at),
            revoked_at=_aware(row.revoked_at),
            revoked_by=row.revoked_by,
            revoke_delivered_at=_aware(row.revoke_delivered_at),
            extension_version=str(row.extension_version or ""),
            browser_product=str(row.browser_product or ""),
            account_hint=hint if isinstance(hint, str) else "",
        )

    async def add_pending(self, record: TrustRecord) -> None:
        if record.status != TRUST_STATUS_PENDING:
            raise ValueError("a new trust starts as pending")
        encrypted = self._encrypt(record.user_id, {"k": b64u(record.key), "g": "1"})

        async def operation(db: AsyncSession) -> None:
            db.add(
                BrowserConnectorTrust(
                    trust_id=record.trust_id,
                    user_id=uuid.UUID(record.user_id),
                    install_id=record.install_id,
                    extension_id=record.extension_id,
                    browser_family=record.browser_family,
                    profile_directory=record.profile_directory,
                    status=TRUST_STATUS_PENDING,
                    key_encrypted=encrypted,
                    key_created_at=record.key_created_at,
                    created_at=record.created_at,
                    extension_version=record.extension_version[:64],
                    browser_product=record.browser_product[:128],
                    details={"account_hint": record.account_hint} if record.account_hint else {},
                )
            )

        await self._run(operation)

    async def _get_row(self, db: AsyncSession, trust_id: str) -> BrowserConnectorTrust | None:
        result = await db.execute(select(BrowserConnectorTrust).where(BrowserConnectorTrust.trust_id == trust_id))
        return result.scalar_one_or_none()

    async def activate(self, trust_id: str, *, at: datetime) -> TrustRecord | None:
        async def operation(db: AsyncSession) -> TrustRecord | None:
            result = await db.execute(
                update(BrowserConnectorTrust)
                .where(BrowserConnectorTrust.trust_id == trust_id, BrowserConnectorTrust.status == TRUST_STATUS_PENDING)
                .values(status=TRUST_STATUS_ACTIVE, activated_at=at, last_auth_at=at)
            )
            if result.rowcount != 1:
                return None
            row = await self._get_row(db, trust_id)
            return self._to_record(row) if row is not None else None

        outcome = await self._run(operation)
        return outcome if isinstance(outcome, TrustRecord) else None

    async def get(self, trust_id: str) -> TrustRecord | None:
        async def operation(db: AsyncSession) -> TrustRecord | None:
            row = await self._get_row(db, trust_id)
            return self._to_record(row) if row is not None else None

        outcome = await self._run(operation)
        return outcome if isinstance(outcome, TrustRecord) else None

    async def list_for_install(self, install_id: str) -> list[TrustRecord]:
        async def operation(db: AsyncSession) -> list[TrustRecord]:
            result = await db.execute(
                select(BrowserConnectorTrust)
                .where(BrowserConnectorTrust.install_id == install_id)
                .order_by(BrowserConnectorTrust.created_at.desc())
            )
            records = [self._to_record(row) for row in result.scalars().all()]
            return [record for record in records if record is not None]

        outcome = await self._run(operation)
        return list(outcome) if isinstance(outcome, list) else []

    async def record_auth(
        self, trust_id: str, *, at: datetime, extension_version: str, browser_product: str
    ) -> None:
        async def operation(db: AsyncSession) -> None:
            await db.execute(
                update(BrowserConnectorTrust)
                .where(BrowserConnectorTrust.trust_id == trust_id)
                .values(last_auth_at=at, extension_version=extension_version[:64], browser_product=browser_product[:128])
            )

        await self._run(operation)

    async def mark_revoked(self, trust_id: str, *, by: str, at: datetime) -> TrustRecord | None:
        if by not in REVOKED_BY_VALUES:
            raise ValueError(f"unknown revoker: {by!r}")

        async def operation(db: AsyncSession) -> TrustRecord | None:
            await db.execute(
                update(BrowserConnectorTrust)
                .where(BrowserConnectorTrust.trust_id == trust_id, BrowserConnectorTrust.status != TRUST_STATUS_REVOKED)
                .values(status=TRUST_STATUS_REVOKED, revoked_at=at, revoked_by=by)
            )
            row = await self._get_row(db, trust_id)
            return self._to_record(row) if row is not None else None

        outcome = await self._run(operation)
        return outcome if isinstance(outcome, TrustRecord) else None

    async def mark_preferred(self, trust_id: str, *, at: datetime) -> TrustRecord | None:
        async def operation(db: AsyncSession) -> TrustRecord | None:
            row = await self._get_row(db, trust_id)
            if row is None or row.status != TRUST_STATUS_ACTIVE:
                return None
            details = dict(row.details) if isinstance(row.details, dict) else {}
            details["preferred_at"] = at.isoformat()
            # A new dict object: the JSON column must see the change.
            row.details = details
            return self._to_record(row)

        outcome = await self._run(operation)
        return outcome if isinstance(outcome, TrustRecord) else None

    async def delete(self, trust_id: str) -> bool:
        async def operation(db: AsyncSession) -> bool:
            result = await db.execute(delete(BrowserConnectorTrust).where(BrowserConnectorTrust.trust_id == trust_id))
            return bool(result.rowcount)

        return bool(await self._run(operation))

    async def purge_tombstones(self, *, before: datetime) -> int:
        async def operation(db: AsyncSession) -> int:
            result = await db.execute(
                delete(BrowserConnectorTrust).where(
                    BrowserConnectorTrust.status == TRUST_STATUS_REVOKED,
                    BrowserConnectorTrust.revoked_at < before,
                )
            )
            return int(result.rowcount or 0)

        outcome = await self._run(operation)
        return outcome if isinstance(outcome, int) else 0


__all__ = ["DatabaseTrustStore"]
