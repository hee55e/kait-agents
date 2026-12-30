"""
KAIT SDK - Python SDK for KAIT AI Operating System

This SDK provides a clean, Pythonic interface to interact with the KAIT OS API.

v0.3.2 - Backend execution/viewport/memory/binding/graph-generation resources:
- Added backend-only resource modules for Execution, Viewport, Memory, Binding, Graph Generation
- Client now exposes execution/viewport/memory/binding/graph_generation resource accessors
- Endpoint contract audit script kept as source of truth for sync
"""

__version__ = "0.3.2"

from kait_os_main.kait_sdk.builders import (
    GraphBuilder,
    ProcessorBuilder,
    create_linear_graph,
    create_simple_graph,
)
from kait_os_main.kait_sdk.client import KAITClient, SyncKAITClient
from kait_os_main.kait_sdk.exceptions import (
    AuthenticationError,
    GraphValidationError,
    KAITAPIException,
    KAITSDKException,
    KAITTimeoutError,
    NetworkError,
    TokenExpiredError,
    ValidationError,
)
from kait_os_main.kait_sdk.models import (
    AdminResponse,
    # AIInstance models
    AIInstance,
    AIInstanceCreate,
    AIInstanceUpdate,
    ChatMessage,
    ContextStateResponse,
    # Context Visibility models (v0.2.0)
    ContextVisibilityRequest,
    # Conversation models
    ConversationTurnRequest,
    ConversationTurnResponse,
    DirectoryItem,
    # File Browser models (v0.2.0)
    DirectoryListing,
    # Enums
    EdgeType,
    # Environment Variable models
    EnvVar,
    EnvVarCreate,
    EnvVarUpdate,
    MCPServerConfig,
    # MCP Tools models (v0.2.0)
    MCPTestRequest,
    MCPToolExecuteRequest,
    MemoryHealth,
    MemoryStats,
    MessageRecord,
    # Admin models (v0.2.0)
    OrchestratorStats,
    ParticipantInfo,
    ParticipantType,
    PathValidation,
    # ProcessorUnit models
    ProcessorUnit,
    ProcessorUnitCreate,
    ProcessorUnitUpdate,
    SessionHistoryMessage,
    SessionType,
    # SSE models
    SSEEvent,
    SSEEventType,
    # User Storage models (v0.2.0)
    ToolCreateRequest,
    ToolListResponse,
    # Tool System models (v0.2.0)
    ToolMetadata,
    ToolPreloadResponse,
    ToolUpdateRequest,
    TurnAction,
    # Upload models (v0.2.0)
    UploadResponse,
    # User models
    User,
    UserCreate,
    # World Session models (v0.2.0)
    WorldSession,
    WorldSessionCreate,
    WorldSessionUpdate,
)
__all__ = [
    # Version
    "__version__",
    # Client
    "KAITClient",
    "SyncKAITClient",
    # Builders
    "GraphBuilder",
    "ProcessorBuilder",
    "create_simple_graph",
    "create_linear_graph",
    # Models
    "User",
    "UserCreate",
    "EnvVar",
    "EnvVarCreate",
    "EnvVarUpdate",
    "ProcessorUnit",
    "ProcessorUnitCreate",
    "ProcessorUnitUpdate",
    "AIInstance",
    "AIInstanceCreate",
    "AIInstanceUpdate",
    "ConversationTurnRequest",
    "ConversationTurnResponse",
    "ChatMessage",
    "SSEEvent",
    "SSEEventType",
    "EdgeType",
    # World Session models (v0.2.0)
    "WorldSession",
    "WorldSessionCreate",
    "WorldSessionUpdate",
    "ParticipantInfo",
    "MessageRecord",
    "SessionHistoryMessage",
    "SessionType",
    "ParticipantType",
    "TurnAction",
    # File Browser models (v0.2.0)
    "DirectoryListing",
    "DirectoryItem",
    "PathValidation",
    # Upload models (v0.2.0)
    "UploadResponse",
    # Admin models (v0.2.0)
    "OrchestratorStats",
    "MemoryHealth",
    "AdminResponse",
    # Tool System models (v0.2.0)
    "ToolMetadata",
    "ToolListResponse",
    "ToolPreloadResponse",
    "MemoryStats",
    # Context Visibility models (v0.2.0)
    "ContextVisibilityRequest",
    "ContextStateResponse",
    # MCP Tools models (v0.2.0)
    "MCPTestRequest",
    "MCPServerConfig",
    "MCPToolExecuteRequest",
    # User Storage models (v0.2.0)
    "ToolCreateRequest",
    "ToolUpdateRequest",
    # Exceptions
    "KAITSDKException",
    "KAITAPIException",
    "AuthenticationError",
    "TokenExpiredError",
    "ValidationError",
    "GraphValidationError",
    "NetworkError",
    "KAITTimeoutError",
]
