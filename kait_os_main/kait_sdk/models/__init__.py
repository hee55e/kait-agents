"""
KAIT SDK Models

All models re-exported for backward compatibility.
Old imports still work: `from kait_os_main.kait_sdk.models import User, ProcessorUnit, ...`
"""

# ===== Enums =====
# ===== Admin =====
from .admin import (
    AdminResponse,
    MemoryHealth,
    MemoryStats,
    OrchestratorCacheInfo,
    OrchestratorStats,
    ProcessMemoryInfo,
    PythonInfo,
    SystemMemoryInfo,
)

# ===== AI Instance =====
from .ai_instance import (
    AIInstance,
    AIInstanceCreate,
    AIInstanceUpdate,
)

# ===== Conversation =====
from .conversation import (
    Attachment,
    ChatMessage,
    ChatMessageUpdate,
    ChatSession,
    ChatSessionListItem,
    ChatSessionListResponse,
    ChatSessionUpdate,
    ConversationTokenPreviewRequest,
    ConversationTokenPreviewResponse,
    ConversationTurnRequest,
    ConversationTurnResponse,
    ManualSessionCompactionRequest,
    SaveInterruptedMessageRequest,
    SessionCompactionResponse,
    VoiceObservationFields,
    VoiceObservationRequest,
    VoiceObservationResponse,
    VoicePlaybackAckRequest,
    VoicePlaybackAckResponse,
)

# ===== Corpus =====
from .corpus import (
    NeuralImprint,
    NeuralImprintCreate,
    NeuralImprintUpdate,
)
from .enums import (
    EdgeType,
    ParticipantType,
    SessionType,
    SSEEventType,
    TurnAction,
)

# ===== Event Schemas =====
from .event_schemas import (
    AIAttachmentEventData,
    DeltaEventData,
    ErrorEventData,
    EventData,
    FinalChunkEventData,
    IntermediateTokenEventData,
    PipelineCompleteEventData,
    PipelineStartEventData,
    ProcessorCompleteEventData,
    ProcessorErrorEventData,
    ProcessorOutputEventData,
    ProcessorStartEventData,
    ReasoningEndEventData,
    ReasoningStartEventData,
    SessionInitializedEventData,
    ThinkingEventData,
    ToolCallEventData,
    ToolDelegationEventData,
    ToolResultEventData,
)

# ===== Events =====
from .events import (
    SSEEvent,
)

# ===== File Browser =====
from .file_browser import (
    DirectoryItem,
    DirectoryListing,
    PathValidation,
)

# ===== Filters =====
from .filters import (
    ContextFilter,
    ContextFilterCreate,
    ContextFilterUpdate,
)

# ===== OpenAI Compatibility =====
from .openai_compat import (
    OpenAIChatMessage,
    OpenAIChatRequest,
    OpenAIChatResponse,
    OpenAIChoice,
    OpenAIDelta,
    OpenAIError,
    OpenAIErrorResponse,
    OpenAIFunctionCall,
    OpenAIMessage,
    OpenAIModel,
    OpenAIModelList,
    OpenAIStreamChoice,
    OpenAIStreamChunk,
    OpenAIToolCall,
    OpenAIToolChoice,
    OpenAIUsage,
)

# ===== Context Visibility =====
from .pipeline import (
    AIInstanceContextState,
    ContextAlertEvent,
    ContextStateResponse,
    ContextVisibilityRequest,
    ContextVisibilityResponse,
    ProcessorContextState,
    ProcessorTokenUpdate,
    TokenMetrics,
)

# ===== Execution =====
from .execution import (
    CancelExecutionResponse,
    ExecutionListItem,
    ExecutionListResponse,
    ExecutionProgressUpdate,
    ExecutionResultResponse,
    ExecutionStartRequest,
    ExecutionStartResponse,
    ExecutionStatusResponse,
)

# ===== Memory =====
from .memory import (
    CorpusSearchRequest,
    CorpusSearchResult,
    FailureSummary,
    GraphQualityStats,
    GraphSearchRequest,
    GraphSearchResult,
    MemorySystemStatus,
    ProcessorSearchRequest,
    ProcessorSearchResult,
    RecommendRequest,
    RecommendResult,
    SessionSearchRequest,
    SessionSearchResult,
    UnifiedSearchFilters,
    UnifiedSearchMeta,
    UnifiedSearchRequest,
    UnifiedSearchResponse,
)

# ===== Binding =====
from .binding import (
    BindingFillRequest,
    BindingFillResponse,
)

# ===== Graph Generation =====
from .graph_generation import (
    GenerateGraphRequest,
    GenerateGraphResponse,
    RelayoutRequest,
    RelayoutResponse,
    ValidateGraphRequest,
    ValidateGraphResponse,
    ValidationIssueResponse,
)

# ===== Viewport =====
from .viewport import (
    SessionActionRequest,
    SessionActionResponse,
    SessionCreateRequest,
    SessionCreateResponse,
    SessionInfoResponse,
    SessionListResponse,
    RuntimeOrphanSummary,
    ShellCommandSummary,
    SlotInfoResponse,
    SlotListResponse,
    TerminalSessionListResponse,
    TerminalSessionSummary,
)

# ===== Processor =====
from .processor import (
    PerceptionConfig,
    ProcessorTypeMetadata,
    ProcessorUnit,
    ProcessorUnitCreate,
    ProcessorUnitUpdate,
)

# ===== Providers =====
from .providers import (
    ProviderConfigOption,
    ProviderModelInfo,
    ProviderNativeTool,
    ProviderSchema,
)

# ===== Tools =====
from .tools import (
    ConnectorAuthCapability,
    ConnectorAuthMode,
    ConnectorAvailability,
    ConnectorCreateRequest,
    ConnectorCreateResponse,
    ConnectorDetail,
    ConnectorListResponse,
    ConnectorProviderHealth,
    ConnectorReadiness,
    ConnectorSummary,
    ConnectorToolsResponse,
    ConnectorToolSummary,
    ConnectorUpdateRequest,
    MCPServerConfig,
    MCPTestRequest,
    MCPToolExecuteRequest,
    OAuthStartResponse,
    ToolCreateRequest,
    ToolListResponse,
    ToolMetadata,
    ToolPreloadResponse,
    ToolUpdateRequest,
    UserTool,
    UserToolCreate,
    UserToolList,
    UserToolTest,
    UserToolTestResult,
    UserToolUpdate,
    UserToolValidation,
)

# ===== UCF (Universal Content Format) =====
from .ucf import (
    AudioContentPart,
    ContentPart,
    ImageBase64ContentPart,
    ImageURLContentPart,
    TextContentPart,
    ToolResultContentPart,
    ToolUseContentPart,
    UniversalContent,
    VideoContentPart,
    audio_part,
    extract_text,
    image_base64_part,
    image_url_part,
    is_multimodal,
    text_part,
    to_content_parts,
    video_part,
)

# ===== Upload =====
from .upload import (
    UploadResponse,
)

# ===== User & Auth =====
from .user import (
    APIKey,
    APIKeyCreate,
    APIKeyCreateResponse,
    APIKeyUpdate,
    EnvVar,
    EnvVarBatchCreate,
    EnvVarBatchRequest,
    EnvVarBatchResponse,
    EnvVarCreate,
    EnvVarUpdate,
    Token,
    User,
    UserCreate,
)

# ===== User Executor Config =====
from .user_executor_config import (
    AttachmentSchema,
    AttachmentSchemaField,
    DefaultConfigValues,
    UserExecutorConfig,
    UserExecutorConfigBase,
    UserExecutorConfigCreate,
    UserExecutorConfigUpdate,
)


# ===== Voice =====
from .voice import (
    VoiceInputRequest,
    VoiceStreamStart,
    VoiceStreamStartResponse,
    VoiceTTSRequest,
)

# ===== World Session =====
from .world_session import (
    MessageRecord,
    ParticipantAdd,
    ParticipantInfo,
    SessionHistoryMessage,
    WorldSession,
    WorldSessionCreate,
    WorldSessionUpdate,
)

__all__ = [
    # Enums
    "EdgeType",
    "SSEEventType",
    "SessionType",
    "ParticipantType",
    "TurnAction",
    # User & Auth
    "User",
    "UserCreate",
    "APIKey",
    "APIKeyCreate",
    "APIKeyUpdate",
    "APIKeyCreateResponse",
    "EnvVar",
    "EnvVarCreate",
    "EnvVarUpdate",
    "EnvVarBatchCreate",
    "EnvVarBatchRequest",
    "EnvVarBatchResponse",
    "Token",
    # Processor
    "PerceptionConfig",
    "ProcessorUnitCreate",
    "ProcessorUnit",
    "ProcessorUnitUpdate",
    "ProcessorTypeMetadata",
    # AI Instance
    "AIInstanceCreate",
    "AIInstance",
    "AIInstanceUpdate",
    # Conversation
    "Attachment",
    "ConversationTokenPreviewRequest",
    "ConversationTokenPreviewResponse",
    "ConversationTurnRequest",
    "ConversationTurnResponse",
    "ChatMessage",
    "ChatMessageUpdate",
    "SaveInterruptedMessageRequest",
    "ChatSession",
    "ChatSessionListItem",
    "ChatSessionListResponse",
    "ChatSessionUpdate",
    "VoiceObservationFields",
    "VoiceObservationRequest",
    "VoiceObservationResponse",
    # Events
    "SSEEvent",
    # Event Schemas
    "ToolCallEventData",
    "ToolResultEventData",
    "ToolDelegationEventData",
    "ThinkingEventData",
    "ReasoningStartEventData",
    "ReasoningEndEventData",
    "PipelineStartEventData",
    "PipelineCompleteEventData",
    "ProcessorStartEventData",
    "ProcessorOutputEventData",
    "ProcessorCompleteEventData",
    "ProcessorErrorEventData",
    "IntermediateTokenEventData",
    "FinalChunkEventData",
    "DeltaEventData",
    "SessionInitializedEventData",
    "ErrorEventData",
    "AIAttachmentEventData",
    "EventData",
    # UCF (Universal Content Format)
    "UniversalContent",
    "ContentPart",
    "TextContentPart",
    "ImageURLContentPart",
    "ImageBase64ContentPart",
    "AudioContentPart",
    "VideoContentPart",
    "ToolUseContentPart",
    "ToolResultContentPart",
    "text_part",
    "image_url_part",
    "image_base64_part",
    "audio_part",
    "video_part",
    "extract_text",
    "to_content_parts",
    "is_multimodal",
    # World Session
    "WorldSessionCreate",
    "WorldSessionUpdate",
    "ParticipantInfo",
    "WorldSession",
    "ParticipantAdd",
    "MessageRecord",
    "SessionHistoryMessage",
    # Context Visibility
    "TokenMetrics",
    "ProcessorContextState",
    "AIInstanceContextState",
    "ContextVisibilityRequest",
    "ContextVisibilityResponse",
    "ContextStateResponse",
    "ProcessorTokenUpdate",
    "ContextAlertEvent",
    # Execution
    "ExecutionStartRequest",
    "ExecutionStartResponse",
    "ExecutionStatusResponse",
    "ExecutionResultResponse",
    "ExecutionListItem",
    "ExecutionListResponse",
    "CancelExecutionResponse",
    "ExecutionProgressUpdate",
    # Memory
    "GraphSearchRequest",
    "GraphSearchResult",
    "ProcessorSearchRequest",
    "ProcessorSearchResult",
    "CorpusSearchRequest",
    "CorpusSearchResult",
    "SessionSearchRequest",
    "SessionSearchResult",
    "UnifiedSearchFilters",
    "UnifiedSearchRequest",
    "UnifiedSearchResponse",
    "UnifiedSearchMeta",
    "GraphQualityStats",
    "MemorySystemStatus",
    "FailureSummary",
    "RecommendRequest",
    "RecommendResult",
    # Binding
    "BindingFillRequest",
    "BindingFillResponse",
    # Graph Generation
    "GenerateGraphRequest",
    "GenerateGraphResponse",
    "ValidateGraphRequest",
    "ValidateGraphResponse",
    "ValidationIssueResponse",
    "RelayoutRequest",
    "RelayoutResponse",
    # Viewport
    "SlotInfoResponse",
    "SlotListResponse",
    "SessionCreateRequest",
    "SessionCreateResponse",
    "SessionInfoResponse",
    "SessionListResponse",
    "SessionActionRequest",
    "SessionActionResponse",
    "TerminalSessionSummary",
    "RuntimeOrphanSummary",
    "ShellCommandSummary",
    "TerminalSessionListResponse",
    # Voice
    "VoiceInputRequest",
    "VoiceTTSRequest",
    "VoiceStreamStart",
    "VoiceStreamStartResponse",
    # Tools
    "UserToolCreate",
    "UserToolUpdate",
    "UserTool",
    "UserToolList",
    "UserToolValidation",
    "UserToolTest",
    "UserToolTestResult",
    "ConnectorAuthMode",
    "ConnectorAuthCapability",
    "ConnectorAvailability",
    "ConnectorReadiness",
    "ConnectorProviderHealth",
    "ConnectorSummary",
    "ConnectorListResponse",
    "ConnectorDetail",
    "ConnectorCreateRequest",
    "ConnectorUpdateRequest",
    "ConnectorCreateResponse",
    "OAuthStartResponse",
    "ConnectorToolSummary",
    "ConnectorToolsResponse",
    "MCPTestRequest",
    "MCPServerConfig",
    "MCPToolExecuteRequest",
    "ToolMetadata",
    "ToolListResponse",
    "ToolPreloadResponse",
    "ToolCreateRequest",
    "ToolUpdateRequest",
    # Corpus
    "NeuralImprintCreate",
    "NeuralImprintUpdate",
    "NeuralImprint",
    # Filters
    "ContextFilterCreate",
    "ContextFilterUpdate",
    "ContextFilter",
    # File Browser
    "DirectoryItem",
    "DirectoryListing",
    "PathValidation",
    # Upload
    "UploadResponse",
    # Admin
    "OrchestratorStats",
    "ProcessMemoryInfo",
    "SystemMemoryInfo",
    "OrchestratorCacheInfo",
    "PythonInfo",
    "MemoryHealth",
    "MemoryStats",
    "AdminResponse",
    # Providers
    "ProviderConfigOption",
    "ProviderNativeTool",
    "ProviderModelInfo",
    "ProviderSchema",
    # User Executor Config
    "UserExecutorConfigBase",
    "UserExecutorConfigCreate",
    "UserExecutorConfigUpdate",
    "UserExecutorConfig",
    "DefaultConfigValues",
    "AttachmentSchemaField",
    "AttachmentSchema",
    # OpenAI Compatibility
    "OpenAIChatMessage",
    "OpenAIFunctionCall",
    "OpenAIToolChoice",
    "OpenAIChatRequest",
    "OpenAIUsage",
    "OpenAIToolCall",
    "OpenAIMessage",
    "OpenAIChoice",
    "OpenAIChatResponse",
    "OpenAIDelta",
    "OpenAIStreamChoice",
    "OpenAIStreamChunk",
    "OpenAIModel",
    "OpenAIModelList",
    "OpenAIError",
    "OpenAIErrorResponse",
]
