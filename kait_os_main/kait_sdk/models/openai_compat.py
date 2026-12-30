"""
OpenAI Compatibility Models

Models for OpenAI API compatibility layer matching backend schemas.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

# ============================================================================
# Request Schemas
# ============================================================================


class OpenAIChatMessage(BaseModel):
    """OpenAI message format."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str | list[dict[str, Any]] | None = None
    name: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None


class OpenAIFunctionCall(BaseModel):
    """Function call (deprecated)."""

    name: str
    arguments: str


class OpenAIToolChoice(BaseModel):
    """Tool choice option."""

    type: Literal["function"]
    function: dict[str, str]


class OpenAIChatRequest(BaseModel):
    """
    OpenAI Chat Completions API request format.

    Compatible with: https://platform.openai.com/docs/api-reference/chat/create
    """

    # Required
    model: str = Field(..., description="Model to use (AI Instance ID or name in KAIT)")
    messages: list[OpenAIChatMessage] = Field(..., description="Conversation messages")

    # Optional
    temperature: float | None = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: int | None = None
    stream: bool | None = False
    stop: str | list[str] | None = None
    n: int | None = 1
    presence_penalty: float | None = Field(default=0.0, ge=-2.0, le=2.0)
    frequency_penalty: float | None = Field(default=0.0, ge=-2.0, le=2.0)
    logit_bias: dict[str, float] | None = None
    user: str | None = None
    metadata: dict[str, Any] | None = None

    # Tools
    tools: list[dict[str, Any]] | None = None
    tool_choice: str | OpenAIToolChoice | None = None

    # Legacy functions
    functions: list[dict[str, Any]] | None = None
    function_call: str | dict[str, str] | None = None

    # Other
    top_p: float | None = 1.0
    seed: int | None = None


# ============================================================================
# Response Schemas
# ============================================================================


class OpenAIUsage(BaseModel):
    """Token usage statistics."""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class OpenAIToolCall(BaseModel):
    """Tool call in response."""

    id: str
    type: Literal["function"] = "function"
    function: dict[str, Any]


class OpenAIMessage(BaseModel):
    """Response message."""

    role: Literal["assistant"]
    content: str | None = None
    tool_calls: list[OpenAIToolCall] | None = None
    function_call: OpenAIFunctionCall | None = None


class OpenAIChoice(BaseModel):
    """Response choice."""

    index: int
    message: OpenAIMessage
    finish_reason: Literal["stop", "length", "tool_calls", "content_filter", "function_call"] | None = None
    logprobs: Any | None = None


class OpenAIChatResponse(BaseModel):
    """
    OpenAI Chat Completions API response format.

    Compatible with: https://platform.openai.com/docs/api-reference/chat/object
    """

    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: str
    choices: list[OpenAIChoice]
    usage: OpenAIUsage | None = None
    system_fingerprint: str | None = None


# ============================================================================
# Streaming Response Schemas
# ============================================================================


class OpenAIDelta(BaseModel):
    """Streaming delta."""

    role: Literal["assistant"] | None = None
    content: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    function_call: dict[str, Any] | None = None


class OpenAIStreamChoice(BaseModel):
    """Streaming choice."""

    index: int
    delta: OpenAIDelta
    finish_reason: Literal["stop", "length", "tool_calls", "content_filter", "function_call"] | None = None
    logprobs: Any | None = None


class OpenAIStreamChunk(BaseModel):
    """
    Streaming chunk.

    Compatible with: https://platform.openai.com/docs/api-reference/chat/streaming
    """

    id: str
    object: Literal["chat.completion.chunk"] = "chat.completion.chunk"
    created: int
    model: str
    choices: list[OpenAIStreamChoice]
    system_fingerprint: str | None = None


# ============================================================================
# Model List Schemas
# ============================================================================


class OpenAIModel(BaseModel):
    """Model information."""

    id: str
    object: Literal["model"] = "model"
    created: int
    owned_by: str = "kait"


class OpenAIModelList(BaseModel):
    """Model list response."""

    object: Literal["list"] = "list"
    data: list[OpenAIModel]


# ============================================================================
# Error Schemas
# ============================================================================


class OpenAIError(BaseModel):
    """OpenAI-style error."""

    message: str
    type: str
    param: str | None = None
    code: str | None = None


class OpenAIErrorResponse(BaseModel):
    """Error response."""

    error: OpenAIError
