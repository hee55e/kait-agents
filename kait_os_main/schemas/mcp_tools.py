from typing import Any

from pydantic import BaseModel, Field

from kait_os_main.schemas.tool_apps import (
    ToolAppBridgeRequest as MCPAppBridgeRequest,
)
from kait_os_main.schemas.tool_apps import (
    ToolAppBridgeResponse as MCPAppBridgeResponse,
)
from kait_os_main.schemas.tool_apps import (
    ToolAppStateDeleteResponse as MCPAppStateDeleteResponse,
)
from kait_os_main.schemas.tool_apps import (
    ToolAppStateGetResponse as MCPAppStateGetResponse,
)
from kait_os_main.schemas.tool_apps import (
    ToolAppStateRequest as MCPAppStateRequest,
)
from kait_os_main.schemas.tool_apps import (
    ToolAppStateSetRequest as MCPAppStateSetRequest,
)
from kait_os_main.schemas.tool_apps import (
    ToolAppStateSetResponse as MCPAppStateSetResponse,
)


class MCPTestRequest(BaseModel):
    provider: dict[str, Any] = Field(..., description="MCP provider configuration")
    http_method: str = Field("POST", description="HTTP method to use for the test request (GET or POST)")
    payload: dict[str, Any] | None = Field(None, description="Optional JSON payload for POST requests")
    headers: dict[str, str] | None = Field(None, description="Optional HTTP headers for the request")
