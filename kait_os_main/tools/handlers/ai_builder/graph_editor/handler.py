# 파일명: tools/handlers/graph_editor_handler.py
"""
AI Edit Mode - Graph Editor Handler

AI가 그래프를 실시간으로 편집할 수 있는 도구들의 핸들러.
SSE 이벤트를 통해 프론트엔드와 실시간 동기화됩니다.
"""

import json
import logging
import uuid
from typing import Any

from kait_os_main.core.common.enums import EdgeType
from kait_os_main.core.common.node_types import canonical_graph_node_type
from kait_os_main.tools.handlers.common.coercion import coerce_int
from kait_os_main.utils.text_truncation import format_omitted_chars_marker
from kait_os_main.utils.sse_helper import SSEHelper

logger = logging.getLogger(__name__)

SUPPORTED_GRAPH_FORMATS = {"full", "summary", "mermaid"}
SUPPORTED_EDGE_TYPES = {edge.value for edge in EdgeType}
DEFAULT_GRAPH_SEARCH_LIMIT = 50
MAX_GRAPH_SEARCH_LIMIT = 200
MAX_GRAPH_QUERY_LIMIT = 1000
MIN_MERMAID_CHAR_LIMIT = 256
MAX_MERMAID_CHAR_LIMIT = 200_000

def _resolve_context(
    context: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    resolved = context if isinstance(context, dict) else None
    if resolved is None and isinstance(_context, dict):
        resolved = _context
    if resolved is None:
        return None, "Context required"

    db = resolved.get("db")
    ai_instance_id = resolved.get("ai_instance_id")
    if not db or not ai_instance_id:
        return None, "db and ai_instance_id required in context"
    return resolved, None


class GraphEditorHandler:
    """
    그래프 편집 작업을 처리하는 핸들러.

    모든 편집 작업은:
    1. DB에 변경사항 저장
    2. SSE 이벤트 발생 (프론트엔드 동기화)
    """

    def __init__(self, db, ai_instance_id: str, sse_callback=None):
        """
        Args:
            db: AsyncSession - 데이터베이스 세션
            ai_instance_id: 편집 대상 AI 인스턴스 ID
            sse_callback: SSE 이벤트 전송 콜백 함수
        """
        self.db = db
        self.ai_instance_id = ai_instance_id
        self.sse_callback = sse_callback

    async def _emit_sse(self, event_data: str):
        """SSE 이벤트 전송"""
        if self.sse_callback:
            try:
                await self.sse_callback(event_data)
            except Exception as e:
                logger.warning(f"[GraphEditor] SSE emit failed: {e}")

    async def _get_ai_instance(self):
        """현재 AI 인스턴스 조회"""
        from kait_os_main.crud.ai import get_ai_instance

        return await get_ai_instance(self.db, self.ai_instance_id)

    async def _update_cognitive_pipeline(self, ai_instance, new_pipeline: dict[str, Any]):
        """cognitive_pipeline 업데이트"""
        from kait_os_main.crud.ai import update_ai_instance
        from kait_os_main.schemas.cognitive_architecture import AIInstanceUpdate

        update_data = AIInstanceUpdate(cognitive_pipeline=new_pipeline)
        await update_ai_instance(self.db, self.ai_instance_id, update_data)

    @staticmethod
    def _normalize_node_id(node_id: Any) -> str:
        return str(node_id or "").strip()

    @staticmethod
    def _normalize_node_type(node_type: Any) -> str:
        return str(node_type or "").strip()

    @staticmethod
    def _normalize_position(position: Any) -> tuple[dict[str, float] | None, str | None]:
        if position is None:
            return None, None
        if not isinstance(position, dict):
            return None, "position must be an object with numeric x/y"

        x = position.get("x")
        y = position.get("y")
        if x is None or y is None:
            return None, "position requires both 'x' and 'y'"
        try:
            return {"x": float(x), "y": float(y)}, None
        except Exception:
            return None, "position.x and position.y must be numbers"

    @staticmethod
    def _normalize_config(config: Any) -> tuple[dict[str, Any] | None, str | None]:
        if config is None:
            return None, None
        if not isinstance(config, dict):
            return None, "config must be an object"
        return config, None

    @staticmethod
    def _build_default_position(node_count: int) -> dict[str, float]:
        return {"x": 100 + (node_count % 3) * 250, "y": 100 + (node_count // 3) * 150}

    @staticmethod
    def _normalize_edge_type(edge_type: Any) -> str:
        normalized = str(edge_type or EdgeType.LINEAR.value).strip().lower()
        return normalized or EdgeType.LINEAR.value

    @staticmethod
    def _normalize_optional_text(value: Any) -> str | None:
        if value is None:
            return None
        normalized = str(value).strip()
        return normalized or None

    @staticmethod
    def _clip_mermaid(mermaid: str, max_output_chars: int | None) -> tuple[str, bool]:
        if max_output_chars is None:
            return mermaid, False
        limit = coerce_int(
            max_output_chars,
            MAX_MERMAID_CHAR_LIMIT,
            minimum=MIN_MERMAID_CHAR_LIMIT,
            maximum=MAX_MERMAID_CHAR_LIMIT,
        )
        if len(mermaid) <= limit:
            return mermaid, False
        omitted = max(0, len(mermaid) - limit)
        clipped = mermaid[:limit].rstrip() + f"\n%% {format_omitted_chars_marker(omitted)}"
        return clipped, True

    async def add_node(
        self,
        node_id: str,
        node_type: str,
        position: dict[str, float] | None = None,
        config: dict[str, Any] | None = None,
        label: str | None = None,
        validate: bool = False,  # ✨ NEW: 선택적 검증
    ) -> dict[str, Any]:
        """
        그래프에 새 노드 추가

        Args:
            node_id: 노드 고유 ID
            node_type: llm_node, tool_node, processor
            position: {x, y} 캔버스 위치
            config: 노드 타입별 설정
            label: 표시 이름
            validate: True일 경우 엄격한 검증 수행 (n8n 스타일 유지: 기본값 False)
        """
        try:
            node_id = self._normalize_node_id(node_id)
            node_type = self._normalize_node_type(node_type)
            if not node_id:
                return {"success": False, "error_type": "validation_error", "message": "node_id is required"}
            if not node_type:
                return {"success": False, "error_type": "validation_error", "message": "node_type is required"}

            position, position_error = self._normalize_position(position)
            if position_error:
                return {"success": False, "error_type": "validation_error", "message": position_error}

            config, config_error = self._normalize_config(config)
            if config_error:
                return {"success": False, "error_type": "validation_error", "message": config_error}

            ai_instance = await self._get_ai_instance()
            if not ai_instance:
                return {"success": False, "message": f"AI instance not found: {self.ai_instance_id}"}

            pipeline = ai_instance.cognitive_pipeline or {"nodes": {}, "edges": []}
            nodes = pipeline.get("nodes", {})

            # 중복 체크
            if node_id in nodes:
                return {"success": False, "message": f"Node '{node_id}' already exists"}

            # ✨ validate=True: 조기 검증
            if validate:
                from .validation import GraphValidator, merge_validation_results

                validator = GraphValidator(db=self.db)

                # 1. Config 스키마 검증
                config_result = await validator.validate_node_config(node_type, config, node_id)

                # 2. Expression 문법 검증
                expr_result = validator.validate_expressions(config, node_id)

                # 검증 실패 시 즉시 반환
                validation_response = merge_validation_results(config_result, expr_result)
                if not validation_response.get("success", False):
                    return validation_response

            canonical_type = canonical_graph_node_type(node_type) or node_type
            if canonical_type == "tool_node":
                tool_name = str((config or {}).get("tool_name") or "").strip()
                if not tool_name:
                    return {
                        "success": False,
                        "error_type": "validation_error",
                        "message": "tool_node requires config.tool_name",
                    }
            elif canonical_type == "processor":
                processor_id = str((config or {}).get("processor_id") or "").strip()
                if not processor_id:
                    return {
                        "success": False,
                        "error_type": "validation_error",
                        "message": "processor node requires config.processor_id",
                    }

            # 기본 위치 계산 (기존 노드들 기준)
            if not position:
                existing_count = len(nodes)
                position = self._build_default_position(existing_count)

            # 노드 데이터 구성
            node_data = {"type": canonical_type, "position": position, "label": label or node_id}

            # 타입별 설정 추가
            if canonical_type == "llm_node":
                llm_config = config or {}
                node_data.update(
                    {
                        "provider": llm_config.get("provider", "openai"),
                        "model": llm_config.get("model", "gpt-4o-mini"),
                        "system_prompt": llm_config.get("system_prompt", ""),
                        "temperature": llm_config.get("temperature", 0.7),
                    }
                )
            elif canonical_type == "tool_node":
                tool_config = config or {}
                node_data.update(
                    {"tool_name": tool_config.get("tool_name"), "tool_config": tool_config.get("tool_config", {})}
                )
            elif canonical_type == "processor":
                processor_config = config or {}
                node_data["processor_id"] = processor_config.get("processor_id")
            elif config:
                node_data.update(config)

            # 노드 추가
            nodes[node_id] = node_data
            pipeline["nodes"] = nodes

            # ✨ validate=True: 그래프 구조 검증
            if validate:
                from .validation import GraphValidator

                validator = GraphValidator(db=self.db)
                structure_result = await validator.validate_graph_structure(pipeline, node_id)

                # 구조적 에러가 있으면 반환 (경고는 포함하되 진행)
                if not structure_result.is_valid:
                    return structure_result.to_dict()

            # DB 업데이트
            await self._update_cognitive_pipeline(ai_instance, pipeline)

            # SSE 이벤트 발생
            await self._emit_sse(
                SSEHelper.graph_node_added(node_id=node_id, node_type=canonical_type, position=position, data=node_data)
            )

            logger.info(f"[GraphEditor] Node added: {node_id} ({canonical_type})")

            # 성공 응답 (validate=True인 경우 경고 포함 가능)
            response = {"success": True, "node_id": node_id, "message": f"Node '{node_id}' added successfully"}
            if validate and structure_result.warnings:
                response["warnings"] = structure_result.warnings
            return response

        except ValueError as e:
            # ValidationError from CRUD layer
            logger.error(f"[GraphEditor] add_node validation failed: {e}", exc_info=True)
            return {"success": False, "error_type": "validation_error", "message": str(e)}
        except Exception as e:
            logger.error(f"[GraphEditor] add_node failed: {e}", exc_info=True)
            return {"success": False, "error_type": "internal_error", "message": str(e)}

    async def update_node(self, node_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        """
        노드 설정 업데이트

        Args:
            node_id: 업데이트할 노드 ID
            changes: 변경할 속성들 {position, config, label, ...}
        """
        try:
            node_id = self._normalize_node_id(node_id)
            if not node_id:
                return {"success": False, "error_type": "validation_error", "message": "node_id is required"}
            if not isinstance(changes, dict) or not changes:
                return {
                    "success": False,
                    "error_type": "validation_error",
                    "message": "changes must be a non-empty object",
                }

            ai_instance = await self._get_ai_instance()
            if not ai_instance:
                return {"success": False, "message": "AI instance not found"}

            pipeline = ai_instance.cognitive_pipeline or {"nodes": {}, "edges": []}
            nodes = pipeline.get("nodes", {})

            if node_id not in nodes:
                return {"success": False, "message": f"Node '{node_id}' not found"}

            node = nodes[node_id]
            updated_fields = []

            # 변경 적용
            if "position" in changes:
                normalized_position, position_error = self._normalize_position(changes["position"])
                if position_error:
                    return {"success": False, "error_type": "validation_error", "message": position_error}
                node["position"] = normalized_position
                updated_fields.append("position")

            if "label" in changes:
                node["label"] = changes["label"]
                updated_fields.append("label")

            if "config" in changes:
                # config는 병합
                for key, value in changes["config"].items():
                    node[key] = value
                    updated_fields.append(f"config.{key}")

            # DB 업데이트
            pipeline["nodes"] = nodes
            await self._update_cognitive_pipeline(ai_instance, pipeline)

            # SSE 이벤트
            await self._emit_sse(SSEHelper.graph_node_updated(node_id, changes))

            logger.info(f"[GraphEditor] Node updated: {node_id} ({updated_fields})")
            return {
                "success": True,
                "node_id": node_id,
                "updated_fields": updated_fields,
                "message": f"Node '{node_id}' updated",
            }

        except Exception as e:
            logger.error(f"[GraphEditor] update_node failed: {e}", exc_info=True)
            return {"success": False, "message": str(e)}

    async def remove_node(self, node_id: str) -> dict[str, Any]:
        """
        노드 제거 (연결된 엣지도 함께 제거)

        Args:
            node_id: 제거할 노드 ID
        """
        try:
            node_id = self._normalize_node_id(node_id)
            if not node_id:
                return {"success": False, "error_type": "validation_error", "message": "node_id is required"}

            ai_instance = await self._get_ai_instance()
            if not ai_instance:
                return {"success": False, "message": "AI instance not found"}

            pipeline = ai_instance.cognitive_pipeline or {"nodes": {}, "edges": []}
            nodes = pipeline.get("nodes", {})
            edges = pipeline.get("edges", [])

            if node_id not in nodes:
                return {"success": False, "message": f"Node '{node_id}' not found"}

            # 노드 제거
            del nodes[node_id]

            # 연결된 엣지 제거
            removed_edges = []
            new_edges = []
            for edge in edges:
                if edge.get("source") == node_id or edge.get("target") == node_id:
                    removed_edges.append(edge.get("id", f"{edge.get('source')}->{edge.get('target')}"))
                else:
                    new_edges.append(edge)

            # entry_node가 제거된 노드면 초기화
            if pipeline.get("entry_node_id") == node_id:
                pipeline["entry_node_id"] = None

            pipeline["nodes"] = nodes
            pipeline["edges"] = new_edges

            # DB 업데이트
            await self._update_cognitive_pipeline(ai_instance, pipeline)

            # SSE 이벤트
            await self._emit_sse(SSEHelper.graph_node_removed(node_id))

            logger.info(f"[GraphEditor] Node removed: {node_id} (edges: {removed_edges})")
            return {
                "success": True,
                "node_id": node_id,
                "removed_edges": removed_edges,
                "message": f"Node '{node_id}' removed with {len(removed_edges)} edges",
            }

        except Exception as e:
            logger.error(f"[GraphEditor] remove_node failed: {e}", exc_info=True)
            return {"success": False, "message": str(e)}

    async def add_edge(
        self,
        source: str,
        target: str,
        edge_type: str = "linear",
        edge_id: str | None = None,
        config: dict[str, Any] | None = None,
        validate: bool = False,  # ✨ 선택적 검증
        validate_schema: bool = True,  # ✨ NEW: 스키마 호환성 검증 (기본 활성화)
        strict_schema: bool = False,  # ✨ NEW: 엄격 모드 (비호환 시 차단)
    ) -> dict[str, Any]:
        """
        노드 간 엣지 추가

        Args:
            source: 시작 노드 ID
            target: 대상 노드 ID
            edge_type: linear, parallel, conditional, selective, cyclic
            edge_id: 엣지 ID (자동 생성)
            config: 엣지 타입별 설정
            validate: True일 경우 엄격한 검증 수행
            validate_schema: 스키마 호환성 검증 여부 (기본: True)
            strict_schema: 스키마 비호환 시 차단 여부 (기본: False=경고만)
        """
        try:
            source = self._normalize_node_id(source)
            target = self._normalize_node_id(target)
            if not source:
                return {"success": False, "error_type": "validation_error", "message": "source is required"}
            if not target:
                return {"success": False, "error_type": "validation_error", "message": "target is required"}

            edge_type = self._normalize_edge_type(edge_type)
            if edge_type not in SUPPORTED_EDGE_TYPES:
                return {
                    "success": False,
                    "error_type": "validation_error",
                    "message": f"Unsupported edge_type '{edge_type}'. Supported: {sorted(SUPPORTED_EDGE_TYPES)}",
                }

            config, config_error = self._normalize_config(config)
            if config_error:
                return {"success": False, "error_type": "validation_error", "message": config_error}

            if edge_type == EdgeType.CONDITIONAL.value:
                condition = str((config or {}).get("condition") or "").strip()
                if not condition:
                    return {
                        "success": False,
                        "error_type": "validation_error",
                        "message": "conditional edge requires config.condition",
                    }

            if edge_type == EdgeType.SELECTIVE.value:
                options = (config or {}).get("options")
                if not isinstance(options, list) or not options:
                    return {
                        "success": False,
                        "error_type": "validation_error",
                        "message": "selective edge requires non-empty config.options",
                    }

            if edge_type == EdgeType.CYCLIC.value and config and "max_iterations" in config:
                max_iterations = coerce_int(config.get("max_iterations"), 10, minimum=1, maximum=10_000)
                config["max_iterations"] = max_iterations

            ai_instance = await self._get_ai_instance()
            if not ai_instance:
                return {"success": False, "message": "AI instance not found"}

            pipeline = ai_instance.cognitive_pipeline or {"nodes": {}, "edges": []}
            nodes = pipeline.get("nodes", {})
            edges = pipeline.get("edges", [])

            # 노드 존재 확인
            if source not in nodes:
                return {"success": False, "message": f"Source node '{source}' not found"}
            if target not in nodes:
                return {"success": False, "message": f"Target node '{target}' not found"}

            # 스키마 호환성 검증 결과 저장
            schema_warnings = []
            schema_suggestions = []

            # ✨ NEW: 스키마 호환성 검증 (validate_schema가 True일 때)
            if validate_schema:
                from .validation import GraphValidator

                validator = GraphValidator(db=self.db)
                schema_result = validator.validate_edge_schema_compatibility(
                    source, target, nodes, strict=strict_schema
                )

                # 엄격 모드에서 비호환이면 차단
                if strict_schema and not schema_result.is_valid:
                    response = schema_result.to_dict()
                    # 변환 제안 포함
                    if hasattr(schema_result, "suggestions") and schema_result.suggestions:
                        response["suggestions"] = schema_result.suggestions
                    return response

                # 경고와 제안 수집
                schema_warnings = schema_result.warnings
                if hasattr(schema_result, "suggestions"):
                    schema_suggestions = schema_result.suggestions

            # ✨ validate=True: 조기 검증
            if validate:
                from .validation import GraphValidator

                validator = GraphValidator(db=self.db)

                # 엣지 타겟 검증
                edge_result = await validator.validate_edge_targets(source, target, nodes)
                if not edge_result.is_valid:
                    return edge_result.to_dict()

                # config의 표현식 검증
                if config:
                    expr_result = validator.validate_expressions(config, f"edge_{source}_to_{target}")
                    if not expr_result.is_valid:
                        return expr_result.to_dict()

            # 엣지 ID 생성
            if not edge_id:
                edge_id = f"{source}_to_{target}_{str(uuid.uuid4())[:8]}"

            # 중복 체크
            for edge in edges:
                if edge.get("source") == source and edge.get("target") == target:
                    return {"success": False, "message": f"Edge from '{source}' to '{target}' already exists"}

            # 엣지 데이터 구성
            edge_data = {"id": edge_id, "source": source, "target": target, "type": edge_type}

            # 타입별 설정 추가
            if config:
                if edge_type == EdgeType.CONDITIONAL.value:
                    edge_data["condition"] = config.get("condition", "")
                elif edge_type == EdgeType.SELECTIVE.value:
                    edge_data["options"] = config.get("options", [])
                    edge_data["criteria"] = config.get("criteria", "")
                elif edge_type == EdgeType.CYCLIC.value:
                    edge_data["max_iterations"] = config.get("max_iterations", 10)
                    edge_data["condition"] = config.get("condition", "")

            edges.append(edge_data)
            pipeline["edges"] = edges

            # DB 업데이트
            await self._update_cognitive_pipeline(ai_instance, pipeline)

            # SSE 이벤트
            await self._emit_sse(
                SSEHelper.graph_edge_added(
                    edge_id=edge_id, source=source, target=target, edge_type=edge_type, data=edge_data
                )
            )

            logger.info(f"[GraphEditor] Edge added: {source} -> {target} ({edge_type})")

            # 성공 응답 구성
            response = {"success": True, "edge_id": edge_id, "message": f"Edge added: {source} -> {target}"}

            # 스키마 경고가 있으면 포함
            if schema_warnings:
                response["warnings"] = schema_warnings

            # 변환 제안이 있으면 포함
            if schema_suggestions:
                response["suggestions"] = schema_suggestions

            return response

        except ValueError as e:
            logger.error(f"[GraphEditor] add_edge validation failed: {e}", exc_info=True)
            return {"success": False, "error_type": "validation_error", "message": str(e)}
        except Exception as e:
            logger.error(f"[GraphEditor] add_edge failed: {e}", exc_info=True)
            return {"success": False, "error_type": "internal_error", "message": str(e)}

    async def remove_edge(
        self, edge_id: str | None = None, source: str | None = None, target: str | None = None
    ) -> dict[str, Any]:
        """
        엣지 제거 (edge_id 또는 source+target으로 지정)
        """
        try:
            edge_id = self._normalize_optional_text(edge_id)
            source = self._normalize_optional_text(source)
            target = self._normalize_optional_text(target)
            if not edge_id and not (source and target):
                return {
                    "success": False,
                    "error_type": "validation_error",
                    "message": "Provide edge_id or both source and target",
                }

            ai_instance = await self._get_ai_instance()
            if not ai_instance:
                return {"success": False, "message": "AI instance not found"}

            pipeline = ai_instance.cognitive_pipeline or {"nodes": {}, "edges": []}
            edges = pipeline.get("edges", [])

            # 제거할 엣지 찾기
            removed_edge_id = None
            new_edges = []

            for edge in edges:
                should_remove = False

                if edge_id and edge.get("id") == edge_id:
                    should_remove = True
                    removed_edge_id = edge_id
                elif source and target:
                    if edge.get("source") == source and edge.get("target") == target:
                        should_remove = True
                        removed_edge_id = edge.get("id", f"{source}->{target}")

                if not should_remove:
                    new_edges.append(edge)

            if not removed_edge_id:
                return {"success": False, "message": "Edge not found"}

            pipeline["edges"] = new_edges

            # DB 업데이트
            await self._update_cognitive_pipeline(ai_instance, pipeline)

            # SSE 이벤트
            await self._emit_sse(SSEHelper.graph_edge_removed(removed_edge_id))

            logger.info(f"[GraphEditor] Edge removed: {removed_edge_id}")
            return {"success": True, "edge_id": removed_edge_id, "message": f"Edge '{removed_edge_id}' removed"}

        except Exception as e:
            logger.error(f"[GraphEditor] remove_edge failed: {e}", exc_info=True)
            return {"success": False, "message": str(e)}

    async def get_graph(
        self,
        include_details: bool = True,
        format: str = "full",
        validate: bool = False,  # ✨ NEW: 그래프 검증 포함 여부
        max_nodes: int | None = None,
        max_edges: int | None = None,
        max_output_chars: int | None = None,
    ) -> dict[str, Any]:
        """
        현재 그래프 구조 조회

        Args:
            include_details: 상세 설정 포함 여부
            format: full, summary, mermaid
            validate: True일 경우 그래프 검증 결과 포함
            max_nodes: 반환할 최대 노드 수 (선택)
            max_edges: 반환할 최대 엣지 수 (선택)
            max_output_chars: mermaid 반환 최대 길이 제한 (선택)
        """
        try:
            format = str(format or "full").strip().lower()
            if format not in SUPPORTED_GRAPH_FORMATS:
                return {
                    "success": False,
                    "error_type": "validation_error",
                    "message": f"Unsupported format '{format}'. Supported: {sorted(SUPPORTED_GRAPH_FORMATS)}",
                }

            ai_instance = await self._get_ai_instance()
            if not ai_instance:
                return {"success": False, "message": "AI instance not found"}

            pipeline = ai_instance.cognitive_pipeline or {"nodes": {}, "edges": []}
            nodes = pipeline.get("nodes", {})
            edges = pipeline.get("edges", [])
            entry_node_id = pipeline.get("entry_node_id")

            total_node_count = len(nodes)
            total_edge_count = len(edges)
            normalized_max_nodes = (
                coerce_int(max_nodes, total_node_count, minimum=1, maximum=MAX_GRAPH_QUERY_LIMIT)
                if max_nodes is not None
                else None
            )
            normalized_max_edges = (
                coerce_int(max_edges, total_edge_count, minimum=1, maximum=MAX_GRAPH_QUERY_LIMIT)
                if max_edges is not None
                else None
            )

            visible_node_items = list(nodes.items())
            nodes_truncated = False
            if normalized_max_nodes is not None and len(visible_node_items) > normalized_max_nodes:
                visible_node_items = visible_node_items[:normalized_max_nodes]
                nodes_truncated = True
            visible_nodes = dict(visible_node_items)
            visible_node_ids = set(visible_nodes.keys())

            visible_edges = [
                edge
                for edge in edges
                if edge.get("source") in visible_node_ids and edge.get("target") in visible_node_ids
            ]
            edges_truncated = len(visible_edges) < len(edges)
            if normalized_max_edges is not None and len(visible_edges) > normalized_max_edges:
                visible_edges = visible_edges[:normalized_max_edges]
                edges_truncated = True

            node_types: dict[str, int] = {}
            for node in visible_nodes.values():
                t = node.get("type", "unknown")
                node_types[t] = node_types.get(t, 0) + 1

            summary = {
                "node_count": len(visible_nodes),
                "edge_count": len(visible_edges),
                "total_node_count": total_node_count,
                "total_edge_count": total_edge_count,
                "node_types": node_types,
                "entry_node_id": entry_node_id,
            }
            limits = {
                "max_nodes": normalized_max_nodes,
                "max_edges": normalized_max_edges,
                "max_output_chars": max_output_chars,
            }
            truncation = {
                "nodes": nodes_truncated,
                "edges": edges_truncated,
                "mermaid": False,
            }

            if format == "summary":
                # 요약 형식
                summary_result = {"summary": summary}

                # ✨ validate=True: 검증 결과 추가
                if validate:
                    from .validation import GraphValidator

                    validator = GraphValidator(db=self.db)
                    validation_result = await validator.validate_graph_structure(pipeline)
                    summary_result["validation"] = {
                        "is_valid": validation_result.is_valid,
                        "errors": validation_result.errors,
                        "warnings": validation_result.warnings,
                    }

                summary_result["limits"] = limits
                if any(truncation.values()):
                    summary_result["truncated"] = truncation
                return summary_result

            if format == "mermaid":
                # Mermaid 다이어그램
                lines = ["graph TD"]

                for node_id, node in visible_nodes.items():
                    label = node.get("label", node_id)
                    node_type = node.get("type", "unknown")
                    # 노드 형태: llm_node는 둥근 사각형, tool_node는 마름모, processor는 사각형
                    if node_type == "llm_node":
                        lines.append(f"    {node_id}(({label}))")
                    elif node_type == "tool_node":
                        lines.append(f"    {node_id}{{{{{label}}}}}")
                    else:
                        lines.append(f"    {node_id}[{label}]")

                for edge in visible_edges:
                    src = edge.get("source")
                    tgt = edge.get("target")
                    edge_type = edge.get("type", "linear")

                    if edge_type == EdgeType.LINEAR.value:
                        lines.append(f"    {src} --> {tgt}")
                    elif edge_type == EdgeType.CONDITIONAL.value:
                        cond = edge.get("condition", "?")
                        lines.append(f"    {src} -->|{cond}| {tgt}")
                    else:
                        lines.append(f"    {src} -.-> {tgt}")

                mermaid_text = "\n".join(lines)
                mermaid_text, mermaid_truncated = self._clip_mermaid(mermaid_text, max_output_chars)
                truncation["mermaid"] = mermaid_truncated
                mermaid_result = {"mermaid": mermaid_text, "summary": summary}

                # ✨ validate=True: 검증 결과 주석으로 추가
                if validate:
                    from .validation import GraphValidator

                    validator = GraphValidator(db=self.db)
                    validation_result = await validator.validate_graph_structure(pipeline)

                    if not validation_result.is_valid or validation_result.warnings:
                        lines.append("\n    %% Validation Results:")
                        for error in validation_result.errors:
                            lines.append(f"    %% ERROR: {error['message']}")
                        for warning in validation_result.warnings:
                            lines.append(f"    %% WARNING: {warning}")
                        validated_mermaid = "\n".join(lines)
                        validated_mermaid, mermaid_truncated = self._clip_mermaid(validated_mermaid, max_output_chars)
                        truncation["mermaid"] = truncation["mermaid"] or mermaid_truncated
                        mermaid_result["mermaid"] = validated_mermaid

                    mermaid_result["validation"] = {
                        "is_valid": validation_result.is_valid,
                        "errors": validation_result.errors,
                        "warnings": validation_result.warnings,
                    }

                mermaid_result["limits"] = limits
                if any(truncation.values()):
                    mermaid_result["truncated"] = truncation
                return mermaid_result

            # Full format
            result = {
                "nodes": visible_nodes if include_details else {k: {"type": v.get("type")} for k, v in visible_nodes.items()},
                "edges": visible_edges,
                "entry_node_id": entry_node_id,
                "summary": summary,
                "limits": limits,
            }

            # ✨ validate=True: 검증 결과 추가
            if validate:
                from .validation import GraphValidator

                validator = GraphValidator(db=self.db)
                validation_result = await validator.validate_graph_structure(pipeline)
                result["validation"] = {
                    "is_valid": validation_result.is_valid,
                    "errors": validation_result.errors,
                    "warnings": validation_result.warnings,
                }

            if any(truncation.values()):
                result["truncated"] = truncation
            return result

        except Exception as e:
            logger.error(f"[GraphEditor] get_graph failed: {e}", exc_info=True)
            return {"success": False, "error_type": "internal_error", "message": str(e)}

    async def check_edge_compatibility(self, source: str, target: str) -> dict[str, Any]:
        """
        엣지 연결 전 스키마 호환성 미리 체크 (프론트엔드 실시간 피드백용)

        Args:
            source: 시작 노드 ID
            target: 대상 노드 ID

        Returns:
            {
                "compatible": bool,
                "warnings": [],
                "errors": [],
                "suggestions": []  # 변환 노드 제안
            }
        """
        try:
            source = self._normalize_node_id(source)
            target = self._normalize_node_id(target)
            if not source or not target:
                return {"compatible": False, "errors": ["source and target are required"]}

            ai_instance = await self._get_ai_instance()
            if not ai_instance:
                return {"compatible": False, "errors": ["AI instance not found"]}

            pipeline = ai_instance.cognitive_pipeline or {"nodes": {}, "edges": []}
            nodes = pipeline.get("nodes", {})

            # 노드 존재 확인
            if source not in nodes:
                return {"compatible": False, "errors": [f"Source node '{source}' not found"]}
            if target not in nodes:
                return {"compatible": False, "errors": [f"Target node '{target}' not found"]}

            # 스키마 호환성 검증
            from .validation import GraphValidator

            validator = GraphValidator(db=self.db)
            result = validator.validate_edge_schema_compatibility(source, target, nodes, strict=False)

            response = {
                "compatible": result.is_valid,
                "warnings": result.warnings,
                "errors": [e.get("message", str(e)) for e in result.errors] if result.errors else [],
                "source_node": {
                    "id": source,
                    "type": nodes[source].get("type"),
                    "label": nodes[source].get("label", source),
                },
                "target_node": {
                    "id": target,
                    "type": nodes[target].get("type"),
                    "label": nodes[target].get("label", target),
                },
            }

            # 변환 제안 포함
            if hasattr(result, "suggestions") and result.suggestions:
                response["suggestions"] = result.suggestions

            return response

        except Exception as e:
            logger.error(f"[GraphEditor] check_edge_compatibility failed: {e}", exc_info=True)
            return {"compatible": True, "warnings": [f"Could not validate: {str(e)}"]}

    async def get_node_schema(self, node_id: str) -> dict[str, Any]:
        """
        특정 노드의 data_schema 조회 (프론트엔드 UI용)

        Args:
            node_id: 노드 ID

        Returns:
            {
                "input": {...},
                "output": {...}
            }
        """
        try:
            node_id = self._normalize_node_id(node_id)
            if not node_id:
                return {"error": "node_id is required"}

            ai_instance = await self._get_ai_instance()
            if not ai_instance:
                return {"error": "AI instance not found"}

            pipeline = ai_instance.cognitive_pipeline or {"nodes": {}, "edges": []}
            nodes = pipeline.get("nodes", {})

            if node_id not in nodes:
                return {"error": f"Node '{node_id}' not found"}

            node = nodes[node_id]
            node_type = node.get("type", "unknown")

            # 스키마 조회 (L2 로직 - 지연 로딩)
            import importlib
            pkg = ".".join(["kait_os_main", "core", "orchestration", "graph", "schema_validator"])
            mod = importlib.import_module(pkg)
            get_node_data_schema = mod.get_node_data_schema

            return {"node_id": node_id, "node_type": node_type, "schema": get_node_data_schema(node_type)}

        except Exception as e:
            logger.error(f"[GraphEditor] get_node_schema failed: {e}", exc_info=True)
            return {"error": str(e)}

    async def search_graph(
        self,
        query: str | None = None,
        node_type: str | None = None,
        tool_name: str | None = None,
        limit: int = DEFAULT_GRAPH_SEARCH_LIMIT,
        include_edges: bool = True,
        include_config: bool = False,
    ) -> dict[str, Any]:
        """그래프에서 노드/엣지를 조건으로 검색."""
        try:
            ai_instance = await self._get_ai_instance()
            if not ai_instance:
                return {"success": False, "message": "AI instance not found"}

            normalized_query = str(query or "").strip().lower()
            canonical_filter = canonical_graph_node_type(node_type) if node_type else None
            exact_tool_name = str(tool_name or "").strip() or None
            max_results = coerce_int(limit, DEFAULT_GRAPH_SEARCH_LIMIT, minimum=1, maximum=MAX_GRAPH_SEARCH_LIMIT)

            pipeline = ai_instance.cognitive_pipeline or {"nodes": {}, "edges": []}
            nodes = pipeline.get("nodes", {})
            edges = pipeline.get("edges", [])

            matched_nodes: list[dict[str, Any]] = []
            matched_node_ids: set[str] = set()

            for current_node_id, node in nodes.items():
                raw_type = str(node.get("type", "unknown"))
                canonical_type = canonical_graph_node_type(raw_type) or raw_type
                if canonical_filter and canonical_type != canonical_filter:
                    continue

                current_tool_name = str(node.get("tool_name") or "").strip() or None
                if exact_tool_name and current_tool_name != exact_tool_name:
                    continue

                searchable = " ".join(
                    [
                        str(current_node_id),
                        str(node.get("label", "")),
                        str(raw_type),
                        str(node.get("tool_name", "")),
                        str(node.get("processor_id", "")),
                    ]
                ).lower()
                if normalized_query and normalized_query not in searchable:
                    continue

                node_payload: dict[str, Any] = {
                    "node_id": current_node_id,
                    "type": raw_type,
                    "canonical_type": canonical_type,
                    "label": node.get("label", current_node_id),
                }
                if include_config:
                    node_payload["config"] = node
                else:
                    for key in ("tool_name", "processor_id", "provider", "model"):
                        if key in node and node.get(key) is not None:
                            node_payload[key] = node.get(key)

                matched_nodes.append(node_payload)
                matched_node_ids.add(current_node_id)
                if len(matched_nodes) >= max_results:
                    break

            matched_edges: list[dict[str, Any]] = []
            if include_edges and matched_node_ids:
                for edge in edges:
                    src = edge.get("source")
                    tgt = edge.get("target")
                    if src in matched_node_ids or tgt in matched_node_ids:
                        matched_edges.append(edge)

            return {
                "success": True,
                "query": query,
                "filters": {
                    "node_type": node_type,
                    "canonical_node_type": canonical_filter,
                    "tool_name": exact_tool_name,
                    "limit": max_results,
                    "include_edges": include_edges,
                    "include_config": include_config,
                },
                "count": len(matched_nodes),
                "nodes": matched_nodes,
                "edges": matched_edges,
                "summary": {
                    "total_nodes_in_graph": len(nodes),
                    "total_edges_in_graph": len(edges),
                    "matched_nodes": len(matched_nodes),
                    "matched_edges": len(matched_edges),
                },
            }
        except Exception as e:
            logger.error(f"[GraphEditor] search_graph failed: {e}", exc_info=True)
            return {"success": False, "error_type": "internal_error", "message": str(e)}

    async def set_entry_node(self, node_id: str) -> dict[str, Any]:
        """
        진입 노드 설정

        Args:
            node_id: 진입 노드로 설정할 노드 ID
        """
        try:
            node_id = self._normalize_node_id(node_id)
            if not node_id:
                return {"success": False, "error_type": "validation_error", "message": "node_id is required"}

            ai_instance = await self._get_ai_instance()
            if not ai_instance:
                return {"success": False, "message": "AI instance not found"}

            pipeline = ai_instance.cognitive_pipeline or {"nodes": {}, "edges": []}
            nodes = pipeline.get("nodes", {})

            if node_id not in nodes:
                return {"success": False, "message": f"Node '{node_id}' not found"}

            previous_entry = pipeline.get("entry_node_id")
            pipeline["entry_node_id"] = node_id

            # DB 업데이트
            await self._update_cognitive_pipeline(ai_instance, pipeline)

            # SSE 이벤트
            await self._emit_sse(SSEHelper.graph_updated(ai_instance_id=self.ai_instance_id, full_sync=False))

            logger.info(f"[GraphEditor] Entry node set: {node_id} (was: {previous_entry})")
            return {
                "success": True,
                "previous_entry": previous_entry,
                "new_entry": node_id,
                "message": f"Entry node set to '{node_id}'",
            }

        except Exception as e:
            logger.error(f"[GraphEditor] set_entry_node failed: {e}", exc_info=True)
            return {"success": False, "message": str(e)}


# === UTCP 도구 함수들 (module+function 방식) ===


def _parse_json_maybe(value: Any, field_name: str) -> tuple[Any, str | None]:
    if not isinstance(value, str):
        return value, None
    try:
        return json.loads(value), None
    except json.JSONDecodeError:
        return None, f"Invalid {field_name} JSON"


def _build_graph_handler(
    context: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
) -> tuple[GraphEditorHandler | None, dict[str, Any] | None]:
    resolved, error_message = _resolve_context(context=context, _context=_context)
    if error_message:
        return None, {"success": False, "message": error_message}

    assert resolved is not None
    handler = GraphEditorHandler(
        resolved.get("db"),
        resolved.get("ai_instance_id"),
        resolved.get("sse_callback"),
    )
    return handler, None


async def graph_add_node(
    node_id: str,
    node_type: str,
    position: dict[str, float] | None = None,
    config: dict[str, Any] | None = None,
    node_config: dict[str, Any] | None = None,
    label: str | None = None,
    validate: bool = False,  # ✨ NEW
    context: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """UTCP: 그래프에 노드 추가"""
    handler, error = _build_graph_handler(context=context, _context=_context)
    if error:
        return error
    assert handler is not None

    parsed_position, parse_error = _parse_json_maybe(position, "position")
    if parse_error:
        return {"success": False, "message": parse_error}

    parsed_config, parse_error = _parse_json_maybe(config, "config")
    if parse_error:
        return {"success": False, "message": parse_error}

    parsed_node_config, parse_error = _parse_json_maybe(node_config, "node_config")
    if parse_error:
        return {"success": False, "message": parse_error}

    if parsed_config is None and parsed_node_config is not None:
        parsed_config = parsed_node_config

    return await handler.add_node(node_id, node_type, parsed_position, parsed_config, label, validate)


async def graph_update_node(
    node_id: str,
    changes: dict[str, Any],
    context: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """UTCP: 노드 업데이트"""
    handler, error = _build_graph_handler(context=context, _context=_context)
    if error:
        return error
    assert handler is not None

    parsed_changes, parse_error = _parse_json_maybe(changes, "changes")
    if parse_error:
        return {"success": False, "message": parse_error}

    if not isinstance(parsed_changes, dict):
        return {"success": False, "message": "changes must be an object"}

    return await handler.update_node(node_id, parsed_changes)


async def graph_remove_node(
    node_id: str,
    context: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """UTCP: 노드 제거"""
    handler, error = _build_graph_handler(context=context, _context=_context)
    if error:
        return error
    assert handler is not None

    return await handler.remove_node(node_id)


async def graph_add_edge(
    source: str,
    target: str,
    edge_type: str = "linear",
    edge_id: str | None = None,
    config: dict[str, Any] | None = None,
    edge_data: dict[str, Any] | None = None,
    validate: bool = False,
    validate_schema: bool = True,  # ✨ NEW: 스키마 호환성 검증
    strict_schema: bool = False,  # ✨ NEW: 엄격 모드
    context: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """UTCP: 엣지 추가"""
    handler, error = _build_graph_handler(context=context, _context=_context)
    if error:
        return error
    assert handler is not None

    parsed_config, parse_error = _parse_json_maybe(config, "config")
    if parse_error:
        return {"success": False, "message": parse_error}

    parsed_edge_data, parse_error = _parse_json_maybe(edge_data, "edge_data")
    if parse_error:
        return {"success": False, "message": parse_error}

    if parsed_config is None and parsed_edge_data is not None:
        parsed_config = parsed_edge_data

    return await handler.add_edge(
        source,
        target,
        edge_type,
        edge_id,
        parsed_config,
        validate,
        validate_schema,
        strict_schema,
    )


async def graph_remove_edge(
    edge_id: str | None = None,
    source: str | None = None,
    target: str | None = None,
    context: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """UTCP: 엣지 제거"""
    handler, error = _build_graph_handler(context=context, _context=_context)
    if error:
        return error
    assert handler is not None

    return await handler.remove_edge(edge_id, source, target)


async def graph_get_current(
    include_details: bool = True,
    format: str = "full",
    validate: bool = False,  # ✨ NEW
    max_nodes: int | None = None,
    max_edges: int | None = None,
    max_output_chars: int | None = None,
    context: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """UTCP: 현재 그래프 조회"""
    handler, error = _build_graph_handler(context=context, _context=_context)
    if error:
        return error
    assert handler is not None

    return await handler.get_graph(
        include_details=include_details,
        format=format,
        validate=validate,
        max_nodes=max_nodes,
        max_edges=max_edges,
        max_output_chars=max_output_chars,
    )


async def graph_set_entry_node(
    node_id: str,
    context: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """UTCP: 진입 노드 설정"""
    handler, error = _build_graph_handler(context=context, _context=_context)
    if error:
        return error
    assert handler is not None

    return await handler.set_entry_node(node_id)


async def graph_check_edge_compatibility(
    source: str,
    target: str,
    context: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    UTCP: 엣지 호환성 체크 (프론트엔드 실시간 피드백용)

    Returns:
        {
            "compatible": bool,
            "warnings": [],
            "errors": [],
            "suggestions": []  # 변환 노드 제안
        }
    """
    handler, error = _build_graph_handler(context=context, _context=_context)
    if error:
        return {"compatible": False, "errors": [error.get("message", "Context required")]}
    assert handler is not None

    return await handler.check_edge_compatibility(source, target)


async def graph_get_node_schema(
    node_id: str,
    context: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    UTCP: 노드의 data_schema 조회

    Returns:
        {
            "node_id": str,
            "node_type": str,
            "schema": {"input": {...}, "output": {...}}
        }
    """
    handler, error = _build_graph_handler(context=context, _context=_context)
    if error:
        return {"error": error.get("message", "Context required")}
    assert handler is not None

    return await handler.get_node_schema(node_id)


async def graph_search(
    query: str | None = None,
    node_type: str | None = None,
    tool_name: str | None = None,
    limit: int = DEFAULT_GRAPH_SEARCH_LIMIT,
    include_edges: bool = True,
    include_config: bool = False,
    context: dict[str, Any] | None = None,
    _context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """UTCP: 그래프에서 노드/엣지 검색"""
    handler, error = _build_graph_handler(context=context, _context=_context)
    if error:
        return error
    assert handler is not None

    return await handler.search_graph(
        query=query,
        node_type=node_type,
        tool_name=tool_name,
        limit=limit,
        include_edges=include_edges,
        include_config=include_config,
    )
