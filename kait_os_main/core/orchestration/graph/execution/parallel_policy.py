"""Canonical runtime policy for graph parallel execution.

This module is the single owner of supported aggregation modes and of the
runtime options that must survive the edge -> executor boundary.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable


class ParallelAggregationMode(str, Enum):
    """Parallel result-selection modes supported by the runtime."""

    WAIT_ALL = "wait_all"
    FIRST_COMPLETED = "first_completed"
    RACE = "race"
    MERGE = "merge"


SUPPORTED_PARALLEL_MODES = tuple(mode.value for mode in ParallelAggregationMode)
UNSUPPORTED_PARALLEL_MODES = frozenset({"majority", "custom"})


@dataclass(frozen=True, slots=True)
class ParallelExecutionPolicy:
    """Validated execution policy shared by top-level and nested parallelism.

    ``first_completed`` and ``race`` intentionally use the same first-terminal
    primitive. Both select one terminal branch, cancel unfinished siblings, and
    drain every task. They remain separate public names for graph readability.

    ``merge`` uses wait-all scheduling; the existing graph merge path performs
    the result aggregation after all branches become terminal.
    """

    mode: ParallelAggregationMode = ParallelAggregationMode.WAIT_ALL
    timeout_seconds: float | None = None
    continue_on_error: bool = True
    max_concurrent: int | None = None

    @property
    def select_first_terminal(self) -> bool:
        return self.mode in {
            ParallelAggregationMode.FIRST_COMPLETED,
            ParallelAggregationMode.RACE,
        }

    @classmethod
    def from_edges(cls, edges: Iterable[Any] | None) -> "ParallelExecutionPolicy":
        normalized = [cls.from_edge(edge) for edge in (edges or [])]
        if not normalized:
            return cls()

        first = normalized[0]
        for candidate in normalized[1:]:
            if candidate != first:
                raise ValueError(
                    "Parallel edges selected from the same source must use identical "
                    "aggregation_mode, timeout, continue_on_error, and max_concurrent settings"
                )
        return first

    @classmethod
    def from_edge(cls, edge: Any) -> "ParallelExecutionPolicy":
        mode = cls._read_compatible_setting(
            edge,
            setting_name="aggregation_mode",
            aliases=("aggregation_mode",),
            default="wait_all",
        )
        timeout = cls._read_compatible_setting(
            edge,
            setting_name="timeout_seconds",
            aliases=("timeout_seconds", "timeout"),
            default=None,
        )
        continue_on_error = cls._read_compatible_setting(
            edge,
            setting_name="continue_on_error",
            aliases=("continue_on_error",),
            default=True,
        )
        max_concurrent = cls._read_compatible_setting(
            edge,
            setting_name="max_concurrent",
            aliases=("max_concurrent",),
            default=None,
        )
        return cls.build(
            mode=mode,
            timeout_seconds=timeout,
            continue_on_error=continue_on_error,
            max_concurrent=max_concurrent,
        )

    @classmethod
    def resolve_merge_node(cls, edge: Any) -> Any:
        """Resolve canonical/legacy merge-node fields without silent conflicts."""
        return cls._read_compatible_setting(
            edge,
            setting_name="merge_node_id",
            aliases=("merge_node_id", "merge_node", "merge_target"),
            default=None,
        )

    @classmethod
    def build(
        cls,
        *,
        mode: Any = "wait_all",
        timeout_seconds: Any = None,
        continue_on_error: Any = True,
        max_concurrent: Any = None,
    ) -> "ParallelExecutionPolicy":
        if mode is None:
            raise ValueError("Parallel aggregation_mode must be a non-empty string")
        raw_mode = getattr(mode, "value", mode)
        if not isinstance(raw_mode, str) or not raw_mode.strip():
            raise ValueError("Parallel aggregation_mode must be a non-empty string")
        normalized_mode = raw_mode.strip().lower()
        if normalized_mode in UNSUPPORTED_PARALLEL_MODES:
            raise ValueError(
                f"Parallel aggregation_mode '{normalized_mode}' is not supported by the runtime; "
                "migrate the graph to wait_all, merge, first_completed, or race"
            )
        try:
            aggregation_mode = ParallelAggregationMode(normalized_mode)
        except ValueError as exc:
            supported = ", ".join(SUPPORTED_PARALLEL_MODES)
            raise ValueError(
                f"Unknown parallel aggregation_mode '{normalized_mode}'; supported modes: {supported}"
            ) from exc

        normalized_timeout: float | None = None
        if timeout_seconds is not None:
            if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
                raise ValueError("Parallel timeout must be a positive number")
            normalized_timeout = float(timeout_seconds)
            if normalized_timeout <= 0:
                raise ValueError("Parallel timeout must be greater than zero")

        if not isinstance(continue_on_error, bool):
            raise ValueError("Parallel continue_on_error must be a boolean")

        normalized_max: int | None = None
        if max_concurrent is not None:
            if isinstance(max_concurrent, bool) or not isinstance(max_concurrent, int):
                raise ValueError("Parallel max_concurrent must be a positive integer")
            if max_concurrent <= 0:
                raise ValueError("Parallel max_concurrent must be greater than zero")
            normalized_max = max_concurrent

        return cls(
            mode=aggregation_mode,
            timeout_seconds=normalized_timeout,
            continue_on_error=continue_on_error,
            max_concurrent=normalized_max,
        )

    @classmethod
    def _read_compatible_setting(
        cls,
        edge: Any,
        *,
        setting_name: str,
        aliases: tuple[str, ...],
        default: Any,
    ) -> Any:
        values: list[tuple[str, Any]] = []
        if isinstance(edge, dict):
            data = edge.get("data")
            if not isinstance(data, dict):
                data = {}
            required_settings = {"aggregation_mode", "continue_on_error"}
            for alias in aliases:
                if alias in edge and (edge[alias] is not None or setting_name in required_settings):
                    values.append((f"edge.{alias}", edge[alias]))
                if alias in data and (data[alias] is not None or setting_name in required_settings):
                    values.append((f"edge.data.{alias}", data[alias]))
        else:
            data = getattr(edge, "data", None)
            if not isinstance(data, dict):
                data = {}
            missing = object()
            required_settings = {"aggregation_mode", "continue_on_error"}
            for alias in aliases:
                value = getattr(edge, alias, missing)
                if value is not missing and (value is not None or setting_name in required_settings):
                    values.append((f"edge.{alias}", value))
                if alias in data and (data[alias] is not None or setting_name in required_settings):
                    values.append((f"edge.data.{alias}", data[alias]))

        if not values:
            return default

        first_source, first_value = values[0]
        conflicts = [
            (source, value)
            for source, value in values[1:]
            if not cls._settings_match(setting_name, first_value, value)
        ]
        if conflicts:
            rendered = ", ".join(
                f"{source}={value!r}" for source, value in [(first_source, first_value), *conflicts]
            )
            raise ValueError(
                f"Conflicting parallel {setting_name} values across canonical/legacy fields: {rendered}"
            )
        return first_value

    @staticmethod
    def _settings_match(setting_name: str, left: Any, right: Any) -> bool:
        if setting_name == "aggregation_mode":
            return str(getattr(left, "value", left)).strip().lower() == str(
                getattr(right, "value", right)
            ).strip().lower()
        if setting_name == "timeout_seconds":
            if isinstance(left, bool) or isinstance(right, bool):
                return type(left) is type(right) and left == right
            if isinstance(left, (int, float)) and isinstance(right, (int, float)):
                return float(left) == float(right)
        return type(left) is type(right) and left == right
