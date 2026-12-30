from __future__ import annotations


def build_dedup_thinking_event(
    snippet: str | None,
    emitted: set[str],
    *,
    event_type: str = "thinking",
) -> dict[str, str] | None:
    """Build a thinking event without dropping repeated reasoning phases.

    The historical helper name is kept for provider API compatibility, but
    thinking is now an append-only trace lane.  Repeated snippets may be
    distinct sequential phases, so this function only filters empty payloads.
    """
    if not snippet:
        return None

    normalized = snippet.strip()
    if not normalized:
        return None

    emitted.add(normalized)
    return {"type": event_type, "content": snippet}
