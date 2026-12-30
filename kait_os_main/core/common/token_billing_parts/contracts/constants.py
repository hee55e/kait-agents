from __future__ import annotations

_MILLION = 1_000_000
_RATE_CARD_VERSION = "2026-12-12"
_RATE_CARD_ENV_KEY = "KAIT_TOKEN_BILLING_RATE_CARD_JSON"

# Providers whose usage reports cache reads/writes as SEPARATE additive buckets
# (input_tokens excludes them). Every other provider reports cache buckets as
# subsets of input_tokens. Shared here so the billing payload and the cost-control
# settlement can never disagree on cache semantics.
ADDITIVE_CACHE_PROVIDERS: frozenset[str] = frozenset({"anthropic"})

# Providers whose published rate is not one number but a DAILY TIME-OF-DAY window
# (DeepSeek: peak 01:00-04:00 and 06:00-10:00 UTC Mon-Fri, off-peak = half).
# contracts/rate_schedule.py can only express DATE-based windows, so the card stores
# the PEAK (ceiling) rate and both pricing engines must stop calling that number
# exact: the real charge may be up to half of it. Shared here so the display payload
# and the settlement snapshot cannot disagree about how precise the rate is.
TIME_OF_DAY_CEILING_PROVIDERS: frozenset[str] = frozenset({"deepseek"})

# Provider labels that name a TRANSPORT, not a vendor with a published rate.
# KAIT's own direct/OpenRouter profiles declare `base_provider: custom`, so the live
# response path passes "custom" while the model is a DeepSeek/OpenAI/Anthropic one.
# A transport has no rate card of its own, so resolution must fall through to the
# vendor named by the model. Without that, the SAME tokens were priced by the
# dashboard (which passes no provider) and left unpriced on the per-response receipt
# (which passes the transport label) — one request, two answers.
# The reseller's markup is still unverifiable, so a rate reached this way is an
# estimate and never published as exact.
TRANSPORT_PROVIDER_LABELS: frozenset[str] = frozenset({"custom", "openrouter"})

# Pricing snapshot (USD per 1M tokens).
# - Primary source: provider official pricing pages (baseline 2026-07-31; additions through 2026-12-12)
# - Override via env: KAIT_TOKEN_BILLING_RATE_CARD_JSON
#
# 2026-07-30: the card previously stopped at 2026-03-07, so every model shipped
# after that date fell through to a family default. On live traffic that meant
# 98.4% of the last 30 days priced as `estimated_family_rate` — gpt-5.6-sol was
# billed at the gpt-5 rate ($1.25/$10) instead of its own ($5/$30), understating
# the window by ~7.7x. Models below carry rates verified against provider pricing
# pages on 2026-07-31 (kimi-k3 and the Claude 5 / Opus 4.5-4.8 / Sonnet 4.5-5
# generations added 2026-08-01 from the same pinned snapshots). Models still
# absent (gpt-5.3-codex-spark, gemini-3-*) have NO published rate we verified —
# they stay unpriced on purpose so the dashboard renders "—" rather than a
# fabricated zero.
_DEFAULT_RATE_CARD: dict[str, dict[str, dict[str, float]]] = {
    "openai": {
        "gpt-6.3-astra": {
            "input_per_million": 8.0,
            "output_per_million": 40.0,
            "cached_input_per_million": 0.4,
            "cache_write_per_million": 10.0,
        },
        "gpt-6.2-astra": {
            "input_per_million": 8.0,
            "output_per_million": 40.0,
            "cached_input_per_million": 0.4,
            "cache_write_per_million": 10.0,
        },
        "gpt-6.2-sol": {
            "input_per_million": 2.0,
            "output_per_million": 10.0,
            "cached_input_per_million": 0.1,
            "cache_write_per_million": 2.5,
        },
        "gpt-6.1-terra": {
            "input_per_million": 1.0,
            "output_per_million": 5.0,
            "cached_input_per_million": 0.05,
            "cache_write_per_million": 1.25,
        },
        # Verified 2026-12-12 against the official pricing page. These four were
        # published rows that the card simply did not carry, so every request to
        # them resolved to `none` and rendered as UNPRICED — the dashboard showed
        # "—" for a model the provider bills.
        "gpt-6.1-sol": {
            "input_per_million": 2.0,
            "output_per_million": 10.0,
            "cached_input_per_million": 0.1,
            "cache_write_per_million": 2.5,
        },
        "gpt-6-sol": {
            "input_per_million": 2.0,
            "output_per_million": 10.0,
            "cached_input_per_million": 0.2,
            "cache_write_per_million": 2.5,
        },
        "gpt-6-astra": {
            "input_per_million": 10.0,
            "output_per_million": 50.0,
            "cached_input_per_million": 1.0,
            "cache_write_per_million": 12.5,
        },
        "gpt-6-luna": {
            "input_per_million": 0.1,
            "output_per_million": 0.5,
            "cached_input_per_million": 0.01,
            "cache_write_per_million": 0.125,
        },
        "gpt-5.6-sol": {
            "input_per_million": 5.0,
            "output_per_million": 30.0,
            "cached_input_per_million": 0.5,
            "cache_write_per_million": 6.25,
        },
        "gpt-5.6-terra": {
            "input_per_million": 2.0,
            "output_per_million": 12.0,
            "cached_input_per_million": 0.2,
            "cache_write_per_million": 2.5,
        },
        "gpt-5.6-luna": {
            "input_per_million": 0.2,
            "output_per_million": 1.2,
            "cached_input_per_million": 0.02,
            "cache_write_per_million": 0.25,
        },
        "gpt-5.5": {
            "input_per_million": 5.0,
            "output_per_million": 30.0,
            "cached_input_per_million": 0.5,
        },
        # The five rows below were reaching the card through family fallback, which
        # is how a 24x error stayed invisible: `gpt-5.4-pro` was priced at the gpt-5
        # family rate ($1.25/$10) instead of its own ($30/$180), and `gpt-5.4-nano`
        # at 6.25x its real input price. A family estimate is honest only when no
        # exact row exists; here the exact row was published and simply not copied.
        "gpt-5.5-pro": {
            "input_per_million": 30.0,
            "output_per_million": 180.0,
        },
        "gpt-5.4": {
            "input_per_million": 2.5,
            "output_per_million": 15.0,
            "cached_input_per_million": 0.25,
        },
        "gpt-5.4-pro": {
            "input_per_million": 30.0,
            "output_per_million": 180.0,
        },
        "gpt-5.4-mini": {
            "input_per_million": 0.75,
            "output_per_million": 4.5,
            "cached_input_per_million": 0.075,
        },
        "gpt-5.4-nano": {
            "input_per_million": 0.2,
            "output_per_million": 1.25,
            "cached_input_per_million": 0.02,
        },
        "gpt-5.2": {
            "input_per_million": 1.75,
            "output_per_million": 14.0,
            "cached_input_per_million": 0.175,
        },
        "gpt-5.2-pro": {
            "input_per_million": 21.0,
            "output_per_million": 168.0,
        },
        # Both were falling to the gpt-5 family. `gpt-5-search-api` happened to
        # land on the right NUMBERS that way ($1.25/$10/$0.125) while still being
        # labelled an estimate, so the row is added to make the source exact rather
        # than to change the amount. `gpt-5.3-codex` was genuinely wrong by 0.71x.
        "gpt-5.3-codex": {
            "input_per_million": 1.75,
            "output_per_million": 14.0,
            "cached_input_per_million": 0.175,
        },
        "gpt-5-search-api": {
            "input_per_million": 1.25,
            "output_per_million": 10.0,
            "cached_input_per_million": 0.125,
        },
        "gpt-5": {
            "input_per_million": 1.25,
            "output_per_million": 10.0,
            "cached_input_per_million": 0.125,
        },
        "gpt-5.1": {
            "input_per_million": 1.25,
            "output_per_million": 10.0,
            "cached_input_per_million": 0.125,
        },
        "gpt-5-mini": {
            "input_per_million": 0.25,
            "output_per_million": 2.0,
            "cached_input_per_million": 0.025,
        },
        "gpt-5-nano": {
            "input_per_million": 0.05,
            "output_per_million": 0.4,
            "cached_input_per_million": 0.005,
        },
        "gpt-4.1": {
            "input_per_million": 2.0,
            "output_per_million": 8.0,
            "cached_input_per_million": 0.5,
        },
        "gpt-4.1-mini": {
            "input_per_million": 0.4,
            "output_per_million": 1.6,
            "cached_input_per_million": 0.1,
        },
        "gpt-4.1-nano": {
            "input_per_million": 0.1,
            "output_per_million": 0.4,
            "cached_input_per_million": 0.025,
        },
        "gpt-4o": {
            "input_per_million": 2.5,
            "output_per_million": 10.0,
            "cached_input_per_million": 1.25,
        },
        "gpt-4o-mini": {
            "input_per_million": 0.15,
            "output_per_million": 0.6,
            "cached_input_per_million": 0.075,
        },
    },
    "anthropic": {
        # Rates below are verbatim from the sha-pinned anthropic_pricing.md snapshot
        # (verified 2026-07-31): Fable/Mythos 5 $10/$50, Opus 5 and 4.5-4.8 $5/$25,
        # Opus 4.1/4 (retired) $15/$75, Sonnet 5 $3/$15 standard, Sonnet 4.x $3/$15,
        # Haiku 4.5 $1/$5.
        #
        # Two encodings that used to live in comments now live in code, because a
        # comment prices nothing:
        # - Sonnet 5's introductory $2/$10 runs through 2026-08-31. The card carries
        #   the ENDURING rate and contracts/rate_schedule.py carries the time-boxed
        #   exception, so the price corrects itself on 2026-09-01 instead of
        #   silently under-billing by a third from that morning on.
        # - cache_write is the card's 5m column where listed. Entries without it are
        #   completed by contracts/cache_write.py at the card's own 1.25x rule — one
        #   definition, asked by BOTH pricing engines. It used to be applied only by
        #   the dashboard, so the settlement engine billed those writes at zero.
        "claude-fable-5": {
            "input_per_million": 10.0,
            "output_per_million": 50.0,
            "cached_input_per_million": 1.0,
            "cache_write_per_million": 12.5,
        },
        "claude-mythos-5": {
            "input_per_million": 10.0,
            "output_per_million": 50.0,
            "cached_input_per_million": 1.0,
            "cache_write_per_million": 12.5,
        },
        "claude-opus-5": {
            "input_per_million": 5.0,
            "output_per_million": 25.0,
            "cached_input_per_million": 0.5,
            "cache_write_per_million": 6.25,
        },
        "claude-opus-4.8": {
            "input_per_million": 5.0,
            "output_per_million": 25.0,
            "cached_input_per_million": 0.5,
            "cache_write_per_million": 6.25,
        },
        "claude-opus-4.7": {
            "input_per_million": 5.0,
            "output_per_million": 25.0,
            "cached_input_per_million": 0.5,
            "cache_write_per_million": 6.25,
        },
        "claude-opus-4.6": {
            "input_per_million": 5.0,
            "output_per_million": 25.0,
            "cached_input_per_million": 0.5,
            "cache_write_per_million": 6.25,
        },
        "claude-opus-4.5": {
            "input_per_million": 5.0,
            "output_per_million": 25.0,
            "cached_input_per_million": 0.5,
            "cache_write_per_million": 6.25,
        },
        "claude-opus-4.1": {
            "input_per_million": 15.0,
            "output_per_million": 75.0,
            "cached_input_per_million": 1.5,
            "cache_write_per_million": 18.75,
        },
        "claude-sonnet-5": {
            # Standard pricing, effective 2026-09-01. The introductory $2/$10 row
            # that applies through 2026-08-31 is a window in contracts/rate_schedule.py
            # and is overlaid at resolution time.
            "input_per_million": 3.0,
            "output_per_million": 15.0,
            "cached_input_per_million": 0.3,
            "cache_write_per_million": 3.75,
        },
        "claude-sonnet-4.6": {
            "input_per_million": 3.0,
            "output_per_million": 15.0,
            "cached_input_per_million": 0.3,
            "cache_write_per_million": 3.75,
        },
        "claude-sonnet-4.5": {
            "input_per_million": 3.0,
            "output_per_million": 15.0,
            "cached_input_per_million": 0.3,
            "cache_write_per_million": 3.75,
        },
        "claude-haiku-4-5": {
            "input_per_million": 1.0,
            "output_per_million": 5.0,
            "cached_input_per_million": 0.1,
        },
        "claude-opus-4": {
            "input_per_million": 15.0,
            "output_per_million": 75.0,
            "cached_input_per_million": 1.5,
        },
        "claude-sonnet-4": {
            "input_per_million": 3.0,
            "output_per_million": 15.0,
            "cached_input_per_million": 0.3,
        },
        "claude-sonnet-3.7": {
            "input_per_million": 3.0,
            "output_per_million": 15.0,
            "cached_input_per_million": 0.3,
        },
        "claude-haiku-3.5": {
            "input_per_million": 0.8,
            "output_per_million": 4.0,
            "cached_input_per_million": 0.08,
        },
        "claude-haiku-3": {
            "input_per_million": 0.25,
            "output_per_million": 1.25,
            "cached_input_per_million": 0.025,
        },
    },
    "deepseek": {
        # Verified 2026-12-11 against https://api-docs.deepseek.com/quick_start/pricing/
        #
        # DeepSeek bills on a DAILY TIME-OF-DAY window, not a dated promotion: peak is
        # 01:00-04:00 and 06:00-10:00 UTC Mon-Fri (excluding Chinese public holidays),
        # and off-peak is HALF the peak rate. contracts/rate_schedule.py can only
        # express date-based windows, so this card stores the PEAK rate.
        #
        # Why peak and not off-peak: the card is a cost record, and an off-peak row
        # would understate every peak-hour call by 2x with nothing in the payload
        # saying so. Storing the ceiling means the recorded cost is never lower than
        # the real bill, and `deepseek_peak_offpeak_window_not_modeled` (see
        # flows/payloads.py) tells the reader the true charge may be up to half this.
        #
        # The previous rows ($0.14/$0.28 and $0.435/$0.87) were BELOW even the
        # off-peak rate and matched no published DeepSeek price.
        "deepseek-flash": {
            "input_per_million": 0.30,
            "output_per_million": 1.20,
            "cached_input_per_million": 0.006,
        },
        # Legacy aliases. The official page states deepseek-v4-flash and
        # deepseek-v4-flash-vision-exp are still accepted, but the models behind them
        # are retired: requests are served by DeepSeek-V4.1-Flash-1017 and billed at
        # the Flash price. They therefore carry the Flash row, not a separate one.
        "deepseek-v4-flash": {
            "input_per_million": 0.30,
            "output_per_million": 1.20,
            "cached_input_per_million": 0.006,
        },
        "deepseek-v4-flash-vision-exp": {
            "input_per_million": 0.30,
            "output_per_million": 1.20,
            "cached_input_per_million": 0.006,
        },
        "deepseek-v4-pro": {
            "input_per_million": 1.32,
            "output_per_million": 3.96,
            "cached_input_per_million": 0.044,
        },
    },
    "kimi": {
        # Kimi (Moonshot) K3 — verified 2026-08-01 against platform.kimi.ai/docs/pricing/chat-k3
        # ("Cache Hit $0.30 / Cache Miss $3.00 / Output $15.00" per 1M tokens; no
        # long-context tiers published).
        "kimi-k3": {
            "input_per_million": 3.0,
            "output_per_million": 15.0,
            "cached_input_per_million": 0.3,
        },
    },
    "grok": {
        "grok-4.7": {
            "input_per_million": 2.0,
            "output_per_million": 6.0,
            "cached_input_per_million": 0.5,
        },
        "grok-4.6": {
            "input_per_million": 2.0,
            "output_per_million": 6.0,
            "cached_input_per_million": 0.5,
        },
        "grok-4.5": {
            "input_per_million": 2.0,
            "output_per_million": 6.0,
            "cached_input_per_million": 0.3,
        },
        "grok-4.3": {
            "input_per_million": 1.25,
            "output_per_million": 2.50,
            "cached_input_per_million": 0.20,
        },
        "grok-build-0.1": {
            "input_per_million": 1.00,
            "output_per_million": 2.00,
            "cached_input_per_million": 0.20,
        },
        "grok-4.20-0309-reasoning": {
            "input_per_million": 1.25,
            "output_per_million": 2.50,
            "cached_input_per_million": 0.20,
        },
        "grok-4.20-0309-non-reasoning": {
            "input_per_million": 1.25,
            "output_per_million": 2.50,
            "cached_input_per_million": 0.20,
        },
        "grok-4.20-multi-agent-0309": {
            "input_per_million": 1.25,
            "output_per_million": 2.50,
            "cached_input_per_million": 0.20,
        },
    },
}

__all__ = [
    "_MILLION",
    "_RATE_CARD_VERSION",
    "_RATE_CARD_ENV_KEY",
    "_DEFAULT_RATE_CARD",
    "ADDITIVE_CACHE_PROVIDERS",
    "TIME_OF_DAY_CEILING_PROVIDERS",
    "TRANSPORT_PROVIDER_LABELS",
]
