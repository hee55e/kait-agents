"""Type contracts, priority, and compatibility rules for EdgeManager."""

from __future__ import annotations

from enum import IntEnum
from typing import Any, NotRequired

from typing_extensions import TypedDict

from kait_os_main.core.common.enums import EdgeType
from kait_os_main.core.config import Config


class StandardEdgeDict(TypedDict, total=False):
    """Standardized edge shape used inside EdgeManager."""

    id: str
    source: str
    target: str | None
    type: str
    data: dict[str, Any]
    _deprecated: NotRequired[bool]


class EdgeInfoDict(TypedDict):
    """Edge information for debugging/visualization."""

    type: str | None
    priority: int
    target: str | None
    metadata: dict[str, Any]


class NodeEdgeInfoDict(TypedDict):
    """Response contract from get_edge_info()."""

    node_id: str
    edge_count: int
    edges: list[EdgeInfoDict]


class EdgePriority(IntEnum):
    """Edge evaluation priority (lower is evaluated first)."""

    ERROR = Config.EDGE_PRIORITY_ERROR
    INTERRUPT = Config.EDGE_PRIORITY_INTERRUPT
    CYCLIC = Config.EDGE_PRIORITY_CYCLIC
    CONDITIONAL = Config.EDGE_PRIORITY_CONDITIONAL
    ROUTING = Config.EDGE_PRIORITY_ROUTING
    SELECTIVE = Config.EDGE_PRIORITY_SELECTIVE
    PARALLEL = Config.EDGE_PRIORITY_PARALLEL
    LINEAR = Config.EDGE_PRIORITY_LINEAR


class EdgeCompatibility:
    """Compatibility constraints between edge types."""

    @classmethod
    def _parse_pairs(cls, config_str: str) -> set[tuple[str, str]]:
        pairs: set[tuple[str, str]] = set()
        if not config_str:
            return pairs

        for pair in config_str.split(","):
            if ":" not in pair:
                continue
            parts = pair.strip().split(":")
            if len(parts) != 2:
                continue
            pairs.add((parts[0].strip(), parts[1].strip()))
        return pairs

    @classmethod
    def _parse_list(cls, config_str: str) -> set[str]:
        return {item.strip() for item in config_str.split(",") if item.strip()}

    EXCLUSIVE_PAIRS: set[tuple[str, str]] = _parse_pairs.__func__(None, Config.EDGE_EXCLUSIVE_PAIRS)
    COMPLEMENTARY: set[tuple[str, str]] = _parse_pairs.__func__(None, Config.EDGE_COMPLEMENTARY_PAIRS)
    EXCLUSIVE_EXECUTION: set[str] = _parse_list.__func__(None, Config.EDGE_EXCLUSIVE_EXECUTION)

    @classmethod
    def are_compatible(cls, type1: str, type2: str) -> bool:
        if (type1, type2) in cls.EXCLUSIVE_PAIRS or (type2, type1) in cls.EXCLUSIVE_PAIRS:
            return False
        if type1 in cls.EXCLUSIVE_EXECUTION or type2 in cls.EXCLUSIVE_EXECUTION:
            return False

        if ("*", type1) in cls.COMPLEMENTARY or (type1, "*") in cls.COMPLEMENTARY:
            return True
        if ("*", type2) in cls.COMPLEMENTARY or (type2, "*") in cls.COMPLEMENTARY:
            return True

        if (type1, type2) in cls.COMPLEMENTARY or (type2, type1) in cls.COMPLEMENTARY:
            return True
        return True


def build_priority_map() -> dict[str, int]:
    """Build edge type -> priority map once at manager init."""

    return {
        EdgeType.ERROR.value: int(EdgePriority.ERROR),
        EdgeType.INTERRUPT.value: int(EdgePriority.INTERRUPT),
        EdgeType.CYCLIC.value: int(EdgePriority.CYCLIC),
        EdgeType.CONDITIONAL.value: int(EdgePriority.CONDITIONAL),
        EdgeType.ROUTING.value: int(EdgePriority.ROUTING),
        EdgeType.SELECTIVE.value: int(EdgePriority.SELECTIVE),
        EdgeType.PARALLEL.value: int(EdgePriority.PARALLEL),
        EdgeType.LINEAR.value: int(EdgePriority.LINEAR),
        EdgeType.AWAIT.value: int(EdgePriority.LINEAR) - 1,
    }


__all__ = [
    "StandardEdgeDict",
    "EdgeInfoDict",
    "NodeEdgeInfoDict",
    "EdgePriority",
    "EdgeCompatibility",
    "build_priority_map",
]
