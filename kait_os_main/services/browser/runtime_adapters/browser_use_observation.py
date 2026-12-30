from __future__ import annotations

"""Per-target ownership of Browser-Use console/network observations.

One observation belongs to a browser tab, not to a CDP session id: Browser-Use
hands out a different pooled session for the same tab after a reload or a focus
switch, and the instance that is already holding the rows the AI is paging
through must survive that. Restart only when the pinned session really went
away, and always say why, because an observation that silently starts over
looks exactly like a page that produced no console or network activity.
"""

import logging
from collections import OrderedDict
from collections.abc import Callable

from kait_os_main.contracts.browser import BrowserRuntimeMode
from kait_os_main.services.browser.runtime_adapters.browser_use_features import BrowserUseFeatures

logger = logging.getLogger(__name__)

# One live CDP observation per tab; the ceiling bounds Chrome-side buffers.
OBSERVATION_CACHE_LIMIT = 32
# Remember why a tab's observation went away long enough to tell the next caller.
RESTART_NOTE_LIMIT = 64
_CACHE_ATTRIBUTE = "_browser_automation_features"
_NOTE_ATTRIBUTE = "_browser_automation_feature_restarts"


class ObservationRestart:
    """Why this tab's console/network observation had to start over."""

    __slots__ = ("reason", "previous_observation_id")

    def __init__(self, *, reason: str, previous_observation_id: str | None) -> None:
        self.reason = reason
        self.previous_observation_id = previous_observation_id

    def to_payload(self) -> dict[str, object]:
        return {
            "observation_restarted": {
                "reason": self.reason,
                "previous_observation_id": self.previous_observation_id,
                # Emulation overrides live on the CDP session, so they are gone too.
                "emulation_reset": True,
            }
        }


def observation_cache(session: object) -> OrderedDict[str, BrowserUseFeatures]:
    """The session's target-keyed observation cache, in least-recently-used order."""
    cache = getattr(session, _CACHE_ATTRIBUTE, None)
    if not isinstance(cache, OrderedDict):
        cache = OrderedDict(cache) if isinstance(cache, dict) else OrderedDict()
        setattr(session, _CACHE_ATTRIBUTE, cache)
    return cache


def _restart_notes(session: object) -> OrderedDict[str, ObservationRestart]:
    notes = getattr(session, _NOTE_ATTRIBUTE, None)
    if not isinstance(notes, OrderedDict):
        notes = OrderedDict()
        setattr(session, _NOTE_ATTRIBUTE, notes)
    return notes


def record_restart(session: object, target_id: str, restart: ObservationRestart) -> None:
    notes = _restart_notes(session)
    notes.pop(target_id, None)
    notes[target_id] = restart
    while len(notes) > RESTART_NOTE_LIMIT:
        notes.popitem(last=False)


def take_restart(session: object, target_id: str) -> ObservationRestart | None:
    """Pop the pending restart note for this tab; each note is reported once."""
    return _restart_notes(session).pop(target_id, None)


def pooled_target_lookup(browser_session: object) -> Callable[[str], str | None] | None:
    """Browser-Use's own session -> target map, or None when it is not exposed."""
    manager = getattr(browser_session, "session_manager", None)
    lookup = getattr(manager, "get_target_for_session", None)
    return lookup if callable(lookup) else None


def automatic_observation_enabled(session: object) -> bool:
    """Only KAIT's own disposable browser observes every action automatically.

    Owner decision D2: EPHEMERAL isolated runtimes only. A managed profile, an
    attached cdp_url and the owner's own Chrome stay opt-in, because there the
    rows would also cover browsing the owner did by hand. A session that records
    a HAR shares the Network buffer with that recording, so leave it alone.
    """
    resolve_mode = getattr(session, "resolved_runtime_mode", None)
    if not callable(resolve_mode):
        return False
    try:
        if resolve_mode() is not BrowserRuntimeMode.EPHEMERAL:
            return False
    except Exception:
        logger.debug("Automatic observation policy could not resolve the runtime mode", exc_info=True)
        return False
    resolve_recording = getattr(session, "_resolved_recording_config", None)
    recording = resolve_recording() if callable(resolve_recording) else {}
    return not (isinstance(recording, dict) and recording.get("har_path"))


def _evict_for_room(
    cache: OrderedDict[str, BrowserUseFeatures],
    session: object,
    *,
    dead_reason: Callable[[BrowserUseFeatures], str | None],
) -> None:
    """Free a slot: already-dead observations first, then the least recently used."""
    while len(cache) >= OBSERVATION_CACHE_LIMIT:
        victim_id = next((key for key, feature in cache.items() if dead_reason(feature) is not None), None)
        reason = "evicted_dead"
        if victim_id is None:
            victim_id = next(iter(cache))
            reason = "evicted_capacity"
        victim = cache.pop(victim_id)
        record_restart(session, victim_id, ObservationRestart(reason=reason, previous_observation_id=victim.observation_id))
        victim.dispose(reason)


def resolve_observation(
    *,
    session: object,
    browser_session: object,
    target_id: str,
    cdp_client: object,
    build: Callable[[], BrowserUseFeatures],
    consume_restart: bool = True,
) -> tuple[BrowserUseFeatures, ObservationRestart | None]:
    """The live observation for this tab, plus the restart the caller must report.

    consume_restart=False leaves the note for the next answer the AI actually
    reads, so an automatic start never swallows the reason rows went missing.
    """
    cache = observation_cache(session)
    lookup = pooled_target_lookup(browser_session)

    def dead_reason(feature: BrowserUseFeatures) -> str | None:
        return feature.liveness_failure(cdp_client=cdp_client, pooled_target_for=lookup)

    restart = take_restart(session, target_id) if consume_restart else None
    features = cache.get(target_id)
    if features is not None:
        failure = dead_reason(features)
        if failure is not None:
            cache.pop(target_id, None)
            features.dispose(failure)
            replacement = ObservationRestart(reason=failure, previous_observation_id=features.observation_id)
            if consume_restart:
                restart = replacement
            else:
                record_restart(session, target_id, replacement)
            features = None
    if features is None:
        _evict_for_room(cache, session, dead_reason=dead_reason)
        features = build()
    cache[target_id] = features
    cache.move_to_end(target_id)
    return features, restart


__all__ = [
    "OBSERVATION_CACHE_LIMIT",
    "RESTART_NOTE_LIMIT",
    "ObservationRestart",
    "automatic_observation_enabled",
    "observation_cache",
    "pooled_target_lookup",
    "record_restart",
    "resolve_observation",
    "take_restart",
]
