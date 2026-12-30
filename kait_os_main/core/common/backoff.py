"""Pure exponential-backoff delay math (stateless, policy-free).

SSOT for the exp-backoff-with-jitter delay CALCULATION that was previously
copy-varied across LLM provider retry loops, embedding retry, and graph
recovery / cyclic strategies. This module owns ONLY the arithmetic.

It is deliberately NOT a retry owner: retry POLICY — which errors are
retryable, how many attempts are allowed, and the "retry cliff"
(before/after visible payload) — stays with each layer's existing owner per
``Transport_Reliability_SSOT.md`` (Layer 1 ``LLMRetryService`` /
``RuntimeTransitionReason`` for model-call retries, Layer 5 providers for
provider-internal transport retries, Layer 2 for durability). Callers keep
their own loop, error classification, and attempt budget; they delegate here
only for the delay number.

The exponent is intentionally NOT floored: callers control the exponent (some
pass ``attempt``, some ``attempt - 1``, some ``iteration - 1``) so that each
migrated site reproduces its prior value exactly, including fractional delays
from a negative exponent.
"""

from __future__ import annotations

import random as _random
from collections.abc import Callable


def compute_backoff_delay(
    attempt: int,
    *,
    base_delay: float = 1.0,
    factor: float = 2.0,
    max_delay: float | None = None,
    jitter: float = 0.0,
    jitter_mode: str = "symmetric",
    floor: float = 0.0,
    retry_after: float | None = None,
    rng: Callable[[], float] | None = None,
) -> float:
    """Return an exponential-backoff delay in seconds.

    delay = base_delay * factor**attempt, optionally capped at ``max_delay``,
    optionally jittered, optionally floored.

    Args:
        attempt: exponent applied to ``factor`` (caller-controlled; not floored).
        base_delay: initial coefficient.
        factor: exponential base.
        max_delay: hard cap applied BEFORE jitter (``None`` = uncapped).
        jitter: jitter fraction of the (capped) delay. ``0.0`` disables jitter.
        jitter_mode: ``"symmetric"`` => delay ± jitter*delay (uniform);
            ``"upper"`` => delay + [0, jitter*delay).
        floor: minimum returned delay applied AFTER jitter. ``0.0`` disables.
        retry_after: server-supplied hint; when > 0 it short-circuits and is
            returned verbatim (exponential/jitter/floor are skipped).
        rng: 0..1 random source (injectable for tests). Defaults to
            ``random.random``.

    Returns:
        Delay in seconds (float).
    """
    if retry_after is not None:
        try:
            resolved_retry_after = float(retry_after)
        except (TypeError, ValueError):
            resolved_retry_after = 0.0
        if resolved_retry_after > 0:
            return resolved_retry_after

    rand = rng or _random.random
    delay = float(base_delay) * (float(factor) ** attempt)

    if max_delay is not None:
        delay = min(delay, float(max_delay))

    if jitter:
        if jitter_mode == "upper":
            delay += delay * jitter * rand()
        else:
            delay += delay * jitter * (2.0 * rand() - 1.0)

    if floor:
        delay = max(float(floor), delay)

    return float(delay)


__all__ = ["compute_backoff_delay"]
