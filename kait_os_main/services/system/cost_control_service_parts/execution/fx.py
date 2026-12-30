"""USD/KRW FX evidence: lookup, freshness policy and opt-in auto-feed refresh."""

from __future__ import annotations

import logging
import os
import time as time_module
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.db_models.cost_control import CostFxRate
from kait_os_main.schemas.cost_control import FxRateDescriptor, FxRateUpsert

from ..core.accounting import _as_decimal, _MonthWindow

logger = logging.getLogger(__name__)

_FX_AUTOFEED_ENV_KEY = "KAIT_COST_FX_AUTOFEED"
_FX_REFRESH_COOLDOWN_SECONDS = 6 * 3600.0
_FX_MAX_AGE_DAYS = 1


class CostFxRateMixin:
    """Resolve the FX rate a month summary may use and refresh it when allowed.

    A stale or previous-month rate is surfaced but never used for conversion.
    Auto-feed refresh is opt-in via ``KAIT_COST_FX_AUTOFEED`` and rate-limited
    per user; every persisted quote is audited through ``upsert_fx_rate``.
    """

    async def _load_fx_rate(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        window: _MonthWindow,
    ) -> CostFxRate | None:
        stmt = (
            select(CostFxRate)
            .where(
                CostFxRate.user_id == user_id,
                CostFxRate.base_currency == "USD",
                CostFxRate.quote_currency == "KRW",
                CostFxRate.effective_date < window.end_date,
            )
            .order_by(CostFxRate.effective_date.desc(), CostFxRate.updated_at.desc())
            .limit(1)
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    def _build_fx_descriptor(
        self,
        row: CostFxRate | None,
        *,
        window: _MonthWindow,
    ) -> tuple[FxRateDescriptor, Decimal | None]:
        if row is None:
            return FxRateDescriptor(status="missing"), None
        stale = row.verification_status == "stale" or row.effective_date < window.start_date
        status = "stale" if stale else "available"
        descriptor = FxRateDescriptor(
            status=status,
            base_currency=row.base_currency,
            quote_currency=row.quote_currency,
            rate=float(row.rate),
            effective_date=row.effective_date,
            source_name=row.source_name,
            source_ref=row.source_ref,
            verification_status=row.verification_status,
        )
        return descriptor, None if stale else _as_decimal(row.rate)

    def _fx_autofeed_enabled(self) -> bool:
        if self._fx_quote_fetcher is None:
            return False
        flag = str(os.getenv(_FX_AUTOFEED_ENV_KEY, "")).strip().lower()
        return flag not in {"0", "false", "off", "disabled"}

    def _fx_needs_refresh(self, row: CostFxRate | None, *, window: _MonthWindow, today: date) -> bool:
        if not (window.start_date <= today < window.end_date):
            return False
        if row is None:
            return True
        if row.verification_status == "stale" or row.effective_date < window.start_date:
            return True
        return (today - row.effective_date).days > _FX_MAX_AGE_DAYS

    async def _maybe_refresh_fx_rate(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        window: _MonthWindow,
        fx_row: CostFxRate | None,
        now_utc: datetime,
    ) -> CostFxRate | None:
        if not self._fx_autofeed_enabled():
            return None
        if not self._fx_needs_refresh(fx_row, window=window, today=now_utc.date()):
            return None
        last_attempt = self._fx_refresh_attempts.get(user_id)
        attempt_at = time_module.monotonic()
        if last_attempt is not None and attempt_at - last_attempt < self._fx_refresh_cooldown_seconds:
            return None
        self._fx_refresh_attempts[user_id] = attempt_at
        try:
            quote = await self._fx_quote_fetcher()
        except Exception as exc:
            logger.warning("USD/KRW FX auto-feed fetch failed; dashboard keeps unconverted USD: %s", exc)
            return None
        if quote.effective_date > now_utc.date():
            logger.warning("USD/KRW FX auto-feed returned future-dated quote %s; discarded", quote.effective_date)
            return None
        try:
            await self.upsert_fx_rate(
                db,
                user_id=user_id,
                actor_user_id=None,
                payload=FxRateUpsert(
                    rate=float(quote.rate),
                    effective_date=quote.effective_date,
                    source_name=quote.source_name,
                    source_ref=quote.source_ref,
                    verification_status="verified",
                    reason=(
                        "Automatic USD/KRW feed refresh; the recorded source URL and "
                        "effective date allow independent re-verification."
                    ),
                ),
            )
            await db.commit()
        except Exception as exc:
            logger.warning("USD/KRW FX auto-feed persist failed: %s", exc)
            await db.rollback()
            return None
        return await self._load_fx_rate(db, user_id=user_id, window=window)
