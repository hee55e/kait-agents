# 파일명: schemas/openai_compat.py
"""
OpenAI API 호환 스키마

OpenAI의 /v1/chat/completions API 형식을 정의합니다.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# ============================================================================
# 요청 스키마 (Request Schemas)
# ============================================================================


class OpenAIChatMessage(BaseModel):
    """
    OpenAI 메시지 형식

    https://platform.openai.com/docs/api-reference/chat/create
    """

    role: Literal["system", "user", "assistant", "tool"]
    content: str | list[dict[str, Any]] | None = None
    name: str | None = None

    # Assistant 메시지의 도구 호출
    tool_calls: list[dict[str, Any]] | None = None

    # Tool 메시지의 경우
    tool_call_id: str | None = None

    model_config = ConfigDict(json_schema_extra={"example": {"role": "user", "content": "Hello, how are you?"}})


class OpenAIFunctionCall(BaseModel):
    """함수 호출 (레거시)"""

    name: str
    arguments: str


class OpenAIToolChoice(BaseModel):
    """도구 선택 옵션"""

    type: Literal["function"]
    function: dict[str, str]


class OpenAIChatRequest(BaseModel):
    """
    OpenAI Chat Completions API 요청 형식

    https://platform.openai.com/docs/api-reference/chat/create
    """

    # 필수 필드
    model: str = Field(..., description="사용할 모델 (KAIT에서는 AI Instance ID 또는 이름)")
    messages: list[OpenAIChatMessage] = Field(..., description="대화 메시지 목록")

    # 선택적 필드
    temperature: float | None = Field(default=0.7, ge=0.0, le=2.0, description="샘플링 온도 (0-2)")
    max_tokens: int | None = Field(default=None, description="생성할 최대 토큰 수")
    stream: bool | None = Field(default=False, description="스트리밍 응답 여부")
    stop: str | list[str] | None = Field(default=None, description="생성 중단 시퀀스")
    n: int | None = Field(default=1, description="생성할 응답 개수")
    presence_penalty: float | None = Field(default=0.0, ge=-2.0, le=2.0, description="존재 페널티")
    frequency_penalty: float | None = Field(default=0.0, ge=-2.0, le=2.0, description="빈도 페널티")
    logit_bias: dict[str, float] | None = Field(default=None, description="토큰 바이어스")
    user: str | None = Field(default=None, description="최종 사용자 식별자")
    metadata: dict[str, Any] | None = Field(
        default=None,
        description="확장 메타데이터 (예: {'kait_session_id': '<uuid>'})",
    )

    # 도구 관련
    tools: list[dict[str, Any]] | None = Field(default=None, description="사용 가능한 도구 목록")
    tool_choice: str | OpenAIToolChoice | None = Field(default=None, description="도구 선택 방식")

    # 레거시 함수 호출
    functions: list[dict[str, Any]] | None = Field(default=None, description="(레거시) 함수 목록")
    function_call: str | dict[str, str] | None = Field(default=None, description="(레거시) 함수 호출 제어")

    # 기타
    top_p: float | None = Field(default=1.0, description="Nucleus 샘플링")
    seed: int | None = Field(default=None, description="시드 값")

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "model": "translator-pro",
                "messages": [
                    {"role": "system", "content": "You are a helpful assistant."},
                    {"role": "user", "content": "Hello!"},
                ],
                "temperature": 0.7,
                "stream": True,
            }
        }
    )


# ============================================================================
# 응답 스키마 (Response Schemas)
# ============================================================================


class OpenAIUsage(BaseModel):
    """토큰 사용량"""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class OpenAIToolCall(BaseModel):
    """도구 호출"""

    id: str
    type: Literal["function"] = "function"
    function: dict[str, Any]


class OpenAIMessage(BaseModel):
    """응답 메시지"""

    role: Literal["assistant"]
    content: str | None = None
    tool_calls: list[OpenAIToolCall] | None = None
    function_call: OpenAIFunctionCall | None = None


class OpenAIChoice(BaseModel):
    """응답 선택지"""

    index: int
    message: OpenAIMessage
    finish_reason: Literal["stop", "length", "tool_calls", "content_filter", "function_call"] | None = None
    logprobs: Any | None = None


class OpenAIChatResponse(BaseModel):
    """
    OpenAI Chat Completions API 응답 형식

    https://platform.openai.com/docs/api-reference/chat/object
    """

    id: str = Field(..., description="고유 응답 ID")
    object: Literal["chat.completion"] = "chat.completion"
    created: int = Field(..., description="생성 시각 (Unix timestamp)")
    model: str = Field(..., description="사용된 모델")
    choices: list[OpenAIChoice] = Field(..., description="응답 목록")
    usage: OpenAIUsage | None = Field(default=None, description="토큰 사용량")
    system_fingerprint: str | None = None


# ============================================================================
# 스트리밍 응답 스키마 (Streaming Response Schemas)
# ============================================================================


class OpenAIDelta(BaseModel):
    """스트리밍 델타"""

    role: Literal["assistant"] | None = None
    content: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    function_call: dict[str, Any] | None = None


class OpenAIStreamChoice(BaseModel):
    """스트리밍 선택지"""

    index: int
    delta: OpenAIDelta
    finish_reason: Literal["stop", "length", "tool_calls", "content_filter", "function_call"] | None = None
    logprobs: Any | None = None


class OpenAIStreamChunk(BaseModel):
    """
    스트리밍 청크

    https://platform.openai.com/docs/api-reference/chat/streaming
    """

    id: str
    object: Literal["chat.completion.chunk"] = "chat.completion.chunk"
    created: int
    model: str
    choices: list[OpenAIStreamChoice]
    system_fingerprint: str | None = None


# ============================================================================
# 모델 목록 스키마 (Model List Schemas)
# ============================================================================


class OpenAIModel(BaseModel):
    """모델 정보"""

    id: str
    object: Literal["model"] = "model"
    created: int
    owned_by: str = "kait"  # 또는 프로젝트명


class OpenAIModelList(BaseModel):
    """모델 목록"""

    object: Literal["list"] = "list"
    data: list[OpenAIModel]


# ============================================================================
# 에러 스키마 (Error Schemas)
# ============================================================================


class OpenAIError(BaseModel):
    """OpenAI 스타일 에러"""

    message: str
    type: str
    param: str | None = None
    code: str | None = None


class OpenAIErrorResponse(BaseModel):
    """에러 응답"""

    error: OpenAIError
