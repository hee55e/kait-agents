"""Steering intent vocabulary — single owner for provider-native steering routing keys.

Step 1 of the provider-native steering design: **record only, no routing.** Nothing
branches on these values yet. The recorder exists so that step 3 (routing between
provider-native steer and cancel) can be grounded in the real distribution of owner
steering input instead of a guess.

Why absence is recorded rather than defaulted: the measurement this step exists to
produce is "do producers actually send intent, and what do they send". Silently
writing a default into every input injection would destroy that signal and would
also make a skill or worker injection look like an owner steering decision.

Design reference: ``KAIT DOCS/0. 아키텍처/Provider_Native_Steering_보조경로_설계.md``
Wire evidence: ``.kait-runtime/probes/steer_interrupt_probe.py`` (P4 — steer does
not preempt a running response, so immediate redirection stays on the cancel path).
"""

from __future__ import annotations

from typing import Final

#: Metadata key carried on pending input and on the durable ``input_injection`` fact.
STEER_INTENT_FIELD: Final[str] = "steer_intent"

#: Information added while the current direction stays valid. Non-destructive:
#: the running response finishes and the follow-up is appended. This is the
#: intended default for owner steering because the current pain is output loss.
STEER_INTENT_ADDITIVE: Final[str] = "additive"

#: The owner wants a different direction. Requires the cancel path, because a
#: steer is additive on this backend and cannot preempt (P4).
STEER_INTENT_REDIRECT: Final[str] = "redirect"

#: The owner wants generation to stop. Requires the cancel path.
STEER_INTENT_STOP: Final[str] = "stop"

STEER_INTENTS: Final[frozenset[str]] = frozenset(
    {
        STEER_INTENT_ADDITIVE,
        STEER_INTENT_REDIRECT,
        STEER_INTENT_STOP,
    }
)

#: Value step 3 will apply when intent is absent. Not written by step 1.
DEFAULT_STEER_INTENT: Final[str] = STEER_INTENT_ADDITIVE


def normalize_steer_intent(value: object) -> str | None:
    """Return a canonical intent, or ``None`` when nothing usable was supplied.

    ``None`` covers both absence and an unrecognized value on purpose: neither may
    become a routing decision later. Callers that need to distinguish the two must
    inspect the raw value themselves (the recorder logs it) rather than inferring
    from this return.
    """
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if not normalized:
        return None
    return normalized if normalized in STEER_INTENTS else None


__all__ = [
    "DEFAULT_STEER_INTENT",
    "STEER_INTENTS",
    "STEER_INTENT_ADDITIVE",
    "STEER_INTENT_FIELD",
    "STEER_INTENT_REDIRECT",
    "STEER_INTENT_STOP",
    "normalize_steer_intent",
]
