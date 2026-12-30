"""``browser_probe``: watch a browser page the park is waiting on.

Why this source exists
----------------------
The live 2FA wake is an in-process poll: ``tools/handlers/browser/login_input.py``
observes the page for 600s at 2s intervals from an ``asyncio`` task. It dies with
the process, so a restart loses the observation entirely and the successor never
hears that the gate ended. ``ParkWatcher`` is the durable observer, but it only
knew how to fetch a URL, so a browser-shaped condition was unrepresentable and
nothing could carry that observation across a restart. This source is that
observation.

Reachability -- read this before wiring it
------------------------------------------
Registering a source does not make it usable. A watch is only admitted through a
park kind, and this source needs the browser identity from that wait's
``subject``. Neither registered kind can supply it today:

* ``browser_auth`` carries the full browser identity, but it has no production
  producer. Every ``BrowserAuthWait`` construction site rebuilds one from the
  journal, so no new ``browser_auth`` park is ever admitted.
* ``owner_input`` is the kind the ``park`` tool actually admits, and its subject
  is only ``{condition_kind, condition_digest, deadline_seconds}``.

So this source is registered and unreachable.
``tests/test_park_watch_source_reachability_contract.py`` pins that state rather
than letting the registry look wired. Making it reachable is a deliberate change
with two halves: a kind must put the browser identity in its ``subject``, and the
``park`` manifest must then expose ``browser_probe`` as a condition kind -- an AI
that cannot see a condition kind cannot use it.

What it may honestly report
---------------------------
The underlying probe reads a page and returns a *situation*, not a proof of
identity. ``login_form`` means "a password field is visible"; ``changed`` means
"the origin moved", which the probe's own comment calls "a reason to resume
observation, not proof of identity". So this source never reports
``verified_success`` and never claims a sign-in worked.

What it does report is that **the gate observation is over** -- the page left the
2FA screen, or the challenge expired, or the site rejected it. Each of those
wakes the successor, whose job is to decide; the identity assertion stays with
``browser_auth_verifier``, which is the only producer allowed to make it. That
split is the whole point: the watcher is a server-side observer with no
authority to certify a login, so it must not blur the two.

Authority
---------
The park itself is the standing: the spine admitted the wait, named the exact
browser identity in ``subject``, and listed ``park_watcher`` among the allowed
producers. This source therefore does not re-check Owner intent -- it cannot, and
pretending to would mean inventing an epoch it does not have. It reports
``not met`` when the capability or the target is gone, so a lost browser looks
like an observation that never happened rather than a condition that was met.

Target
------
``{"origin": "https://site.example"}``. The origin is known when the card is
offered, so it belongs in the watch rather than being recovered later; the
browser identity comes from the wait's ``subject``. Keeping the two apart means a
restored watch is readable from its own payload.
"""
from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlsplit

from kait_os_main.core.execution.park_wait import (
    ParkObservation,
    ParkVerificationRequired,
    ParkWatchContext,
    ParkWatchSpec,
    register_watch_source,
)

BROWSER_PROBE_WATCH_KIND = "browser_probe"

_TARGET_KEYS = frozenset({"origin"})

# Verdicts the shared probe can return, and what each one means for the wait.
#
# ``pending`` is the only "keep waiting" answer: the page is still loading, or the
# 2FA gate is still on screen. Everything else means the gate observation has
# ended, and the successor -- not this source -- decides what that outcome was.
#
# ``cancelled`` and ``target_lost`` are deliberately *not* here. They mean the
# observation could not be made at all (authority gone, tab closed), which is not
# evidence that the condition was met. Reporting them as met would wake a park on
# the strength of a page nobody read.
_TERMINAL_VERDICTS = frozenset({"login_form", "changed", "expired", "rejected"})
_WAITING_VERDICTS = frozenset({"pending"})


def _validate_origin(origin: object) -> str:
    """An exact first-party HTTPS origin, with nothing after it.

    A path, query, fragment or userinfo would make the comparison ambiguous, and
    the probe compares against ``location.origin`` exactly, so anything else
    could never match and the watch would poll until the challenge expired.
    """
    if not isinstance(origin, str) or not origin:
        raise ParkVerificationRequired("browser probe origin must be a string")
    parsed = urlsplit(origin)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ParkVerificationRequired("browser probe origin must be an https origin")
    return origin


class BrowserProbeWatchSource:
    """Asks the browser capability what the watched page currently shows."""

    kind = BROWSER_PROBE_WATCH_KIND

    def normalize_target(self, target: Mapping) -> dict[str, str]:
        if not isinstance(target, Mapping):
            raise ParkVerificationRequired("browser probe target must be a mapping")
        unknown = set(target) - _TARGET_KEYS
        if unknown:
            raise ParkVerificationRequired("browser probe target has unknown keys")
        return {"origin": _validate_origin(target.get("origin"))}

    async def observe(self, spec: ParkWatchSpec, context: ParkWatchContext) -> ParkObservation:
        observe_login = context.observe_login
        if observe_login is None:
            # This process cannot read a browser. Saying so is the only honest
            # answer; "not met" would look like a gate that simply had not moved.
            return ParkObservation(False, "capability_missing:observe_login")
        if not context.subject:
            # Without the browser identity there is nothing to look at, and
            # guessing a tab would observe somebody else's page.
            return ParkObservation(False, "subject_missing")
        origin = str(spec.target.get("origin"))
        verdict = await observe_login(context.subject, origin)
        return self._interpret(verdict)

    @staticmethod
    def _interpret(verdict: object) -> ParkObservation:
        """Translate one probe verdict into an observation.

        An unrecognised verdict is treated as "not met" rather than met: a probe
        that grew a new answer must not silently start waking parks.
        """
        if not isinstance(verdict, str) or not verdict:
            return ParkObservation(False, "probe_unavailable")
        if verdict in _TERMINAL_VERDICTS:
            return ParkObservation(True, f"gate_ended:{verdict}")
        if verdict in _WAITING_VERDICTS:
            return ParkObservation(False, f"gate_present:{verdict}")
        return ParkObservation(False, f"probe_unobserved:{verdict}")


BROWSER_PROBE_WATCH_SOURCE = register_watch_source(BrowserProbeWatchSource())
