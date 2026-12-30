"""
Streaming-related enums.
"""

from __future__ import annotations

from enum import Enum

from kait_os_main.core.common.events import EventType


class ChunkType(str, Enum):
    """
    LLM 스트리밍 응답에서 발생하는 청크 타입.
    """

    # Content
    CONTENT = "content"
    THINKING = "thinking"
    TEXT = "text"

    # Tool
    TOOL_CALL_START = "tool_call_start"
    TOOL_CALL_PARTIAL = "tool_call_partial"
    TOOL_CALL = "tool_call"
    NATIVE_TOOL_CALL = "native_tool_call"
    NATIVE_TOOL_RESULT = "native_tool_result"
    NATIVE_TOOL_UPDATE = "native_tool_update"

    # Media
    IMAGE = "image"
    IMAGE_URL = "image_url"
    IMAGE_GENERATION = "image_generation"
    AUDIO_GENERATION = "audio_generation"
    VIDEO_GENERATION = "video_generation"

    # Visual
    VISUAL_BLOCK = "visual_block"

    # Lifecycle
    # Pre-payload provider retry notice. Replay-safe bookkeeping: it carries no
    # assistant output and must not consume the provider retry cliff.
    PROVIDER_RETRY = "provider_retry"

    # Metadata
    RESPONSE_METADATA = "response_metadata"
    GROUNDING_METADATA = "grounding_metadata"
    USAGE_METADATA = "usage_metadata"


class SSEEventType(str, Enum):
    """
    클라이언트로 전송되는 SSE 이벤트 타입.
    """

    # Content
    CONTENT = EventType.CONTENT.value
    CONTENT_BLOCK_DELTA = EventType.CONTENT_BLOCK_DELTA.value
    THINKING = EventType.THINKING.value
    REASONING_START = EventType.REASONING_START.value
    REASONING_END = EventType.REASONING_END.value
    LLM_TOKEN = EventType.LLM_TOKEN.value
    INTERMEDIATE_TOKEN = EventType.INTERMEDIATE_TOKEN.value
    CONTENT_CHUNK = EventType.CONTENT_CHUNK.value
    FINAL_CHUNK = EventType.FINAL_CHUNK.value

    # Tool
    TOOL_CALL_START = EventType.TOOL_CALL_START.value
    TOOL_CALL_PARTIAL = EventType.TOOL_CALL_PARTIAL.value
    TOOL_CALL = EventType.TOOL_CALL.value
    TOOL_RESULT = EventType.TOOL_RESULT.value
    TOOL_END = EventType.TOOL_END.value
    NATIVE_TOOL_CALL = EventType.NATIVE_TOOL_CALL.value
    NATIVE_TOOL_RESULT = EventType.NATIVE_TOOL_RESULT.value
    NATIVE_TOOL_UPDATE = EventType.NATIVE_TOOL_UPDATE.value
    INPUT_INJECTION = EventType.INPUT_INJECTION.value
    INPUT_CONSUMED = EventType.INPUT_CONSUMED.value
    INPUT_INJECTION_TURN_START = EventType.INPUT_INJECTION_TURN_START.value

    # Processor lifecycle
    PROCESSOR_START = EventType.PROCESSOR_START.value
    PROCESSOR_END = EventType.PROCESSOR_END.value
    PROCESSOR_COMPLETE = EventType.PROCESSOR_COMPLETE.value
    PROCESSOR_OUTPUT = EventType.PROCESSOR_OUTPUT.value
    PROCESSOR_ERROR = EventType.PROCESSOR_ERROR.value
    NODE_START = EventType.NODE_START.value
    NODE_COMPLETE = EventType.NODE_COMPLETE.value
    NODE_ERROR = EventType.NODE_ERROR.value
    SUBGRAPH_ERROR = EventType.SUBGRAPH_ERROR.value
    SCRIPT_SYNTAX_ERROR = EventType.SCRIPT_SYNTAX_ERROR.value
    SCRIPT_EXECUTION_ERROR = EventType.SCRIPT_EXECUTION_ERROR.value

    # Graph
    EXECUTION_START = EventType.EXECUTION_START.value
    EXECUTION_COMPLETE = EventType.EXECUTION_COMPLETE.value
    EXECUTION_ERROR = EventType.EXECUTION_ERROR.value
    PIPELINE_START = EventType.PIPELINE_START.value
    PIPELINE_END = EventType.PIPELINE_END.value
    PIPELINE_COMPLETE = EventType.PIPELINE_COMPLETE.value
    PIPELINE_INTERRUPTED = EventType.PIPELINE_INTERRUPTED.value
    PIPELINE_ERROR = EventType.PIPELINE_ERROR.value
    PARALLEL_GROUP_START = EventType.PARALLEL_GROUP_START.value
    LOOP_ITERATION = EventType.LOOP_ITERATION.value
    CONDITIONAL_BRANCH = EventType.CONDITIONAL_BRANCH.value
    SELECTIVE_ROUTE_CHOSEN = EventType.SELECTIVE_ROUTE_CHOSEN.value
    GRAPH_NODE_ADDED = EventType.GRAPH_NODE_ADDED.value
    GRAPH_NODE_UPDATED = EventType.GRAPH_NODE_UPDATED.value
    GRAPH_NODE_REMOVED = EventType.GRAPH_NODE_REMOVED.value
    GRAPH_EDGE_ADDED = EventType.GRAPH_EDGE_ADDED.value
    GRAPH_EDGE_REMOVED = EventType.GRAPH_EDGE_REMOVED.value
    GRAPH_UPDATED = EventType.GRAPH_UPDATED.value
    GRAPH_NODE_UPDATE = EventType.GRAPH_NODE_UPDATE.value
    GRAPH_EDGE_TRAVERSAL = EventType.GRAPH_EDGE_TRAVERSAL.value

    # Session
    SESSION_INITIALIZED = EventType.SESSION_INITIALIZED.value
    SESSION_UPDATED = EventType.SESSION_UPDATED.value

    # HITL
    HITL_REQUEST = EventType.HITL_REQUEST.value
    HITL_RESPONSE = EventType.HITL_RESPONSE.value
    HITL_REQUIRED = EventType.HITL_REQUIRED.value
    HITL_APPROVED = EventType.HITL_APPROVED.value
    HITL_REJECTED = EventType.HITL_REJECTED.value
    HITL_TIMEOUT = EventType.HITL_TIMEOUT.value
    HITL_RESUMED = EventType.HITL_RESUMED.value
    AWAITING_INPUT = EventType.AWAITING_INPUT.value
    INTERRUPT_REQUESTED = EventType.INTERRUPT_REQUESTED.value
    EXECUTION_PAUSED = EventType.EXECUTION_PAUSED.value
    EXECUTION_RESUMED = EventType.EXECUTION_RESUMED.value
    EXECUTION_REJECTED = EventType.EXECUTION_REJECTED.value

    # Visual & Media
    VISUAL_BLOCK = EventType.VISUAL_BLOCK.value
    IMAGE_GENERATION = EventType.IMAGE_GENERATION.value
    AUDIO_GENERATION = EventType.AUDIO_GENERATION.value
    VIDEO_GENERATION = EventType.VIDEO_GENERATION.value
    AI_ATTACHMENT = EventType.AI_ATTACHMENT.value
    VIEWPORT_ARTIFACT = EventType.VIEWPORT_ARTIFACT.value
    VIEWPORT_ARTIFACT_UPDATE = EventType.VIEWPORT_ARTIFACT_UPDATE.value

    # Metadata & Debug
    PERCEPTION_LOG = EventType.PERCEPTION_LOG.value
    GROUNDING_METADATA = EventType.GROUNDING_METADATA.value
    TOKEN_USAGE = EventType.TOKEN_USAGE.value
    TOKEN_GRID_UPDATE = EventType.TOKEN_GRID_UPDATE.value
    RESPONSE_METADATA = EventType.RESPONSE_METADATA.value
    COGNITIVE_SEGMENTS_UPDATE = EventType.COGNITIVE_SEGMENTS_UPDATE.value
    HEARTBEAT = EventType.HEARTBEAT.value

    # Control
    ERROR = EventType.ERROR.value
    DONE = EventType.DONE.value
    WARNING = EventType.WARNING.value
    INFO = EventType.INFO.value
    DEBUG = EventType.DEBUG.value
