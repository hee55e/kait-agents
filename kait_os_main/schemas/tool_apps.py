from typing import Any, Literal

from pydantic import BaseModel, Field


ToolAppBridgeMethod = Literal["tools/call", "resources/read"]


class ToolAppBridgeRequest(BaseModel):
    tool_name: str = Field(..., description="Registered tool name that owns the tool_app context")
    method: ToolAppBridgeMethod = Field(..., description="Forwarded app bridge method")
    params: dict[str, Any] = Field(default_factory=dict, description="Forwarded method params")


class ToolAppBridgeResponse(BaseModel):
    result: Any = Field(..., description="Bridge call result payload")


class ToolAppStateRequest(BaseModel):
    tool_name: str = Field(..., min_length=1, max_length=128, description="Registered tool name")
    key: str = Field(..., min_length=1, max_length=128, description="State key within the tool namespace")
    namespace: str | None = Field(
        None,
        min_length=1,
        max_length=128,
        description="Optional logical namespace inside the same tool",
    )


class ToolAppStateSetRequest(ToolAppStateRequest):
    value: Any = Field(..., description="JSON-serializable state value")


class ToolAppStateGetResponse(BaseModel):
    found: bool = Field(..., description="Whether the state entry exists")
    value: Any | None = Field(default=None, description="Persisted value")
    updated_at: str | None = Field(default=None, description="Last update timestamp (UTC ISO-8601)")


class ToolAppStateSetResponse(BaseModel):
    saved: bool = Field(..., description="Whether the state entry was saved")
    updated_at: str = Field(..., description="Update timestamp (UTC ISO-8601)")


class ToolAppStateDeleteResponse(BaseModel):
    deleted: bool = Field(..., description="Whether an existing entry was deleted")
