# 파일명: schemas/ai_creator.py
"""
AI Creator Schemas

Phase 6: Natural Language Interface
자연어로 AI Instance를 생성하는 API의 요청/응답 모델
"""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

# ============================================================================
# Intent Parsing
# ============================================================================


class ParsedIntent(BaseModel):
    """파싱된 의도"""

    action: Literal["create_ai", "modify_ai", "query_ai"]
    domain: str = Field(..., description="AI 도메인 (예: customer_support, sales, automation)")
    capabilities: list[str] = Field(default_factory=list, description="요구 기능 목록")
    constraints: dict[str, Any] = Field(default_factory=dict, description="제약 조건")
    keywords: list[str] = Field(default_factory=list, description="키워드 목록")


# ============================================================================
# Template Recommendation
# ============================================================================


class TemplateInfo(BaseModel):
    """템플릿 정보"""

    template_id: UUID
    name: str
    category: str
    similarity_score: float = Field(..., ge=0.0, le=1.0)
    quality_score: float = Field(..., ge=0.0, le=1.0)
    usage_count: int = Field(default=0)
    description: str | None = None


class TemplateRecommendations(BaseModel):
    """템플릿 추천 결과"""

    templates: list[TemplateInfo]
    recommendation: Literal["template_based", "generate_new"]
    reason: str | None = None


# ============================================================================
# Graph Synthesis
# ============================================================================


class SynthesizedGraph(BaseModel):
    """합성된 그래프"""

    cognitive_pipeline: dict[str, Any]
    processor_units: list[dict[str, Any]] = Field(default_factory=list)
    predicted_quality: float = Field(..., ge=0.0, le=1.0)
    source: str = Field(..., description="생성 출처 (template:uuid 또는 generated)")


# ============================================================================
# AI Instance Creation
# ============================================================================


class CreateOptions(BaseModel):
    """AI 생성 옵션"""

    preferred_model: str | None = Field("gpt-4o", description="선호 LLM 모델")
    preferred_provider: str | None = Field("openai", description="선호 LLM 프로바이더")
    max_nodes: int | None = Field(10, ge=1, le=50, description="최대 노드 수")
    enable_tools: list[str] | None = Field(None, description="활성화할 도구 목록")
    min_quality_threshold: float | None = Field(0.6, ge=0.0, le=1.0, description="최소 품질 임계값")


class CreateAIRequest(BaseModel):
    """AI 생성 요청"""

    message: str = Field(..., min_length=5, description="자연어 AI 생성 요청")
    options: CreateOptions | None = None

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "message": "고객 문의에 응대하고, FAQ면 자동응답하고, 복잡한 건 상담원에게 전달하는 AI 만들어줘",
                "options": {"preferred_model": "gpt-4o", "max_nodes": 5},
            }
        }
    )


class GraphSummary(BaseModel):
    """그래프 요약"""

    total_nodes: int
    total_edges: int
    node_types: dict[str, int] = Field(default_factory=dict, description="노드 타입별 개수")
    edge_types: dict[str, int] = Field(default_factory=dict, description="엣지 타입별 개수")
    entry_node: str
    complexity: Literal["simple", "moderate", "complex"]


class CreateAIResponse(BaseModel):
    """AI 생성 응답"""

    ai_instance_id: UUID
    name: str
    status: str
    predicted_quality: float = Field(..., ge=0.0, le=1.0)
    graph_summary: GraphSummary
    test_url: str
    source: str = Field(..., description="생성 출처 (template:uuid 또는 generated)")

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "ai_instance_id": "123e4567-e89b-12d3-a456-426614174000",
                "name": "Customer Support AI",
                "status": "ready",
                "predicted_quality": 0.82,
                "graph_summary": {
                    "total_nodes": 3,
                    "total_edges": 2,
                    "node_types": {"llm_node": 2, "tool_node": 1},
                    "edge_types": {"conditional": 2},
                    "entry_node": "classifier",
                    "complexity": "moderate",
                },
                "test_url": "/api/v1/conversation/execute",
                "source": "template:uuid-123",
            }
        }
    )


# ============================================================================
# Conversational Creation
# ============================================================================


class ChatRequest(BaseModel):
    """대화형 AI 생성 요청"""

    session_id: UUID | None = None
    message: str = Field(..., min_length=1)

    model_config = ConfigDict(json_schema_extra={"example": {"message": "AI 만들어줘"}})


class ChatResponse(BaseModel):
    """대화형 AI 생성 응답"""

    session_id: UUID
    message: str
    is_complete: bool
    ai_instance: CreateAIResponse | None = None
    suggestions: list[str] | None = Field(None, description="다음 단계 제안")
    next_question: str | None = Field(None, description="다음 질문")

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "session_id": "uuid-123",
                "message": "어떤 종류의 AI를 원하시나요? (예: 고객 응대, 데이터 분석, 자동화)",
                "is_complete": False,
                "suggestions": ["고객 응대", "데이터 분석", "자동화"],
                "next_question": "어떤 종류의 AI를 원하시나요?",
            }
        }
    )


# ============================================================================
# Creation Status
# ============================================================================


class CreationStatus(BaseModel):
    """AI 생성 진행 상태"""

    stage: Literal[
        "parsing_intent", "searching_templates", "synthesizing_graph", "creating_instance", "completed", "failed"
    ]
    progress: float = Field(..., ge=0.0, le=1.0)
    current_step: str
    message: str
    error: str | None = None


class CreationStatusResponse(BaseModel):
    """AI 생성 상태 응답"""

    creation_id: UUID
    status: CreationStatus
    result: CreateAIResponse | None = None
