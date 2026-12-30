# kait_sdk/models/connector_auth.py
# Connector OAuth authentication schemas


from pydantic import AnyHttpUrl, BaseModel, Field


class OAuthStartResponse(BaseModel):
    """OAuth flow start response"""

    authorization_url: str = Field(..., description="URL to redirect user for authorization")
    state: str = Field(..., description="OAuth state parameter for CSRF protection")


class DynamicAuthRequest(BaseModel):
    """Request to start dynamic connector authentication"""

    display_name: str = Field(..., description="Display name for the connector")
    mcp_server_url: AnyHttpUrl = Field(..., description="MCP server URL")
    description: str | None = Field(None, description="Connector description")


class DynamicAuthResponse(BaseModel):
    """Dynamic authentication response"""

    authorization_url: str = Field(..., description="Authorization URL")
    state: str = Field(..., description="OAuth state parameter")


class DynamicCallbackRequest(BaseModel):
    """Dynamic callback POST request"""

    code: str = Field(..., description="Authorization code from OAuth provider")
    state: str = Field(..., description="OAuth state parameter")


class ConnectorAuthStatus(BaseModel):
    """Connector authentication status"""

    connector_id: str
    is_authenticated: bool
    user_id: str | None = None
    display_name: str | None = None
    auth_type: str | None = None  # "oauth2", "bearer", "api_key"
    created_at: str | None = None
    expires_at: str | None = None
