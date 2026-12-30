# 파일명: core/orchestration/graph/edges/factory.py
"""
EdgeFactory - Edge 생성 팩토리 (DSL 준비 완료)

표준 edge 구조를 직접 처리하며, EdgeFieldSpec에서 필드 별칭과
기본값을 읽어 사용합니다. 이로써 암묵적 로직이 명시적 스펙으로 분리되어
DSL 컴파일러가 동일한 스펙을 사용할 수 있습니다.

DSL Readiness:
- 필드 별칭: field_spec.py의 EdgeFieldSpec에서 관리
- 기본값: field_spec.py의 FieldDef.default에서 관리
- 검증: field_spec.py의 validate_edge_data() 사용
- EdgeType Enum: core.common.enums에서 가져옴 (매직 스트링 제거)
"""

import logging
from typing import Any, TypeAlias

from kait_os_main.core.common.enums import EdgeType

from .base import EdgeBase
from .field_spec import resolve_field, validate_edge_data
from .registry import EdgeRegistry
from .target_resolution import (
    resolve_condition_collection,
    resolve_condition_target,
    resolve_field_presence,
    resolve_manifest_target,
    resolve_parallel_merge_target,
    resolve_parallel_targets,
    resolve_target_collection,
    resolve_target_selector,
)

logger = logging.getLogger(__name__)
EdgePayload: TypeAlias = dict[str, Any]


def _lower_node_selector(
    value: Any,
    *,
    field_name: str,
    required: bool = False,
    allow_next: bool = False,
) -> str | None:
    """Lower a serialized node selector to the runtime string node ID."""
    if value is None:
        if required:
            raise ValueError(f"{field_name} requires a node selector")
        return None

    return resolve_target_selector(
        value,
        source=field_name,
        required=required,
        allow_next=allow_next,
    )


def _lower_condition_selectors(
    conditions: Any,
    *,
    fallback_target: str | None = None,
    field_name: str,
    allow_single_mapping: bool = False,
) -> list[dict[str, Any]]:
    """Copy condition declarations and lower embedded selectors without omission."""
    validated_conditions = resolve_condition_collection(
        conditions,
        source=field_name,
        allow_single_mapping=allow_single_mapping,
    )

    normalized: list[dict[str, Any]] = []
    for index, condition in enumerate(validated_conditions):
        normalized_condition = dict(condition)
        target_id = resolve_condition_target(
            condition,
            source=f"{field_name}[{index}]",
            fallback_target=fallback_target,
        )
        if target_id is not None:
            normalized_condition["target"] = target_id

        normalized.append(normalized_condition)

    return normalized


def _lower_target_mapping(value: Any, *, field_name: str) -> dict[str, Any]:
    """Validate selector-bearing route maps while preserving per-route metadata."""
    if value is None:
        raise ValueError(f"{field_name} must not be null")
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} must be an object mapping route names to node selectors")

    normalized: dict[str, Any] = {}
    for route_name, selector in value.items():
        target_id = _lower_node_selector(
            selector,
            field_name=f"{field_name}.{route_name}",
            required=True,
        )
        if isinstance(selector, dict):
            route_config = dict(selector)
            route_config["node_id"] = target_id
            normalized[route_name] = route_config
        else:
            normalized[route_name] = target_id
    return normalized


def _create_await_edge(
    *,
    edge_class: type[EdgeBase],
    source_node_id: str,
    edge_data: EdgePayload,
    config: EdgePayload,
) -> EdgeBase | None:
    """Create an await edge from its target aliases and pull-input policy."""

    edge_type = EdgeType.AWAIT.value
    target_present, raw_target = resolve_field_presence(
        edge_data,
        config,
        edge_type,
        "target",
    )
    if not target_present:
        for container in (edge_data, config):
            if "to" in container:
                target_present = True
                raw_target = container["to"]
                break
    target = _lower_node_selector(
        raw_target,
        field_name="await.target",
        required=target_present,
    )

    targets_present, raw_targets = resolve_field_presence(
        edge_data,
        config,
        edge_type,
        "targets",
    )
    targets = (
        resolve_target_collection(
            raw_targets,
            source="await.targets",
            expand_dict_values=True,
            allow_next=False,
        )
        if targets_present
        else []
    )
    if targets:
        target = target if target else targets[0]
    elif not target:
        logger.error("[EdgeFactory] Await edge requires 'target' or 'targets'")
        return None

    include_in_input = resolve_field(edge_data, config, edge_type, "include_in_input")
    if include_in_input is None:
        include_in_input = True
    if isinstance(include_in_input, str):
        include_in_input = include_in_input.lower() == "true"

    metadata = config.copy() if config else {}
    if targets:
        metadata["targets"] = targets
    return edge_class(source_node_id, target, metadata, include_in_input)


class EdgeFactory:
    """
    개선된 Edge 팩토리

    표준 edge 구조를 직접 처리:
    {
        "id": "edge_id",
        "source": "node1",
        "target": "node2",  # optional
        "type": "conditional",
        "data": { ... }  # type-specific configuration
    }
    """

    @classmethod
    def create_from_standard(cls, edge_data: EdgePayload) -> EdgeBase | None:
        """
        표준 edge 구조에서 EdgeBase 객체 생성

        Args:
            edge_data: 표준 edge 딕셔너리

        Returns:
            생성된 EdgeBase 객체 또는 None
        """
        edge_type = edge_data.get("type", EdgeType.LINEAR.value)
        source_node_id = edge_data.get("source")

        if not source_node_id:
            logger.error(f"[EdgeFactory] Edge without source: {edge_data}")
            return None

        edge_class = EdgeRegistry.get_class(edge_type)
        if not edge_class:
            logger.warning(f"[EdgeFactory] Unknown edge type: {edge_type}")
            return None
        config = edge_data.get("data", {})

        # DSL 준비: EdgeType Enum 값 상수 (성능 + 명시성)
        _LINEAR = EdgeType.LINEAR.value
        _SELECTIVE = EdgeType.SELECTIVE.value
        _CONDITIONAL = EdgeType.CONDITIONAL.value
        _PARALLEL = EdgeType.PARALLEL.value
        _CYCLIC = EdgeType.CYCLIC.value
        _ERROR = EdgeType.ERROR.value
        _ROUTING = EdgeType.ROUTING.value
        _INTERRUPT = EdgeType.INTERRUPT.value
        _AWAIT = EdgeType.AWAIT.value

        try:
            # 타입별 파라미터 준비 (DSL: EdgeType Enum 사용)
            if edge_type == _LINEAR:
                target = resolve_manifest_target(
                    edge_data,
                    config,
                    "linear",
                    "target",
                    source="linear.target",
                    required=True,
                    allow_next=True,
                )
                return edge_class(source_node_id, target, config.get("metadata"))

            elif edge_type == _SELECTIVE:
                # 최상위 또는 data 내부에서 routes/targets 찾기 (Studio 호환)
                targets_present, raw_targets = resolve_field_presence(
                    edge_data,
                    config,
                    "selective",
                    "targets",
                )
                targets = _lower_target_mapping(
                    raw_targets if targets_present else {},
                    field_name="selective.targets",
                )
                # fallback_node_id 또는 fallback 필드 지원 (Studio 호환)
                fallback = resolve_manifest_target(
                    edge_data,
                    config,
                    "selective",
                    "fallback",
                    source="selective.fallback",
                )
                # selection_mode 또는 mode 필드 지원 (Studio 호환)
                mode = edge_data.get("selection_mode") or config.get("selection_mode") or config.get("mode", "auto")
                return edge_class(source_node_id, targets, fallback, mode, config.get("metadata"))

            elif edge_type == _CONDITIONAL:
                conditions_present, raw_conditions = resolve_field_presence(
                    edge_data,
                    config,
                    "conditional",
                    "conditions",
                )
                conditions = raw_conditions if conditions_present else []

                # 🆕 단일 condition 필드 지원 (User Friendly Schema)
                if not conditions_present and not conditions:
                    single_cond = edge_data.get("condition") or config.get("condition")
                    if single_cond:
                        conditions = [{"condition": single_cond}]

                shared_present = "target" in edge_data or "target" in config
                raw_target = edge_data["target"] if "target" in edge_data else config.get("target")
                shared_target = (
                    _lower_node_selector(
                        raw_target,
                        field_name="conditional.target",
                        required=True,
                        allow_next=True,
                    )
                    if shared_present
                    else None
                )

                # target을 조건에 포함시키는 로직 유지
                if not conditions and shared_target:
                    conditions = [
                        {
                            "condition": {"field": "always", "operator": "==", "value": True},
                            "target": shared_target,
                        }
                    ]
                else:
                    conditions = _lower_condition_selectors(
                        conditions,
                        fallback_target=shared_target,
                        field_name="conditional.conditions",
                    )

                default = resolve_manifest_target(
                    edge_data,
                    config,
                    "conditional",
                    "default_node_id",
                    source="conditional.default_node_id",
                )
                eval_mode = resolve_field(edge_data, config, "conditional", "evaluation_mode")
                return edge_class(
                    source_node_id,
                    conditions,
                    default_node_id=default,
                    evaluation_mode=eval_mode,
                    metadata=config.get("metadata"),
                )

            elif edge_type == _PARALLEL:
                from ..execution.parallel_policy import ParallelExecutionPolicy

                targets = resolve_parallel_targets(edge_data)
                policy = ParallelExecutionPolicy.from_edge(edge_data)
                merge_node = resolve_parallel_merge_target(edge_data)

                return edge_class(
                    source_node_id,
                    targets,
                    policy.mode,
                    merge_node,
                    policy.timeout_seconds,
                    policy.continue_on_error,
                    policy.max_concurrent,
                    config.get("metadata"),
                )

            elif edge_type == _CYCLIC:
                target = resolve_manifest_target(
                    edge_data,
                    config,
                    "cyclic",
                    "target",
                    source="cyclic.target",
                    allow_next=True,
                )
                if target is None:
                    target = source_node_id  # 최종 기본값: 자기 자신

                exit_node = resolve_manifest_target(
                    edge_data,
                    config,
                    "cyclic",
                    "exit_node",
                    source="cyclic.exit_node",
                )

                conditions_present, raw_conditions = resolve_field_presence(
                    edge_data,
                    config,
                    "cyclic",
                    "conditions",
                )
                conditions = _lower_condition_selectors(
                    raw_conditions if conditions_present else [],
                    field_name="cyclic.conditions",
                    allow_single_mapping=True,
                )
                has_conditions = False
                if isinstance(conditions, list):
                    has_conditions = len(conditions) > 0
                elif conditions is not None:
                    has_conditions = True

                strategy = resolve_field(edge_data, config, "cyclic", "strategy")
                if strategy is None:
                    strategy = "conditional" if has_conditions else "fixed_count"

                max_iter = resolve_field(edge_data, config, "cyclic", "max_iterations")
                backoff = resolve_field(edge_data, config, "cyclic", "backoff_base")
                max_delay = resolve_field(edge_data, config, "cyclic", "max_delay")
                timeout = resolve_field(edge_data, config, "cyclic", "timeout")

                return edge_class(
                    source_node_id,
                    target,
                    exit_node,
                    strategy,
                    max_iter,
                    condition=None,
                    conditions=conditions,
                    backoff_base=backoff,
                    max_delay=max_delay,
                    timeout_seconds=timeout,
                    metadata=config.get("metadata"),
                )

            elif edge_type == _ERROR:
                error_node = resolve_manifest_target(
                    edge_data,
                    config,
                    "error",
                    "error_node",
                    source="error.error_node_id",
                    required=True,
                )

                strategy = resolve_field(edge_data, config, "error", "strategy")
                retry_count = resolve_field(edge_data, config, "error", "retry_count")
                retry_delay = resolve_field(edge_data, config, "error", "retry_delay")
                error_types = resolve_field(edge_data, config, "error", "error_types")
                continue_node = resolve_manifest_target(
                    edge_data,
                    config,
                    "error",
                    "continue_node",
                    source="error.continue_node",
                )

                return edge_class(
                    source_node_id,
                    error_node,
                    strategy,
                    retry_count,
                    retry_delay,
                    error_types,
                    continue_node,
                    config.get("metadata"),
                )

            elif edge_type == _ROUTING:
                routes_present, raw_routes = resolve_field_presence(
                    edge_data,
                    config,
                    "routing",
                    "routes",
                )
                routes = _lower_target_mapping(
                    raw_routes if routes_present else {},
                    field_name="routing.routes",
                )
                routing_mode = resolve_field(edge_data, config, "routing", "routing_mode")
                fallback = resolve_manifest_target(
                    edge_data,
                    config,
                    "routing",
                    "fallback",
                    source="routing.fallback_node_id",
                )
                router_model = resolve_field(edge_data, config, "routing", "router_model")
                router_prompt = resolve_field(edge_data, config, "routing", "router_prompt")
                route_descriptions = resolve_field(edge_data, config, "routing", "route_descriptions")
                similarity_threshold = resolve_field(edge_data, config, "routing", "similarity_threshold")

                return edge_class(
                    source_node_id,
                    routes,
                    routing_mode,
                    fallback,
                    router_model,
                    router_prompt,
                    route_descriptions,
                    similarity_threshold,
                    config.get("metadata"),
                )

            elif edge_type == _INTERRUPT:
                continue_present, raw_continue_node = resolve_field_presence(
                    edge_data,
                    config,
                    "interrupt",
                    "continue_node",
                )

                # fallback for continue_node if target is used (standard EdgeBase)
                if not continue_present and "target" in edge_data:
                    continue_present = True
                    raw_continue_node = edge_data["target"]

                continue_node = _lower_node_selector(
                    raw_continue_node,
                    field_name="interrupt.continue_node_id",
                    required=True,
                )

                interrupt_type = resolve_field(edge_data, config, "interrupt", "interrupt_type")
                interrupt_message = resolve_field(edge_data, config, "interrupt", "interrupt_message")
                timeout_seconds = resolve_field(edge_data, config, "interrupt", "timeout_seconds")
                reject_node = resolve_manifest_target(
                    edge_data,
                    config,
                    "interrupt",
                    "reject_node",
                    source="interrupt.reject_node",
                )

                return edge_class(
                    source_node_id,
                    continue_node,
                    interrupt_type,
                    interrupt_message,
                    timeout_seconds,
                    reject_node,
                    config.get("metadata"),
                )

            elif edge_type == _AWAIT:
                return _create_await_edge(
                    edge_class=edge_class,
                    source_node_id=source_node_id,
                    edge_data=edge_data,
                    config=config,
                )

        except Exception as e:
            logger.error(f"[EdgeFactory] Failed to create {edge_type} edge: {e}")
            return None

    @classmethod
    def validate_edge(cls, edge_data: dict[str, Any]) -> list[str]:
        """
        edge 데이터 검증 (EdgeFieldSpec 기반)

        Args:
            edge_data: 검증할 edge 데이터

        Returns:
            문제점 리스트 (비어있으면 정상)
        """
        # EdgeFieldSpec 기반 검증 사용 (DSL과 동일한 스펙)
        issues = validate_edge_data(edge_data)

        # EdgeRegistry 존재 여부 추가 확인
        edge_type = edge_data.get("type")
        if edge_type and not EdgeRegistry.get_class(edge_type):
            issues.append(f"Edge type '{edge_type}' not registered in EdgeRegistry")

        return issues
