"""Rates a verified card says will CHANGE on a stated date.

WHY THIS EXISTS
---------------
The sha-pinned Anthropic snapshot prices Claude Sonnet 5 on TWO rows, not one::

    | Claude Sonnet 5 through August 31, 2026    | $2 | $2.50 | ... | $0.20 | $10 |
    | Claude Sonnet 5 starting September 1, 2026 | $3 | $3.75 | ... | $0.30 | $15 |

    "Introductory pricing of $2/$10 per million input/output tokens is in effect
     through August 31, 2026, after which the standard pricing of $3/$15 per
     million input/output tokens will take effect."

The card was transcribed with the INTRODUCTORY row as the model's rate and the
standard row as a comment. That encoding has one silent failure built into it: at
00:00 on 2026-09-01 the card keeps returning $2/$10 and nothing in the system
notices. ``effective_date`` was declared as a source condition in
``rate_card_provenance.py`` and consumed nowhere, so it produced no accuracy signal
either — the model would simply have been billed at 2/3 price, indefinitely.

So the direction is inverted here. **The card holds the ENDURING rate; a window
holds the time-boxed exception.** When a window lapses, resolution falls back to the
card, which is already the correct post-window price. Nothing to remember, nothing
to edit on the day it expires. Encoding it the other way round — promotional price
in the card, standard price in a comment — is precisely what breaks silently.

HOW IT IS CONSUMED
------------------
* ``runtime/rate_card.py`` overlays the covering window on the DEFAULT card only. An
  env override is the operator's explicit rate; overlaying a schedule on top of it
  would substitute our opinion for theirs.
* Both pricing engines publish the applied window in ``pricing_conditions``.
* ``flows/payloads.py`` treats the ``effective_date`` source condition as preserved
  for a model with no schedule (vacuously — nothing to lose) and for a request scope
  (one request has one date), and as UNPRESERVED for a window aggregate over a
  scheduled model, because a 30-day sum that straddles the cutover genuinely cannot
  be priced at one rate.

WHAT THIS DOES NOT DO
---------------------
Windows resolve against a supplied billing date that defaults to today (UTC). The
provider's card does not state which timezone its cutover uses, so a request within
a few hours of the boundary may be billed by the provider under the other row; that
residual is left unmodeled rather than invented.

Pricing a HISTORICAL entry correctly also needs the REST of its card as of that
date, which this repository does not keep — the ledger persists no cost and no
rate-card version. ``as_of`` narrows the error to the scheduled models it can
actually decide; it does not make the card retroactive.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timezone
from typing import Any, Final

# Each window is a full row of the provider's pricing table, not a patch on one.
# Resolution REPLACES the card's rates with ``rates`` rather than merging them, so a
# window can never inherit a stale field from the row it is standing in for.
_RATE_WINDOWS: Final[tuple[dict[str, Any], ...]] = (
    {
        "window_id": "claude-sonnet-5-introductory-pricing",
        "provider": "anthropic",
        "model_key": "claude-sonnet-5",
        # Open-ended start: the introductory price was in effect before this card was
        # pinned, so there is no verified start date to claim.
        "starts_on": None,
        # Inclusive — the card says "through August 31, 2026".
        "ends_on": "2026-08-31",
        "rates": {
            "input_per_million": 2.0,
            "output_per_million": 10.0,
            "cached_input_per_million": 0.2,
            "cache_write_per_million": 2.5,
        },
    },
)


def _parse(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


_WINDOWS_BY_MODEL: dict[tuple[str, str], tuple[tuple[date | None, date | None, dict[str, Any]], ...]] = {}
for _window in _RATE_WINDOWS:
    _key = (str(_window["provider"]).lower(), str(_window["model_key"]).lower())
    _WINDOWS_BY_MODEL[_key] = _WINDOWS_BY_MODEL.get(_key, ()) + (
        (_parse(_window["starts_on"]), _parse(_window["ends_on"]), _window),
    )


def billing_date(value: date | datetime | None = None) -> date:
    """Normalize a billing instant to the UTC calendar day the rate is decided on.

    ``None`` means "now". Naive datetimes are read as UTC, matching how this
    repository stores timestamps.
    """

    if value is None:
        return datetime.now(timezone.utc).date()
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.date()
        return value.astimezone(timezone.utc).date()
    return value


def get_rate_window(
    provider: str | None,
    model_key: str | None,
    *,
    as_of: date | datetime | None = None,
) -> dict[str, Any] | None:
    """The scheduled window covering ``as_of`` for a RESOLVED (provider, model_key)."""

    windows = _WINDOWS_BY_MODEL.get(
        (str(provider or "").strip().lower(), str(model_key or "").strip().lower())
    )
    if not windows:
        return None
    day = billing_date(as_of)
    for starts_on, ends_on, window in windows:
        if starts_on is not None and day < starts_on:
            continue
        if ends_on is not None and day > ends_on:
            continue
        return deepcopy(window)
    return None


def model_has_rate_schedule(provider: str | None, model_key: str | None) -> bool:
    """Whether this model's rate is dated at all — i.e. whether a date can change it.

    A model with no schedule preserves ``effective_date`` vacuously; raising the
    caveat for it would report a loss that cannot happen.
    """

    return (
        str(provider or "").strip().lower(),
        str(model_key or "").strip().lower(),
    ) in _WINDOWS_BY_MODEL


def get_rate_windows() -> list[dict[str, Any]]:
    return deepcopy(list(_RATE_WINDOWS))


__all__ = [
    "billing_date",
    "get_rate_window",
    "get_rate_windows",
    "model_has_rate_schedule",
]
