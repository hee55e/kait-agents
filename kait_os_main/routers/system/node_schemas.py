"""
Node Schema API
프론트엔드가 그래프 노드 타입별 설정 UI를 동적으로 생성할 수 있도록 스키마를 제공합니다.
"""

from typing import Any

from fastapi import APIRouter

from kait_os_main.core.orchestration.graph.node_manifest import list_node_manifests, load_node_manifest

router = APIRouter(prefix="/node-schemas")


@router.get("/{node_type}")
async def get_node_schema(node_type: str) -> dict[str, Any]:
    """
    특정 노드 타입의 설정 스키마를 반환합니다.

    **사용 예시:**
    ```javascript
    const schema = await kaitApi.get('/node-schemas/llm');
    // schema.config_options를 순회하며 UI 컴포넌트 생성
    ```

    **응답 예시:**
    ```json
    {
      "node_type": "llm",
      "display_name": "LLM Node",
      "config_options": [
        {
          "key": "enable_tool_recursion",
          "type": "boolean",
          "label": "도구 재귀 활성화",
          "default": true
        }
      ],
      "expression_guide": {...}
    }
    ```
    """
    manifest = load_node_manifest(node_type)

    if manifest is None:
        return {
            "node_type": node_type,
            "display_name": f"{node_type.upper()} Node",
            "config_options": [],
            "note": "This node type does not have a schema manifest yet.",
        }

    return manifest


@router.get("/")
async def list_node_schemas() -> dict[str, Any]:
    """
    사용 가능한 모든 노드 타입 스키마 목록을 반환합니다.

    **응답 예시:**
    ```json
    {
      "node_types": [
        {
          "node_type": "llm",
          "display_name": "LLM Node",
          "icon": "bot",
          "color": "#8B5CF6"
        },
        {
          "node_type": "tool",
          "display_name": "Tool Node",
          "icon": "wrench",
          "color": "#10B981"
        }
      ]
    }
    ```
    """
    result = []

    manifests = list_node_manifests()
    if not manifests:
        return {"node_types": []}

    for manifest in manifests.values():
        result.append(
            {
                "node_type": manifest.get("node_type"),
                "display_name": manifest.get("display_name"),
                "description": manifest.get("description", ""),
                "icon": manifest.get("icon", "cpu"),
                "color": manifest.get("color", "#888888"),
            }
        )

    return {"node_types": result}
