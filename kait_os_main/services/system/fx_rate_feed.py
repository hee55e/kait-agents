"""Sourced automatic USD→KRW quotes for monthly cost accounting.

A quote is evidence, never authority: each one carries the exact source URL and
the source-published effective date so a reviewer can re-fetch and verify the
number independently. Callers must keep the honest missing/stale presentation
when every source fails instead of substituting a fabricated rate.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Callable, Sequence

import httpx

logger = logging.getLogger(__name__)

FRANKFURTER_URL = "https://api.frankfurter.dev/v1/latest?base=USD&symbols=KRW"
OPEN_ER_API_URL = "https://open.er-api.com/v6/latest/USD"

_FEED_TIMEOUT_SECONDS = 6.0

# Guards against inverted-pair or unit-shifted source glitches; USD/KRW has
# never left this window and a value outside it is corrupt, not news.
_SANE_RATE_MIN = Decimal(100)
_SANE_RATE_MAX = Decimal(1_000_000)


class FxRateFeedError(RuntimeError):
    """Raised when no configured FX source produced a usable USD→KRW quote."""


@dataclass(frozen=True)
class FxRateQuote:
    rate: Decimal
    effective_date: date
    source_name: str
    source_ref: str


def _sane_rate(value: Any) -> Decimal:
    rate = Decimal(str(value))
    if not rate.is_finite() or rate < _SANE_RATE_MIN or rate > _SANE_RATE_MAX:
        raise ValueError(f"implausible USD/KRW rate: {value!r}")
    return rate


def parse_frankfurter_payload(payload: dict[str, Any]) -> FxRateQuote:
    if str(payload.get("base", "")).upper() != "USD":
        raise ValueError(f"unexpected base currency: {payload.get('base')!r}")
    rate = _sane_rate(payload["rates"]["KRW"])
    effective = date.fromisoformat(str(payload["date"]))
    return FxRateQuote(
        rate=rate,
        effective_date=effective,
        source_name="frankfurter.dev (ECB reference)",
        source_ref=f"{FRANKFURTER_URL} · date={effective.isoformat()} · KRW={rate}",
    )


def parse_open_er_api_payload(payload: dict[str, Any]) -> FxRateQuote:
    if payload.get("result") != "success":
        raise ValueError(f"open.er-api result={payload.get('result')!r}")
    if str(payload.get("base_code", "")).upper() != "USD":
        raise ValueError(f"unexpected base currency: {payload.get('base_code')!r}")
    rate = _sane_rate(payload["rates"]["KRW"])
    effective = datetime.fromtimestamp(int(payload["time_last_update_unix"]), tz=UTC).date()
    return FxRateQuote(
        rate=rate,
        effective_date=effective,
        source_name="open.er-api.com (ExchangeRate-API)",
        source_ref=f"{OPEN_ER_API_URL} · date={effective.isoformat()} · KRW={rate}",
    )


_SOURCES: tuple[tuple[str, str, Callable[[dict[str, Any]], FxRateQuote]], ...] = (
    ("frankfurter", FRANKFURTER_URL, parse_frankfurter_payload),
    ("open.er-api", OPEN_ER_API_URL, parse_open_er_api_payload),
)


def select_best_quote(quotes: Sequence[FxRateQuote]) -> FxRateQuote:
    if not quotes:
        raise FxRateFeedError("no FX quotes to select from")
    return max(quotes, key=lambda quote: quote.effective_date)


async def _fetch_source(
    client: httpx.AsyncClient,
    name: str,
    url: str,
    parse: Callable[[dict[str, Any]], FxRateQuote],
) -> FxRateQuote:
    response = await client.get(url)
    response.raise_for_status()
    return parse(response.json())


async def fetch_usd_krw_quote(*, timeout_seconds: float = _FEED_TIMEOUT_SECONDS) -> FxRateQuote:
    async with httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=True) as client:
        results = await asyncio.gather(
            *(_fetch_source(client, name, url, parse) for name, url, parse in _SOURCES),
            return_exceptions=True,
        )
    quotes: list[FxRateQuote] = []
    failures: list[str] = []
    for (name, _url, _parse), result in zip(_SOURCES, results):
        if isinstance(result, FxRateQuote):
            quotes.append(result)
        else:
            failures.append(f"{name}: {result}")
            logger.warning("FX source %s failed: %s", name, result)
    if not quotes:
        raise FxRateFeedError("; ".join(failures))
    return select_best_quote(quotes)


__all__ = [
    "FRANKFURTER_URL",
    "OPEN_ER_API_URL",
    "FxRateFeedError",
    "FxRateQuote",
    "fetch_usd_krw_quote",
    "parse_frankfurter_payload",
    "parse_open_er_api_payload",
    "select_best_quote",
]
