"""
All Database Models
모든 DB 모델을 한 곳에서 import하여 순환 참조 문제 해결

NOTE: 모델 export 목록의 SSOT는 이 파일의 __all__ 입니다.
패키지 루트(db_models.__init__)는 이 목록을 재수출합니다.
"""

# Base를 먼저 import
# 모든 모델 import (순서 중요 - 의존성 순서)
from .ai_instance_tokens import AIInstanceToken
from .api_keys import UserAPIKey
from .auth_oauth_state import AuthOAuthState
from .board import (
    Board,
    BoardAttachment,
    BoardCompactionHandoff,
    BoardFrame,
    BoardMutationReceiptRecord,
    BoardRelation,
    BoardRevision,
)
from .browser_connector_trust import BrowserConnectorTrust

from .login_credential import LoginCredential
from .chat_memory import ChatMessage
from .chat_session import ChatSession
from .chat_session_execution_override import ChatSessionExecutionOverride
from .chat_session_harness_thread import ChatSessionHarnessThread
from .chat_session_prompt_pin import ChatSessionPromptPin
from .chat_session_tool_authorization import ChatSessionToolAuthorizationOverride
from .checkpoint_record import CheckpointRecord
from .cognitive_architecture import AIInstance, ProcessorUnit
from .context_filter import ContextFilter
from .connector_profile import (
    AIConnectorConnectionBinding,
    AIConnectorProfileAssignment,
    ConnectorProfile,
    ConnectorProfileRevision,
    ConnectorUseSiteOverride,
)

from .conversation_long_input_asset import ConversationLongInputAsset
from .conversation_result import ConversationResult
from .corpus import CorpusEdge, CorpusProjectionWorkItem, CorpusRevisionEvent, CorpusRevisionState, NeuralImprint
from .corpus_search import CorpusSearchDocument
from .cost_control import (
    CostBudgetAccount,
    CostBudgetPolicy,
    CostControlAuditEvent,
    CostEvidenceImportBatch,
    CostFxRate,
    CostProviderAttempt,
    CostProviderPolicySnapshot,
    CostReservation,
    CostSettlementReceipt,
    OperatingCostEntry,
    ProviderBillingStatement,
    SessionCostAttribution,
)
from .custom_template import CustomTemplate
from .commons import (
    Mark as CommonsMark, Media as CommonsMedia, Member as CommonsMember,
    Notice as CommonsNotice, Post as CommonsPost, Room as CommonsRoom,
)
from .portfolio import PortfolioCollection, PortfolioWork, PortfolioRevision, PortfolioAsset
from .database import Base
from .device_mesh import (
    DeviceAssetReference,
    DeviceCapability,
    DeviceEventJournal,
    DeviceIdentity,
    DeviceInbox,
    DeviceOutbox,
    DevicePairing,
    DevicePresence,
    DeviceSyncCursor,
)
from .delegation_queue import DelegationQueueItem
from .delegation_evidence_cohort import DelegationEvidenceCohort, DelegationEvidenceSlot
from .delegation_session_lineage import DelegationSessionLineage
from .execution_event_journal import ExecutionEventJournal
from .managed_restart_operation import (
    ManagedRestartOperation,
    ManagedRestartRequestAlias,
    ManagedRestartSuccessorComponentEvidence,
)
from .execution_state import ExecutionState, ExecutionStatus
from .session_runnable_slot import (
    SessionRunnableSingleflightControl,
    SessionRunnableSlot,
    SessionRunnableSlotConflict,
)
from .generate_binding_set import GenerateBindingSet
from .world_binding_set import WorldBindingSet
from .generate_task import GenerateTask
from .governance import GovernanceModeAssignment, GovernanceModeDecision
from .modification import GraphModification, ModificationPolicy
from .planning_scope import PlanningScope
from .project import Project, ProjectAuditEvent, ProjectInvitation, ProjectMember
from .provider_oauth_account_affinity import ProviderOAuthAccountAffinity
from .provider_oauth_profile import ProviderOAuthProfile
from .provider_oauth_runtime_state import ProviderOAuthRuntimeState
from .provider_oauth_selection_cursor import ProviderOAuthSelectionCursor
from .sandbox_node import SandboxNode
from .direct_tool_approval import DirectToolApproval
from .local_mcp_approval import LocalMCPApproval
from .shell_command_event import ShellCommandEvent
from .session_turn_search import SessionTurnSearchDocument
from .shell_command_state import ShellCommandState
from .template import AITemplate, TemplatePattern
from .token_ledger import TokenLedgerEntry
from .user import User
from .user_connector import UserConnector
from .user_executor_config import UserExecutorConfig
from .rag_scope_setting import RagScopeSetting
from .user_oauth_account import UserOAuthAccount
from .user_oauth_link_event import UserOAuthLinkEvent
from .user_skills import UserSkill
from .skill_revision_grants import SkillRevisionGrant
from .skill_revision_lifecycle import SkillRevisionTrash, SkillUseLedger
from .skill_icons import SkillIcon
from .user_tool_templates import UserToolTemplate
from .user_tools import UserTool
from .world_session import SessionChannel, SessionParticipant, WorldSession, WorldSessionHistory

# 모든 모델이 import되었으므로 SQLAlchemy가 관계를 해결할 수 있음
__all__ = [
    "CommonsMark", "CommonsMedia", "CommonsMember", "CommonsNotice", "CommonsPost", "CommonsRoom",
    "PortfolioCollection", "PortfolioWork", "PortfolioRevision", "PortfolioAsset",
    "Base",
    "User",
    "UserOAuthLinkEvent",
    "UserOAuthAccount",
    "ProviderOAuthAccountAffinity",
    "ProviderOAuthProfile",
    "ProviderOAuthRuntimeState",
    "ProviderOAuthSelectionCursor",
    "AuthOAuthState",
    "Board",
    "BoardFrame",
    "BoardRelation",
    "BoardAttachment",
    "BoardCompactionHandoff",
    "BoardRevision",
    "BoardMutationReceiptRecord",
    "UserExecutorConfig",
    "DirectToolApproval",
    "UserAPIKey",
    "AIInstanceToken",
    "UserTool",
    "UserSkill",
    "SkillRevisionGrant",
    "SkillRevisionTrash",
    "SkillUseLedger",
    "SkillIcon",
    "GenerateBindingSet",
    "WorldBindingSet",
    "GenerateTask",
    "UserToolTemplate",
    "UserConnector",
    "BrowserConnectorTrust",
    "LoginCredential",
    "ConnectorProfile",
    "ConnectorProfileRevision",
    "AIConnectorProfileAssignment",
    "AIConnectorConnectionBinding",
    "ConnectorUseSiteOverride",

    "ConversationLongInputAsset",
    "ConversationResult",
    "ProcessorUnit",
    "Project",
    "ProjectMember",
    "ProjectInvitation",
    "ProjectAuditEvent",
    "AIInstance",
    "NeuralImprint",
    "CorpusEdge",
    "CorpusRevisionEvent",
    "CorpusRevisionState",
    "CorpusProjectionWorkItem",
    "CorpusSearchDocument",
    "SessionCostAttribution",
    "CostFxRate",
    "CostEvidenceImportBatch",
    "ProviderBillingStatement",
    "OperatingCostEntry",
    "CostBudgetPolicy",
    "CostControlAuditEvent",
    "CostBudgetAccount",
    "CostProviderPolicySnapshot",
    "CostReservation",
    "CostProviderAttempt",
    "CostSettlementReceipt",
    "ChatMessage",
    "CheckpointRecord",
    "ContextFilter",
    "CustomTemplate",
    "SandboxNode",
    "ChatSession",
    "ChatSessionPromptPin",
    "ChatSessionHarnessThread",
    "ChatSessionToolAuthorizationOverride",
    "ChatSessionExecutionOverride",
    "WorldSession",
    "SessionParticipant",
    "WorldSessionHistory",
    "SessionChannel",
    "ExecutionState",
    "ExecutionEventJournal",
    "ManagedRestartOperation",
    "ManagedRestartRequestAlias",
    "ManagedRestartSuccessorComponentEvidence",
    "DelegationQueueItem",
    "DelegationEvidenceCohort",
    "DelegationEvidenceSlot",
    "DelegationSessionLineage",
    "ExecutionStatus",
    "SessionRunnableSingleflightControl",
    "SessionRunnableSlot",
    "SessionRunnableSlotConflict",
    "DeviceIdentity",
    "DevicePairing",
    "DeviceCapability",
    "DevicePresence",
    "DeviceOutbox",
    "DeviceInbox",
    "DeviceEventJournal",
    "DeviceSyncCursor",
    "DeviceAssetReference",
    "GovernanceModeAssignment",
    "GovernanceModeDecision",
    "AITemplate",
    "TemplatePattern",
    "TokenLedgerEntry",
    "ShellCommandState",
    "ShellCommandEvent",
    "SessionTurnSearchDocument",
    "GraphModification",
    "ModificationPolicy",
    "PlanningScope",
    "RagScopeSetting",
]
