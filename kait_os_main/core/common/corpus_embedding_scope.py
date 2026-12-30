"""The corpus scope's switches, resolved against the stored override.

Corpus is the ``process`` axis: one global collection, one global row. Its
process-wide default is ``Config.MEMORY_ENABLED``, which is what every corpus
write path already checked. This module answers the same question those paths
ask, but lets a stored override win.

Why this exists rather than calling ``Config.MEMORY_ENABLED`` directly: the
settings surface has a corpus on/off switch. If the write path keeps reading the
config flag, the switch saves a row and changes nothing — the Owner presses it,
the toggle looks flipped, and embedding keeps running. That is the exact failure
this scope work is meant to remove, so the gate and the gauge must read the same
resolver.

With no stored row, resolution falls back to ``Config.MEMORY_ENABLED`` and the
previous behaviour is reproduced exactly.
"""

from __future__ import annotations

from kait_os_main.core.embedding_direct import scope_settings

#: The corpus scope name, matching ``RagScopeRuntime.scope``.
CORPUS_SCOPE = "corpus"


def _global_default() -> bool:
    """The process-wide default, read late so a config reload is respected."""
    from kait_os_main.core.config import Config

    return bool(Config.MEMORY_ENABLED)


def corpus_embedding_enabled() -> bool:
    """Whether the corpus scope may write vectors right now.

    Synchronous and cache-backed, like the other scope switches: this is called
    on hot paths and must never touch the database.
    """
    return scope_settings.effective_write_enabled(
        scope=CORPUS_SCOPE,
        scope_key=scope_settings.PROCESS_SCOPE_KEY,
        global_default=_global_default(),
    )


def corpus_embedding_search_enabled() -> bool:
    """Whether the corpus scope may be searched right now.

    Kept separate from the write switch on purpose: a scope can stop accepting
    new vectors while its existing ones stay searchable, and collapsing the two
    would make disabling writes silently disable retrieval as well.
    """
    return scope_settings.effective_search_enabled(
        scope=CORPUS_SCOPE,
        scope_key=scope_settings.PROCESS_SCOPE_KEY,
        global_default=_global_default(),
    )


def corpus_write_skip_reason() -> str | None:
    """Why corpus writes are blocked right now, or ``None`` when they are not.

    The distinction matters for diagnosis: a process-wide disable and a
    scope-level disable are different decisions taken at different places, and
    reporting the wrong one sends the reader to the wrong switch. The
    ``MEMORY_ENABLED=false`` wording is preserved for the case it actually
    describes, so existing callers and logs stay truthful.
    """
    if corpus_embedding_enabled():
        return None
    if not _global_default():
        return "MEMORY_ENABLED=false"
    return "corpus scope write disabled"


async def refresh_corpus_switches() -> None:
    """Reload the scope cache so a long-lived process sees a recent change.

    Needed by the background worker: it runs in its own process, so the backend's
    startup warm-up never reaches it, and the cache drops an entry after the TTL
    rather than refreshing it. Without this the worker would honour a stored
    override for at most one TTL and then quietly revert to the process default,
    which is worse than not honouring it at all.

    A failure is swallowed by ``refresh_from_db``: the gate then falls back to the
    process default, which is the pre-existing behaviour.
    """
    await scope_settings.refresh_from_db()


async def ensure_corpus_switches_fresh() -> None:
    """Refresh only when the cache is actually stale.

    The staleness test is an in-memory comparison, so calling this per job costs
    nothing in the common case and one query per TTL otherwise. Refreshing
    unconditionally would put a database round-trip on every queued job.
    """
    if scope_settings.is_stale():
        await scope_settings.refresh_from_db()


__all__ = [
    "CORPUS_SCOPE",
    "corpus_embedding_enabled",
    "corpus_embedding_search_enabled",
    "corpus_write_skip_reason",
    "ensure_corpus_switches_fresh",
    "refresh_corpus_switches",
]
