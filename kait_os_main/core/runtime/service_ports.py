"""Runtime service port facade.

This module is an anti-cycle/dependency-inversion surface only. It re-exports
narrow runtime port functions/types from :mod:`kait_os_main.core.runtime.ports`
so lower-level execution code can call subsystem-owned behavior without
importing concrete service/router implementations directly. Do not add business
logic, DB writes, permission decisions, handler dispatch, or completed-history
meaning here; add those to the owning subsystem and expose only a narrow port.
"""

from __future__ import annotations

from kait_os_main.core.runtime.ports.assets import get_asset_contract_error_type, get_assets_service
from kait_os_main.core.runtime.ports.board import (
    get_board_service,
    publish_board_event,
    record_board_compaction_handoffs_best_effort,
)
from kait_os_main.core.runtime.ports.browser import (
    get_browser_runtime_artifacts_api,
    get_browser_snapshot_api,
    get_browser_use_source_api,
)
from kait_os_main.core.runtime.ports.context import (
    ensure_system_context_filters,
    project_ai_active_work_index,
)
from kait_os_main.core.runtime.ports.contracts import (
    RequestExecutionLogPort,
    ToolPermissionServicePort,
    UserEnvServicePort,
)
from kait_os_main.core.runtime.ports.conversation import (
    build_canonical_turn_transcript,
    collect_unresolved_tool_turn_ids,
    normalize_canonical_turn_transcript,
    resolve_assistant_content_from_canonical_turn_transcript,
    resolve_terminal_final_response_from_canonical_turn_transcript,
)
from kait_os_main.core.runtime.ports.eventing import (
    build_state_event_scope_key,
    get_arq_pool,
    get_event_bus,
    get_shared_event_publisher,
    get_state_event_channel,
    publish_event_bus_once,
    publish_with_event_bus,
)
from kait_os_main.core.runtime.ports.execution import (
    COMPACTION_FACT_EVENT_TYPE,
    append_compaction_summary_fact,
    append_execution_journal_event,
    append_execution_journal_event_isolated,
    append_execution_journal_events_isolated,
    augment_session_history_with_journal_recovery,
    consume_execution_pending_input_injection_state,
    create_request_execution_log,
    emit_tool_background_task_terminal_notification,
    extract_execution_pending_input_injection_revision,
    extract_execution_pending_input_injections,
    fence_structured_recursion_hitl_resume_side_effect,
    get_bound_execution_process_identity,
    get_recursion_hitl_structured_resume_schema,
    load_execution_pending_input_snapshot,
    mutate_execution_input_data_for_user,
    project_compaction_summary_message,
    publish_execution_pending_input_runtime_snapshot,
    read_execution_journal_page,
    resolve_restart_history_source_execution_id,
    should_require_db_serialization,
    verify_structured_recursion_hitl_resume_consumer,
)
from kait_os_main.core.runtime.ports.filesystem import get_filesystem, load_filesystem_config
from kait_os_main.core.runtime.ports.git import get_git_service_api
from kait_os_main.core.runtime.ports.integrations import (
    get_connector_registry,
    get_document_intelligence_service,
    get_orchestrator_manager,
    get_provider_oauth_runtime_api,
    get_provider_oauth_service,
    get_universal_content_handler_class,
    get_user_env_service,
    parse_url_with_service,
)
from kait_os_main.core.runtime.ports.llm import get_llm_for_processor, get_token_counter
from kait_os_main.core.runtime.ports.native_connectors import resolve_native_connector_tool_policy
from kait_os_main.core.runtime.ports.orchestration import (
    build_connector_profile_execution_snapshot,
    build_finalized_owner_input_boundary,
    commit_durable_transition,
    create_graph_hitl_resume_lifecycle,
    create_orchestration_unit_of_work,
    extract_connector_profile_request_entries,
    get_graph_hitl_participant_verifiers,
    get_owner_input_attestation_pipeline_key,
    load_generate_config,
    load_world_config,
    project_connector_profile_execution_view,
    terminalize_graph_hitl_resume_actor,
    validate_connector_profile_execution_snapshot,
    validate_durable_transition_receipt,
)
from kait_os_main.core.runtime.ports.permissions import (
    get_permission_level_enum,
    get_tool_permission_error_type,
    get_tool_permission_service,
)
from kait_os_main.core.runtime.ports.sandbox import get_python_sandbox
from kait_os_main.core.runtime.ports.shell import load_shell_config
from kait_os_main.core.runtime.ports.terminal import (
    append_terminal_enter,
    build_terminal_config,
    get_terminal_ansi_mode_enum,
    get_terminal_capacity_error_type,
    get_terminal_runtime,
    get_terminal_spawn_error_type,
    load_terminal_config,
    resolve_terminal_shell,
)

__all__ = [
    "RequestExecutionLogPort",
    "ToolPermissionServicePort",
    "UserEnvServicePort",
    "COMPACTION_FACT_EVENT_TYPE",
    "append_compaction_summary_fact",
    "append_execution_journal_event",
    "append_execution_journal_event_isolated",
    "append_execution_journal_events_isolated",
    "augment_session_history_with_journal_recovery",
    "build_canonical_turn_transcript",
    "build_state_event_scope_key",
    "collect_unresolved_tool_turn_ids",
    "consume_execution_pending_input_injection_state",
    "extract_execution_pending_input_injection_revision",
    "extract_execution_pending_input_injections",
    "emit_tool_background_task_terminal_notification",
    "fence_structured_recursion_hitl_resume_side_effect",
    "get_bound_execution_process_identity",
    "get_recursion_hitl_structured_resume_schema",
    "load_execution_pending_input_snapshot",
    "mutate_execution_input_data_for_user",
    "get_arq_pool",
    "get_asset_contract_error_type",
    "get_assets_service",
    "get_board_service",
    "publish_board_event",
    "record_board_compaction_handoffs_best_effort",
    "get_browser_runtime_artifacts_api",
    "get_browser_snapshot_api",
    "get_browser_use_source_api",
    "get_git_service_api",
    "get_state_event_channel",
    "get_event_bus",
    "get_shared_event_publisher",
    "publish_event_bus_once",
    "publish_with_event_bus",
    "load_shell_config",
    "get_terminal_runtime",
    "get_terminal_ansi_mode_enum",
    "build_terminal_config",
    "load_terminal_config",
    "append_terminal_enter",
    "get_terminal_capacity_error_type",
    "get_terminal_spawn_error_type",
    "resolve_terminal_shell",
    "get_python_sandbox",
    "get_filesystem",
    "load_filesystem_config",
    "ensure_system_context_filters",
    "project_ai_active_work_index",
    "get_llm_for_processor",
    "get_token_counter",
    "get_tool_permission_service",
    "get_permission_level_enum",
    "get_tool_permission_error_type",
    "resolve_native_connector_tool_policy",
    "project_compaction_summary_message",
    "create_request_execution_log",
    "normalize_canonical_turn_transcript",
    "publish_execution_pending_input_runtime_snapshot",
    "read_execution_journal_page",
    "resolve_restart_history_source_execution_id",
    "resolve_assistant_content_from_canonical_turn_transcript",
    "resolve_terminal_final_response_from_canonical_turn_transcript",
    "should_require_db_serialization",
    "verify_structured_recursion_hitl_resume_consumer",
    "get_user_env_service",
    "get_provider_oauth_service",
    "get_provider_oauth_runtime_api",
    "get_document_intelligence_service",
    "get_orchestrator_manager",
    "get_connector_registry",
    "get_universal_content_handler_class",
    "parse_url_with_service",
    "build_connector_profile_execution_snapshot",
    "build_finalized_owner_input_boundary",
    "commit_durable_transition",
    "create_graph_hitl_resume_lifecycle",
    "create_orchestration_unit_of_work",
    "extract_connector_profile_request_entries",
    "get_graph_hitl_participant_verifiers",
    "get_owner_input_attestation_pipeline_key",
    "load_generate_config",
    "load_world_config",
    "project_connector_profile_execution_view",
    "terminalize_graph_hitl_resume_actor",
    "validate_connector_profile_execution_snapshot",
    "validate_durable_transition_receipt",
]
