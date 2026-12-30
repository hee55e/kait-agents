from __future__ import annotations

import asyncio
import logging
import time
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.exc import SQLAlchemyError

from pydantic import ValidationError

from kait_os_main.core.agents.contracts import ProcessorAgentProfile
from kait_os_main.core.agents.file_sources import load_agent_definitions
from kait_os_main.core.agents.fork_runner import ForkRunError, ForkRunResult, run_fork_agent
from kait_os_main.core.agents.resolver import AgentTypeResolutionResult, resolve_agent_types
from kait_os_main.core.common.observability import record_performance_budget_probe

from kait_os_main.core.context.filters.system_prompt_parts.base.skill_context_filter import extract_active_skill_paths
from kait_os_main.core.skills.admission import db_identity, is_distribution_skill, revision_of
from kait_os_main.core.skills.package_reader import is_file_backed_skill
from kait_os_main.core.skills.catalog_discovery import load_skill_discovery_snapshot
from kait_os_main.core.skills.lifecycle import record_use
from kait_os_main.tools.handlers.skills.skill_manage import _processor_id, _project_root
from kait_os_main.core.skills.body_loader import SkillBodyLoadError, ensure_skill_body_loaded
from kait_os_main.core.skills.contracts import (
    ProcessorSkillProfile,
    SkillExecutionMode,
    SkillManifest,
    normalize_skill_name,
)
from kait_os_main.core.skills.execution import SkillExecutionError, SkillExecutionService, SkillInvocationRequest
from kait_os_main.core.skills.request_snapshot import (
    SkillManifestSnapshotError,
    SkillManifestSnapshotMissingError,
    coerce_skill_manifest_conflicts,
    coerce_skill_manifest_snapshot,
    get_request_skill_manifest_conflicts,
    get_request_skill_manifests,
    has_request_skill_manifest_snapshot,
)
from kait_os_main.core.skills.resolver import resolve_processor_visible_skills, resolve_skill_manifests
from kait_os_main.tools.handlers.agent.uuid_utils import parse_uuid_optional

logger = logging.getLogger(__name__)


def _error(message: str, error_code: str) -> dict[str, Any]:
    return {"success": False, "error": {"code": error_code, "message": message}}


async def _run_fork(
    result: Any, *, registry: AgentTypeResolutionResult, context: dict[str, Any]
) -> ForkRunResult | None:
    """Run the agent type the resolver approved for this fork.

    Fails closed on missing caller provenance: a fork runs under the caller's
    identity with a swapped system prompt, so without a verified caller AI there
    is nothing to run it as. Delegation applies the same rule for the same reason.
    """
    routed = (result.metadata or {}).get("fork_agent") or {}
    definition = registry.get(str(routed.get("name") or ""))
    if definition is None:
        raise ForkRunError("Approved fork agent disappeared from the registry before dispatch")

    db = context.get("db")
    if db is None:
        raise ForkRunError("Fork execution requires a database session in handler context")

    agent_profile: ProcessorAgentProfile | None = None
    try:
        agent_profile = ProcessorAgentProfile.from_processor_config(_processor_config_from_context(context))
    except ValidationError:
        agent_profile = None

    # Caller identity (AI, user, parent session/execution) is resolved inside the
    # runner from runtime-owned context keys; the worker runs as a durable turn
    # on a child session of the calling AI.
    return await run_fork_agent(
        db=db,
        context=context,
        definition=definition,
        # The expanded Skill body is the worker's task. The agent definition's own
        # body becomes the system prompt inside run_fork_agent.
        task_prompt=str(result.content or ""),
        max_depth=agent_profile.max_depth if agent_profile is not None else None,
        max_concurrent_workers=agent_profile.max_concurrent_workers if agent_profile is not None else None,
    )


async def _agent_registry_for(
    manifest: SkillManifest, context: dict[str, Any]
) -> AgentTypeResolutionResult | None:
    """Build the fork target registry, but only when a fork is actually possible.

    Two reasons this is conditional rather than always-on:

    - Fork targets are the registry's only consumer. An inline Skill invocation
      must not pay for a filesystem walk it will never read.
    - Passing None is the documented "registry not attached" state in
      SkillExecutionService, which keeps inline behaviour byte-identical.

    Discovery is synchronous filesystem work, so it runs off the event loop.
    """
    if str(manifest.context) != SkillExecutionMode.FORK.value:
        return None

    request_metadata = _request_metadata_from_context(context)
    return await asyncio.to_thread(
        lambda: resolve_agent_types(load_agent_definitions(metadata=request_metadata))
    )


def _payload_item_count(value: Any) -> int:
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        return len(value)
    return 0


def _log_missing_skill_snapshot(
    *,
    skill_name: str,
    context: dict[str, Any],
    request_manifest_count: int,
) -> None:
    raw_context_snapshot = context.get("skill_manifest_snapshot") if isinstance(context, dict) else None
    raw_context_conflicts = context.get("skill_manifest_conflicts") if isinstance(context, dict) else None
    logger.warning(
        (
            "[invoke_skill] Skill snapshot missing at handler boundary: "
            "skill=%s request_manifest_count=%s context_snapshot_type=%s "
            "context_snapshot_size=%s context_conflict_count=%s context_keys=%s"
        ),
        skill_name,
        request_manifest_count,
        type(raw_context_snapshot).__name__,
        _payload_item_count(raw_context_snapshot),
        _payload_item_count(raw_context_conflicts),
        sorted(str(key) for key in context.keys()) if isinstance(context, dict) else [],
    )


def _snapshot_from_context(context: dict[str, Any]) -> dict[str, SkillManifest]:
    if "skill_manifest_snapshot" not in context:
        return {}
    return coerce_skill_manifest_snapshot(
        context.get("skill_manifest_snapshot"),
        source="context.skill_manifest_snapshot",
    )


def _conflicts_from_context(context: dict[str, Any]) -> list[dict[str, Any]]:
    if "skill_manifest_conflicts" in context:
        return coerce_skill_manifest_conflicts(
            context.get("skill_manifest_conflicts"),
            source="context.skill_manifest_conflicts",
        )
    return get_request_skill_manifest_conflicts()


def _request_metadata_from_context(context: dict[str, Any]) -> dict[str, Any]:
    metadata = context.get("request_metadata") if isinstance(context, dict) else None
    result = dict(metadata) if isinstance(metadata, dict) else {}
    for key in (
        "workspace_root",
        "workspace_path",
        "project_root",
        "root_path",
        "cwd",
        "working_directory",
        "workspace",
    ):
        if key in context and key not in result:
            result[key] = context.get(key)
    return result


def _processor_config_from_context(context: dict[str, Any]) -> dict[str, Any] | None:
    processor = context.get("processor")
    processor_config = context.get("processor_config")
    if processor is not None:
        processor_config = getattr(processor, "config", processor_config) or processor_config
    return processor_config if isinstance(processor_config, dict) else None


def _profile_from_context(context: dict[str, Any]) -> ProcessorSkillProfile:
    processor_config = _processor_config_from_context(context)
    if processor_config is not None:
        return ProcessorSkillProfile.from_processor_config(processor_config)
    return ProcessorSkillProfile(enabled=True)


def _agent_profile_from_context(context: dict[str, Any]) -> ProcessorAgentProfile | None:
    """Fork approval list for this processor, or None when there is no config.

    None is not "approve nothing": it hands `SkillExecutionService` back to its
    pre-split fallback, which keeps a config-less caller behaving exactly as it did
    before. Approval itself still fails closed — an empty list approves nothing.
    """
    processor_config = _processor_config_from_context(context)
    if processor_config is None:
        return None
    try:
        return ProcessorAgentProfile.from_processor_config(processor_config)
    except ValidationError:
        # A malformed agents block must not widen the Skill fork path. Approving
        # nothing is the fail-closed reading; the `subagent` surface reports the
        # validation error to the owner directly.
        return ProcessorAgentProfile()


async def invoke_skill(params: dict[str, Any] | None = None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    """The only native entry: never grant invocation from caller-supplied snapshots."""
    args, ctx = params or {}, context or {}
    db = ctx.get('db')
    if ctx.get('subagent_worker'):
        return _error('Worker invocation is disabled.', 'skill_permission_denied')
    try:
        owner = UUID(str(ctx.get('user_id')))
        pid = UUID(str(_processor_id({}, {}, ctx)))
        name = normalize_skill_name(str(args.get('skill') or args.get('skill_name') or args.get('name') or ''))
    except (TypeError, ValueError):
        return _error('Authenticated Skill context required.', 'skill_context_required')
    if db is None:
        return _error('Authenticated Skill context required.', 'skill_context_required')
    scope = dict(db=db, user_id=owner, processor_id=pid, project_root=_project_root(ctx),
                 exact_name=name, for_model=True, required_tool='invoke_skill')
    try:
        from kait_os_main.core.skills.turn_grants import search_grant

        # A Skill this execution's own skill_search returned is invocable now,
        # pinned to the revision that search reported. The grant is read from
        # the execution-owned run_cache only: nothing in the prompt, profile or
        # request snapshot changes, so the provider prefix cache stays intact.
        granted_revision = search_grant(
            ctx.get('run_cache'), name=name, user_id=owner, processor_id=pid,
            execution_id=ctx.get('execution_id'),
        )
        turn_grant_names = {name} if granted_revision else None
        live, meta = await load_skill_discovery_snapshot(**scope, turn_grant_names=turn_grant_names)
        selected = live.skills.get(name)
        if selected is None:
            return _error('Skill unavailable or not reviewed.', 'skill_not_found')
        if granted_revision and revision_of(selected) != granted_revision:
            return _error('Skill changed since search; search again.', 'skill_revision_changed')
        if meta['skill_context_mode'] != 'search' and not granted_revision:
            prior = (get_request_skill_manifests() if has_request_skill_manifest_snapshot() else _snapshot_from_context(ctx))
            old = prior.get(name)
            if not old or (old.source_kind, old.source_ref, revision_of(old)) != (
                    selected.source_kind, selected.source_ref, revision_of(selected)):
                return _error('Refresh the Skill catalog.', 'skill_snapshot_changed')
            if any(item.get('name') == name for item in _conflicts_from_context(ctx)):
                return _error('Ambiguous Skill.', 'skill_name_conflict')
        if args.get('revision') is not None and revision_of(selected) != args['revision']:
            return _error('Requested revision changed.', 'skill_revision_changed')
        profile = ProcessorSkillProfile.model_validate(meta['processor_skills'])
        eligible = resolve_processor_visible_skills(
            [selected], profile, active_paths=extract_active_skill_paths(ctx),
            extra_allowed=turn_grant_names,
        )
        if name not in eligible.skills:
            return _error('Skill unavailable.', 'skill_permission_denied')
        # Read exactly one body from its real owner. Neither the request body nor a cached
        # expanded instruction may be used as a substitute, including on legacy replay.
        loaded = await ensure_skill_body_loaded(selected.model_copy(update={'body': None}), db=db, user_id=owner)
        if revision_of(loaded) != revision_of(selected):
            return _error('Skill changed.', 'skill_revision_changed')
        if (not is_distribution_skill(loaded) and not loaded.metadata.get('skill_id')
                and not (loaded.source_kind == 'user' and is_file_backed_skill(loaded))):
            # Text approvals never yield a file resource mount or a fork target.
            # A user-library file package (for example a promoted Skill) owns a
            # reviewed inert package on disk, so its skill:// mount stays.
            loaded = loaded.model_copy(update={'source_ref': None})
        scoped = {**ctx, 'processor_id': str(pid), 'processor_config': {'skills': meta['processor_skills']}}
        if is_distribution_skill(loaded) and meta.get('project_root'):
            scoped['request_metadata'] = {'project_root': meta['project_root']}
        else:
            scoped['request_metadata'] = {}
        for key in ('project_root', 'root_path', 'workspace', 'workspace_path', 'workspace_root', 'cwd', 'working_directory'):
            scoped.pop(key, None)
        # Only committed distribution bundles may reach fork (currently none).
        if loaded.context != 'inline':
            return _error('Isolated fork approval required.', 'skill_permission_denied')
        result = await _invoke_snapshot(args, scoped, admitted=(profile, loaded))
        if not result.get('success'):
            return result
        final, now = await load_skill_discovery_snapshot(**scope, turn_grant_names=turn_grant_names)
        fresh = final.skills.get(name)
        if (not fresh or (fresh.source_kind, fresh.source_ref, revision_of(fresh)) != (
                selected.source_kind, selected.source_ref, revision_of(selected))
                or now.get('project_root') != meta.get('project_root')
                or now['processor_skills'] != meta['processor_skills']
                or now['skill_context_mode'] != meta['skill_context_mode']):
            return _error('Approval changed before use.', 'skill_revision_changed')
        revision = revision_of(fresh)
        use_id = await record_use(db, owner, name=name, revision=revision, processor_id=pid,
                                  session_id=parse_uuid_optional(ctx.get('session_id')),
                                  invocation_id=str(ctx.get('tool_call_id') or uuid4()), **db_identity(fresh))
        result['metadata']['skill_invocation'].update(use_id=use_id, revision=revision)
        result.update(use_id=use_id, revision=revision)
        return result
    except PermissionError as exc:
        # A structural refusal (not bound, model invocation disabled) must not be
        # reported as a stale approval: OSError below would swallow the reason.
        logger.warning('Skill invocation refused: %s', str(exc)[:200])
        return _error(str(exc) or 'Skill unavailable.', 'skill_permission_denied')
    except (SQLAlchemyError, SkillBodyLoadError, SkillManifestSnapshotError, OSError, ValueError) as exc:
        logger.warning('Skill invocation withheld: %s', type(exc).__name__)
        return _error('Skill context or approval is no longer valid.', 'skill_permission_denied')


async def _invoke_snapshot(
    params: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
    *, admitted: tuple[ProcessorSkillProfile, SkillManifest] | None = None,
) -> dict[str, Any]:
    """Invoke a user-owned Skill from a request-scoped Skill snapshot.

    This native tool prepares inline/fork Skill output but does not persist
    conversation history. The orchestration layer consumes the returned status
    and content.
    """
    params = params or {}
    context = context or {}

    raw_skill_name = params.get("skill") or params.get("skill_name") or params.get("name")
    if not raw_skill_name:
        return _error("skill 또는 skill_name이 필요합니다.", "missing_skill")
    try:
        skill_name = normalize_skill_name(str(raw_skill_name))
    except ValueError as exc:
        return _error(str(exc), "invalid_skill_name")

    user_id = parse_uuid_optional(context.get("user_id"))
    if user_id is None:
        return _error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")

    if admitted is not None:
        profile, selected = admitted
        manifests = {selected.name: selected}
        # The caller already decided admission: processor binding, exact revision
        # grant, or this turn's own search grant. Re-filtering by the processor
        # allowlist here would drop a turn-granted Skill that the binding does
        # not list, so resolution only orders the single admitted manifest.
        snapshot = resolve_skill_manifests(manifests.values(), source_priority=profile.source_priority)
    else:
        profile = _profile_from_context(context)
        try:
            conflicts = _conflicts_from_context(context)
        except SkillManifestSnapshotError as exc:
            return _error(str(exc), exc.error_code)
        if any(conflict.get("name") == skill_name for conflict in conflicts):
            return _error(
                "동일 우선순위의 중복 Skill 이름이 있어 자동 실행할 수 없습니다.",
                "skill_name_conflict",
            )

        manifests = get_request_skill_manifests()
        request_manifest_count = len(manifests)
        snapshot_present = has_request_skill_manifest_snapshot()
        if not snapshot_present and "skill_manifest_snapshot" in context:
            try:
                manifests = _snapshot_from_context(context)
            except SkillManifestSnapshotError as exc:
                return _error(str(exc), exc.error_code)
            snapshot_present = True
        if not snapshot_present:
            _log_missing_skill_snapshot(
                skill_name=skill_name,
                context=context,
                request_manifest_count=request_manifest_count,
            )
            exc = SkillManifestSnapshotMissingError(
                "Skill manifest snapshot is missing. invoke_skill requires the same request-scoped Skill snapshot "
                "that was exposed to the model by SkillContextFilter."
            )
            return _error(str(exc), exc.error_code)

    if admitted is None:
        if profile.enabled:
            snapshot = resolve_processor_visible_skills(
                manifests.values(),
                profile,
                active_paths=extract_active_skill_paths(context),
            )
        else:
            # Tool invocation may be explicitly allowed even if catalog disclosure is off.
            snapshot = resolve_skill_manifests(manifests.values())

    if snapshot.conflicts:
        return _error(
            "동일 우선순위의 중복 Skill 이름이 있어 자동 실행할 수 없습니다.",
            "skill_name_conflict",
        )

    selected_manifest = snapshot.get(skill_name)
    if selected_manifest is None:
        return _error(f"Skill not found in request-scoped snapshot: {skill_name}", "skill_not_found")
    body_load_start = time.perf_counter()
    body_loaded_from_lazy_source = selected_manifest.body is None
    try:
        loaded_manifest = await ensure_skill_body_loaded(
            selected_manifest,
            db=context.get("db"),
            user_id=user_id,
            request_metadata=_request_metadata_from_context(context),
        )
    except SkillBodyLoadError as exc:
        return _error(str(exc), exc.error_code)
    record_performance_budget_probe(
        logger,
        budget_name="invoke_skill_body_chars",
        duration_ms=(time.perf_counter() - body_load_start) * 1000,
        extra_fields={
            "skill_name": skill_name,
            "skill_body_chars": len(loaded_manifest.body or ""),
            "skill_body_lazy_loaded": body_loaded_from_lazy_source,
            "source_kind": str(loaded_manifest.source_kind),
        },
    )
    snapshot.skills[skill_name] = loaded_manifest

    agent_registry = await _agent_registry_for(loaded_manifest, context)
    service = SkillExecutionService(
        user_id=user_id,
        skill_snapshot=snapshot,
        processor_skill_profile=profile,
        agent_registry=agent_registry,
        processor_agent_profile=_agent_profile_from_context(context),
    )
    try:
        result = service.invoke(
            SkillInvocationRequest(
                skill_name=skill_name,
                args=str(params.get("args") or ""),
                user_id=user_id,
                session_id=context.get("session_id"),
                processor_id=context.get("processor_id") or context.get("current_processor_id"),
                allow_fork=bool(params.get("allow_fork", False)),
                request_metadata=_request_metadata_from_context(context),
            )
        )
    except LookupError as exc:
        return _error(str(exc), "skill_not_found")
    except PermissionError as exc:
        return _error(str(exc), "skill_permission_denied")
    except SkillExecutionError as exc:
        return _error(str(exc), getattr(exc, "error_code", "skill_execution_error"))

    # A `fork_ready` result is a handoff payload, not an answer. Run it here, in
    # the handler, so core/skills/execution.py stays runtime-neutral (no db, no
    # orchestrator, no side effects) as its module contract promises.
    fork_run = None
    if result.status == "fork_ready" and agent_registry is not None:
        try:
            fork_run = await _run_fork(result, registry=agent_registry, context=context)
        except ForkRunError as exc:
            return _error(str(exc), getattr(exc, "error_code", "fork_run_failed"))
        if fork_run is not None and not fork_run.succeeded:
            return _error(fork_run.error or "Forked agent failed", fork_run.error_code or "fork_run_failed")

    fork_completed = fork_run is not None and fork_run.succeeded
    final_status = "fork_completed" if fork_completed else result.status

    skill_invocation_metadata = {
        "event_type": "skill_invoked",
        "skill_name": result.skill_name,
        "status": final_status,
        "execution_mode": result.execution_mode,
        "source_kind": result.metadata.get("source_kind") if isinstance(result.metadata, dict) else None,
        "body_loaded": result.metadata.get("body_loaded") if isinstance(result.metadata, dict) else None,
    }
    result_metadata = dict(result.metadata or {})
    result_metadata["skill_invocation"] = skill_invocation_metadata
    result_metadata.setdefault("canonical_turn_transcript_hint", "skill_input_injection")
    # Inline Skill expansion is a synthetic model-context input, not a new
    # owner/user ingress.  Compaction may summarize it, but must not promote the
    # expanded Skill body to the turn's original_user_prompt.
    result_metadata.setdefault("exclude_from_compaction_original_user_prompt", True)
    result_metadata.setdefault("input_injection_owner", "skill")
    result_metadata.setdefault("is_meta", True)
    result_metadata.setdefault("visibility", "model_context")
    result_metadata.setdefault("user_visible_projection", False)

    if fork_completed:
        result_metadata["fork_run"] = fork_run.as_metadata()
        # The flags above describe a Skill body being injected as model context.
        # A fork result is not that — it is an ordinary tool result carrying the
        # worker's answer, and the Skill body it was built from must not reach the
        # parent at all. Leaking it back would undo the isolation the fork bought.
        for inline_only in (
            "canonical_turn_transcript_hint",
            "exclude_from_compaction_original_user_prompt",
            "input_injection_owner",
            "is_meta",
            "visibility",
            "user_visible_projection",
        ):
            result_metadata.pop(inline_only, None)

    payload = {
        "success": True,
        "skill_name": result.skill_name,
        "status": final_status,
        "execution_mode": result.execution_mode,
        "content": fork_run.output if fork_completed else result.content,
        "allowed_tools": result.allowed_tools,
        "model": result.model,
        "effort": result.effort,
        "metadata": result_metadata,
    }
    if result.status == "inline_ready":
        # Claude Code SkillTool returns `newMessages`; KAIT's equivalent
        # recursion seam is INPUT_INJECTION. The tool_result still closes the
        # tool call, then the expanded Skill body is appended as a user message
        # for the next LLM micro-step.
        return {
            "__type__": "INPUT_INJECTION",
            **payload,
            "text": result.content or "",
            "user_message": result.content or "",
            "inject_as": "user",
            "end_current_turn": False,
        }
    return payload
