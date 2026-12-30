"""Budget trimming parts."""

from .fold_state import ReceiptFoldEntry, ReceiptFoldState
from .ontology_slots import (
    EmbeddingRelevanceProvider,
    LLMCriticalityProvider,
    OntologyScoringEngine,
    TrimCandidate,
    TrimOntologySlotRegistry,
    TrimScoringContext,
    resolve_ontology_slot_flags,
)
from .segment_trimmer import SegmentPriorityTrimmer, SegmentTrimResult, TrimCoreInvariants
from .strategy_config import resolve_history_trim_strategies
from .turn_block_trimmer import TurnBlockHistoryTrimmer, TurnBlockTrimResult

__all__ = [
    "ReceiptFoldEntry",
    "ReceiptFoldState",
    "EmbeddingRelevanceProvider",
    "LLMCriticalityProvider",
    "OntologyScoringEngine",
    "SegmentPriorityTrimmer",
    "SegmentTrimResult",
    "TrimCandidate",
    "TrimCoreInvariants",
    "TrimOntologySlotRegistry",
    "TrimScoringContext",
    "TurnBlockHistoryTrimmer",
    "TurnBlockTrimResult",
    "resolve_history_trim_strategies",
    "resolve_ontology_slot_flags",
]
