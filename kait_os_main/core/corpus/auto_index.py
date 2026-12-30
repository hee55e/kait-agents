"""Corpus auto-index policy — one owner for the processor-level switch.

The switch answers exactly one question: may the memory worker index this
processor's corpus nodes without a human pressing Reindex?

Node-level ``embed_enabled`` still applies on top, so a processor-wide switch
never overrides an explicit per-node opt-out. The switch is deliberately stored
in ``processor.config`` next to the other corpus surfaces so the Corpus viewport
Settings tab owns it, not the embedding provider.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

AUTO_INDEX_CONFIG_KEY = "corpus_indexing"
AUTO_INDEX_FIELD = "auto_index"

# Default on: the sweep is gated by MEMORY_ENABLED, provider readiness and the
# node-level embed_enabled flag, and it only ever enqueues deferred jobs.
DEFAULT_AUTO_INDEX = True

SOURCE_PROCESSOR_CONFIG = "processor_config"
SOURCE_DEFAULT = "default"


@dataclass(frozen=True, slots=True)
class CorpusAutoIndexSetting:
    enabled: bool
    source: str


def _coerce_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return bool(value)
    token = str(value or "").strip().lower()
    if token in {"true", "1", "yes", "on"}:
        return True
    if token in {"false", "0", "no", "off"}:
        return False
    return None


def resolve_corpus_auto_index(processor_config: Any) -> CorpusAutoIndexSetting:
    """Resolve the effective switch without inventing an explicit setting."""
    if not isinstance(processor_config, dict):
        return CorpusAutoIndexSetting(DEFAULT_AUTO_INDEX, SOURCE_DEFAULT)
    subtree = processor_config.get(AUTO_INDEX_CONFIG_KEY)
    if not isinstance(subtree, dict) or AUTO_INDEX_FIELD not in subtree:
        return CorpusAutoIndexSetting(DEFAULT_AUTO_INDEX, SOURCE_DEFAULT)
    coerced = _coerce_bool(subtree.get(AUTO_INDEX_FIELD))
    if coerced is None:
        return CorpusAutoIndexSetting(DEFAULT_AUTO_INDEX, SOURCE_DEFAULT)
    return CorpusAutoIndexSetting(coerced, SOURCE_PROCESSOR_CONFIG)


def with_corpus_auto_index(processor_config: Any, enabled: bool) -> dict[str, Any]:
    """Return a new config dict carrying an explicit switch; never mutates input."""
    base = dict(processor_config) if isinstance(processor_config, dict) else {}
    subtree = base.get(AUTO_INDEX_CONFIG_KEY)
    next_subtree = dict(subtree) if isinstance(subtree, dict) else {}
    next_subtree[AUTO_INDEX_FIELD] = bool(enabled)
    base[AUTO_INDEX_CONFIG_KEY] = next_subtree
    return base
