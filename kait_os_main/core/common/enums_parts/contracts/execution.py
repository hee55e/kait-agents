"""
Execution, graph, HITL and config-related enums.
"""

from __future__ import annotations

from enum import Enum

from kait_os_main.contracts.execution_status import ExecutionStatusValues


class MergeStrategy(str, Enum):
    DICT = "dict"
    LIST = "list"
    CONCAT = "concat"
    FIRST = "first"
    CUSTOM = "custom"


class CheckpointNamespace(str, Enum):
    GRAPH = "graph"
    RECURSION = "recursion"


class HITLDecision(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"
    MODIFY = "modify"


class HITLInputType(str, Enum):
    TEXT = "text"
    CHOICE = "choice"
    APPROVAL = "approval"


class HITLStatus(str, Enum):
    PENDING = "pending"
    RESPONDED = "responded"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class ErrorHandling(str, Enum):
    CONTINUE = "continue"
    RETRY = "retry"
    STOP = "stop"
    RETURN_ERROR = "return_error"
    FALLBACK = "fallback"


class ExecutionBackend(str, Enum):
    ARQ = "arq"
    LOCAL = "local"


class ProcessorType(str, Enum):
    LLM = "llm"
    UTCP = "utcp"
    CHAIN = "chain"
    SYSTEM_ONE = "system_one"
    CLAUDE_HARNESS = "claude_harness"
    CODEX_HARNESS = "codex_harness"


class NodeType(str, Enum):
    # Core nodes
    PROCESSOR = "processor"
    LLM = "llm"
    TOOL = "tool"
    SMART_UNIT = "smart_unit"

    # Logic nodes
    MERGE = "merge"
    SCRIPT = "script"
    API = "api"
    SUBGRAPH = "subgraph"
    HITL = "hitl"
    SANDBOX = "sandbox"
    INPUT = "input"
    NOTE = "note"

    # Meta nodes
    OUTPUT = "output"
    OUTPUT_GATE = "outputgate"


class EdgeType(str, Enum):
    LINEAR = "linear"
    PARALLEL = "parallel"
    CONDITIONAL = "conditional"
    SELECTIVE = "selective"
    ROUTING = "routing"
    CYCLIC = "cyclic"
    ERROR = "error"
    INTERRUPT = "interrupt"
    AWAIT = "await"


class ExecutionStatus(str, Enum):
    PENDING = ExecutionStatusValues.PENDING
    RUNNING = ExecutionStatusValues.RUNNING
    COMPLETED = ExecutionStatusValues.COMPLETED
    FAILED = ExecutionStatusValues.FAILED
    INTERRUPTED = ExecutionStatusValues.INTERRUPTED
    TIMEOUT = ExecutionStatusValues.TIMEOUT


class CheckpointType(str, Enum):
    AUTO = "auto"
    INTERRUPT = "interrupt"
    MANUAL = "manual"


class RecursionCheckpointPhase(str, Enum):
    RECURSION_STARTED = "recursion_started"
    TOOL_CALL_PRE = "tool_call_pre"
    TOOL_CALL_POST = "tool_call_post"
    LLM_RESPONSE = "llm_response"
    HITL_REQUIRED = "hitl_required"
    RECURSION_FINISHED = "recursion_finished"


class SegmentCategory(str, Enum):
    COGNITIVE = "cognitive"
    TOOL = "tool"
    MEDIA = "media"
    UI = "ui"
    DEBUG = "debug"
    RUNTIME = "runtime"


class ConfigSource(str, Enum):
    RUNTIME_OVERRIDE = "runtime_override"
    USER_DB = "user_db"
    ENVIRONMENT = "environment"
    SYSTEM_DEFAULT = "system_default"
