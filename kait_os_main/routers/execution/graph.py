"""
Graph Router - 그래프 메타데이터 API

이 라우터는 그래프 구성 요소(엣지 타입, 노드 타입 등)의 메타데이터를 제공합니다.
kait_studio의 그래프 에디터가 manifest 기반으로 동적으로 UI를 구성할 수 있게 합니다.

Endpoints:
    GET  /edge-types       → 등록된 모든 엣지 타입 정보
    GET  /edge-types/{type}→ 특정 엣지 타입 상세 정보
    GET  /node-types       → 등록된 모든 노드 타입 정보 (향후)
"""

import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from kait_os_main.core.common.enums import EdgeType

logger = logging.getLogger(__name__)
router = APIRouter()


# ============================================================================
# Response Models
# ============================================================================


class EdgeFieldSchema(BaseModel):
    """엣지 필드 스키마"""

    name: str
    type: str
    description: str | None = None
    required: bool = False
    default: Any | None = None
    enum: list[str] | None = None


class EdgeTypeInfo(BaseModel):
    """엣지 타입 정보"""

    type_name: str = Field(..., description="엣지 타입 식별자")
    display_name: str = Field(..., description="UI 표시용 이름")
    description: str = Field("", description="엣지 타입 설명")
    icon: str | None = Field(None, description="아이콘 이름")
    color: str | None = Field(None, description="테마 색상")
    category: str = Field("general", description="분류 (control_flow, data_flow, error_handling)")

    # 타겟 선택 모드
    target_mode: str = Field("single", description="single, multiple, conditional, multiple_inbound")
    max_targets: int | None = Field(None, description="multiple일 때 최대 타겟 수")

    # 엣지 방향 (inbound = 선택한 노드들이 나에게 들어옴, outbound = 내가 선택한 노드로 나감)
    direction: str | None = Field(None, description="outbound (default) or inbound (await pattern)")

    # 설정 필드 스키마
    config_fields: list[EdgeFieldSchema] = Field(default_factory=list, description="타입별 설정 필드")

    # 메타데이터
    manifest_path: str | None = Field(None, description="manifest 파일 경로")


class EdgeTypesResponse(BaseModel):
    """엣지 타입 목록 응답"""

    edge_types: list[EdgeTypeInfo]
    count: int


# ============================================================================
# Helper Functions
# ============================================================================


def _extract_target_mode(manifest: dict[str, Any]) -> tuple[str, int | None]:
    """manifest에서 타겟 선택 모드 추출"""
    type_name = manifest.get("type_name", "").lower()

    # manifest에 명시된 target_mode가 있으면 우선 사용
    if "target_mode" in manifest:
        mode = manifest["target_mode"]
        max_targets = manifest.get("max_targets")
        return mode, max_targets

    # 타입별 기본 타겟 모드 (폴백)
    if type_name in (EdgeType.LINEAR, EdgeType.ERROR, EdgeType.INTERRUPT):
        return "single", 1
    elif type_name == EdgeType.AWAIT:
        return "multiple_inbound", None  # 여러 소스를 기다림
    elif type_name == EdgeType.PARALLEL:
        return "multiple", None  # 무제한
    elif type_name in (EdgeType.CONDITIONAL, EdgeType.SELECTIVE, EdgeType.ROUTING):
        return "conditional", None  # 조건별 타겟
    elif type_name == EdgeType.CYCLIC:
        return "single", 1  # 루프 타겟 + exit 노드

    return "single", 1


def _extract_config_fields(manifest: dict[str, Any]) -> list[EdgeFieldSchema]:
    """Project execution-owned fields/defaults and manifest choices into editor metadata."""
    from kait_os_main.core.orchestration.graph.edges.field_spec import EdgeFieldSpec

    type_name = manifest.get("type_name", "").lower()
    spec = EdgeFieldSpec.get(type_name)
    if spec is None:
        return []

    # Preserve public editor spellings; aliases and defaults remain execution-owned.
    public_names = {
        "selective": {"targets": "routes", "mode": "selection_mode"},
        "cyclic": {"strategy": "cycle_strategy", "exit_node": "exit_node_id"},
        "parallel": {"merge_node": "merge_node_id"},
    }.get(type_name, {})
    properties = manifest.get("ui_config", {}).get("properties_schema", {})
    field_types = {str: "string", int: "integer", float: "number", bool: "boolean", list: "array", dict: "object"}
    fields = []
    for name, definition in spec.fields.items():
        # Connection handles own structural destinations; they are not config controls.
        if name in {"metadata", "target"} or (type_name == EdgeType.AWAIT and name == "targets"):
            continue
        public_name = public_names.get(name, definition.aliases[0])
        if name == "timeout":
            public_name = "timeout_seconds"
        schema = next((properties[alias] for alias in definition.aliases if alias in properties), {})
        choices = schema.get("enum")
        field_type = (
            "number" if isinstance(definition.python_type, tuple)
            else field_types.get(definition.python_type, "string")
        )
        fields.append(EdgeFieldSchema(
            name=public_name,
            type=field_type,
            description=", ".join(choices) if choices else definition.description,
            required=name in spec.required_fields,
            default=definition.default,
            enum=choices,
        ))
    return fields


def _manifest_to_edge_type_info(type_name: str, manifest: dict[str, Any]) -> EdgeTypeInfo:
    """manifest를 EdgeTypeInfo로 변환"""
    target_mode, max_targets = _extract_target_mode(manifest)
    config_fields = _extract_config_fields(manifest)

    # UI 설정 (manifest에서 읽기)
    ui_config = manifest.get("ui_config", {})

    # UI 표시용 이름 (manifest 우선)
    display_name = manifest.get("display_name") or type_name.replace("_", " ").title()

    # 카테고리 분류 (manifest 우선, 폴백은 type_name 기반)
    category = manifest.get("category")
    if not category:
        if type_name in (EdgeType.ERROR, EdgeType.INTERRUPT):
            category = "error_handling"
        elif type_name in (EdgeType.CONDITIONAL, EdgeType.SELECTIVE, EdgeType.ROUTING, EdgeType.CYCLIC):
            category = "control_flow"
        elif type_name in (EdgeType.PARALLEL, EdgeType.AWAIT):
            category = "data_flow"
        else:
            category = "general"

    # 색상 - manifest의 ui_config.color 우선
    color_fallback = {
        EdgeType.LINEAR: "#6366f1",  # indigo
        EdgeType.PARALLEL: "#8b5cf6",  # violet
        EdgeType.CONDITIONAL: "#f59e0b",  # amber
        EdgeType.SELECTIVE: "#f97316",  # orange
        EdgeType.ROUTING: "#ef4444",  # red
        EdgeType.CYCLIC: "#10b981",  # emerald
        EdgeType.ERROR: "#dc2626",  # red-600
        EdgeType.INTERRUPT: "#0ea5e9",  # sky
        EdgeType.AWAIT: "#14b8a6",  # teal
    }
    color = ui_config.get("color") or color_fallback.get(type_name)

    # 아이콘 - manifest 루트 → ui_config → 폴백 순
    icon_fallback = {
        EdgeType.LINEAR: "arrow-right",
        EdgeType.PARALLEL: "git-branch",
        EdgeType.CONDITIONAL: "git-merge",
        EdgeType.SELECTIVE: "filter",
        EdgeType.ROUTING: "shuffle",
        EdgeType.CYCLIC: "refresh-cw",
        EdgeType.ERROR: "alert-triangle",
        EdgeType.INTERRUPT: "pause-circle",
        EdgeType.AWAIT: "clock",
    }
    icon = manifest.get("icon") or ui_config.get("icon") or icon_fallback.get(type_name)

    # target_mode 재정의 (ui_config에서 힌트 읽기)
    if ui_config.get("allow_multiple_targets"):
        target_mode = "multiple"

    # direction 추출 (manifest 또는 ui_config에서)
    direction = manifest.get("direction") or ui_config.get("direction")
    # await 타입의 경우 기본 inbound
    if not direction and type_name == EdgeType.AWAIT:
        direction = "inbound"

    return EdgeTypeInfo(
        type_name=type_name,
        display_name=display_name,
        description=manifest.get("description", ""),
        icon=icon,
        color=color,
        category=category,
        target_mode=target_mode,
        max_targets=max_targets,
        direction=direction,
        config_fields=config_fields,
        manifest_path=manifest.get("_manifest_path"),
    )


# ============================================================================
# Endpoints
# ============================================================================


@router.get("/edge-types", response_model=EdgeTypesResponse)
async def get_edge_types():
    """
    등록된 모든 엣지 타입 정보 반환

    kait_studio의 엣지 생성 UI가 이 정보를 사용하여
    동적으로 엣지 타입 선택기를 렌더링합니다.
    """
    from kait_os_main.core.orchestration.graph.edges.registry import EdgeRegistry

    try:
        registry = EdgeRegistry.get_instance()
        edge_types = []

        for type_name in registry.list_types():
            manifest = registry.get_manifest(type_name)
            if manifest:
                edge_type_info = _manifest_to_edge_type_info(type_name, manifest)
                edge_types.append(edge_type_info)

        # 카테고리, 이름 순 정렬
        edge_types.sort(key=lambda x: (x.category, x.type_name))

        return EdgeTypesResponse(edge_types=edge_types, count=len(edge_types))

    except Exception as e:
        logger.error(f"Failed to get edge types: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to load edge types: {str(e)}")


@router.get("/edge-types/{type_name}", response_model=EdgeTypeInfo)
async def get_edge_type(type_name: str):
    """
    특정 엣지 타입의 상세 정보 반환
    """
    from kait_os_main.core.orchestration.graph.edges.registry import EdgeRegistry

    try:
        registry = EdgeRegistry.get_instance()
        manifest = registry.get_manifest(type_name)

        if not manifest:
            raise HTTPException(status_code=404, detail=f"Edge type '{type_name}' not found")

        return _manifest_to_edge_type_info(type_name, manifest)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get edge type '{type_name}': {e}")
        raise HTTPException(status_code=500, detail=f"Failed to load edge type: {str(e)}")
