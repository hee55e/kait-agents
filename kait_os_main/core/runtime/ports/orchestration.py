"""Ports for service-owned orchestration and configuration operations."""

from __future__ import annotations

from typing import Any

from ._helpers import require_provider
from .keys import (
    CONNECTOR_PROFILE_EXECUTION_VIEW_PROJECTOR,
    CONNECTOR_PROFILE_REQUEST_ENTRIES_EXTRACTOR,
    CONNECTOR_PROFILE_SNAPSHOT_BUILDER,
    CONNECTOR_PROFILE_SNAPSHOT_VALIDATOR,
    DURABLE_TRANSITION_COMMITTER,
    DURABLE_TRANSITION_VALIDATOR,
    FINALIZED_OWNER_INPUT_BOUNDARY_BUILDER,
    GENERATE_CONFIG_LOADER,
    GRAPH_HITL_PARTICIPANT_VERIFIERS,
    GRAPH_HITL_RESUME_ACTOR_TERMINALIZER,
    GRAPH_HITL_RESUME_LIFECYCLE_FACTORY,
    ORCHESTRATION_UNIT_OF_WORK,
    OWNER_INPUT_ATTESTATION_PIPELINE_KEY,
    WORLD_CONFIG_LOADER,
)


def create_orchestration_unit_of_work() -> Any:
    return require_provider(ORCHESTRATION_UNIT_OF_WORK)()


async def load_generate_config(context: dict[str, object] | None = None) -> Any:
    return await require_provider(GENERATE_CONFIG_LOADER)(context)


async def load_world_config(context: dict[str, object] | None = None) -> Any:
    return await require_provider(WORLD_CONFIG_LOADER)(context)


def extract_connector_profile_request_entries(
    *,
    filter_params: dict[str, Any] | None,
    request_input_data: dict[str, Any] | None,
) -> dict[str, Any]:
    return require_provider(CONNECTOR_PROFILE_REQUEST_ENTRIES_EXTRACTOR)(
        filter_params=filter_params,
        request_input_data=request_input_data,
    )


async def build_connector_profile_execution_snapshot(
    db: Any,
    **kwargs: Any,
) -> dict[str, Any]:
    return await require_provider(CONNECTOR_PROFILE_SNAPSHOT_BUILDER)(db, **kwargs)


def validate_connector_profile_execution_snapshot(
    snapshot: Any,
    *,
    ai_instance_id: Any,
) -> dict[str, Any]:
    return require_provider(CONNECTOR_PROFILE_SNAPSHOT_VALIDATOR)(
        snapshot,
        ai_instance_id=ai_instance_id,
    )


def project_connector_profile_execution_view(
    snapshot: Any,
    *,
    processor_id: Any,
    node_id: Any,
) -> dict[str, Any]:
    return require_provider(CONNECTOR_PROFILE_EXECUTION_VIEW_PROJECTOR)(
        snapshot,
        processor_id=processor_id,
        node_id=node_id,
    )


async def commit_durable_transition(spec: Any, **kwargs: Any) -> Any:
    return await require_provider(DURABLE_TRANSITION_COMMITTER)(spec, **kwargs)


async def validate_durable_transition_receipt(receipt: Any, **kwargs: Any) -> Any:
    return await require_provider(DURABLE_TRANSITION_VALIDATOR)(receipt, **kwargs)


def get_graph_hitl_participant_verifiers() -> dict[str, Any]:
    return require_provider(GRAPH_HITL_PARTICIPANT_VERIFIERS)()


def create_graph_hitl_resume_lifecycle(**kwargs: Any) -> Any:
    return require_provider(GRAPH_HITL_RESUME_LIFECYCLE_FACTORY)(**kwargs)


async def terminalize_graph_hitl_resume_actor(**kwargs: Any) -> None:
    await require_provider(GRAPH_HITL_RESUME_ACTOR_TERMINALIZER)(**kwargs)


def get_owner_input_attestation_pipeline_key() -> str:
    value = require_provider(OWNER_INPUT_ATTESTATION_PIPELINE_KEY)()
    return str(value or "")


def build_finalized_owner_input_boundary(value: Any) -> dict[str, Any]:
    return require_provider(FINALIZED_OWNER_INPUT_BOUNDARY_BUILDER)(value)
