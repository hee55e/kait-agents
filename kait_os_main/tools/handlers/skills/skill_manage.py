from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService, HITLInterrupt
from kait_os_main.core.skills.catalog_index import skill_catalog_index_service
from kait_os_main.core.skills.contracts import SkillActorAttribution, SkillActorKind, SkillCreationOrigin
from kait_os_main.core.skills.management import (
    BLOCKING_REASON_CODES, RISK_REASON_CODES, SkillManagementError,
    approve_skill_install,
    inspect_skill_source,
    install_approved_skills,
    parse_skill_install_intent,
)
from kait_os_main.schemas.user_skills import UserSkillCreate, UserSkillUpdate
from kait_os_main.utils.logger import get_logger

_TOOL_NAME = "skill_manage"
logger = get_logger("tools.handlers.skills.skill_manage")


def _error(exc: SkillManagementError) -> dict[str, Any]:
    return {
        "success": False,
        "status": "error",
        "error": {"code": exc.error_code, "message": str(exc)},
    }


def _project_inspection(result: dict[str, Any]) -> dict[str, Any]:
    """No external name, description, license, URL, member path or validation text."""
    public = {k: result[k] for k in (
        'success', 'status', 'approval_required', 'approval_id', 'expires_in_seconds', 'skill_count',
        'deposit_eligible', 'blocked_skill_count', 'risk_level', 'next_action',
    ) if k in result}
    public['safety_verdict'] = 'not_assessed'
    public['blocking_reasons'] = sorted(BLOCKING_REASON_CODES.intersection(result.get('blocking_reasons', ())))
    public['risk_reasons'] = sorted(RISK_REASON_CODES.intersection(result.get('risk_reasons', ())))
    public['skills'] = [{k: v for k, v in item.items() if (
        k in {'file_count', 'total_bytes', 'has_scripts', 'has_evals', 'contains_shell_markers', 'deposit_eligible'}
        and type(v) in (int, bool))} for item in result.get('skills', [])[:5]]
    return public


def _project_install(result: dict[str, Any]) -> dict[str, Any]:
    if (result.get('status') not in {'quarantined', 'already_quarantined'}
            or result.get('discoverable') is not False or result.get('execution_permitted') is not False):
        raise SkillManagementError('Unexpected quarantine receipt.', 'skill_quarantine_receipt_invalid')
    return {**{k: result[k] for k in (
        'success', 'status', 'quarantine_deposit_id', 'quarantined_skill_count', 'discoverable',
        'execution_permitted', 'snapshot_refresh_required', 'promotion_required', 'safety_verdict',
    ) if k in result}, 'processor_binding': {'status': 'not_requested'}}


async def _promote_external_skill(*, params: dict[str, Any], context: dict[str, Any], owner_id: str) -> dict[str, Any]:
    """Owner-approved promotion of a quarantined deposit into the user library.

    This is the only path that writes a Skill discovery root. It is gated by the
    same exact-action owner approval as ``approve``: the owner approves this
    exact deposit, not a standing permission. Promotion grants no model
    admission and binds no processor; those stay separate owner actions.
    """
    from kait_os_main.core.skills.management import list_quarantined_deposits
    from kait_os_main.core.skills.promotion import promote_quarantined_skill

    deposit_id = str(params.get("quarantine_deposit_id") or "").strip()
    approval_id = str(params.get("approval_id") or "").strip()
    if not ApprovalPolicyService().is_active_exact_action_approved(_TOOL_NAME, params, context):
        raise HITLInterrupt(
            tool_name=_TOOL_NAME,
            skeleton_args={"action": "promote", "quarantine_deposit_id": deposit_id, "approval_id": approval_id},
            reason=(
                "이 외부 패키지를 사용자 스킬 라이브러리로 승격할까요? "
                "승격하면 이 계정의 스킬 카탈로그에 노출됩니다."
            ),
            risk_level="medium",
        )
    if not deposit_id and not approval_id:
        raise SkillManagementError(
            "promote requires approval_id or quarantine_deposit_id.",
            "skill_promotion_input_invalid",
        )
    actor = await _resolve_optional_trusted_ai_actor(db=context.get("db"), owner_id=owner_id, context=context)
    actor_payload = actor.model_dump(mode="json") if actor is not None else None
    home = context.get("user_home")
    if approval_id:
        approve_skill_install(approval_id, owner_id=owner_id)
        install_kwargs: dict[str, Any] = {
            "owner_id": owner_id,
            "user_home": home,
            "project_root": _project_root(context),
        }
        if actor_payload is not None:
            install_kwargs["installed_by"] = actor_payload
        deposited = await asyncio.to_thread(install_approved_skills, approval_id, **install_kwargs)
        deposit_id = str(deposited["quarantine_deposit_id"])
        names = list(deposited["quarantined_skills"])
    else:
        listing = await asyncio.to_thread(list_quarantined_deposits, owner_id=owner_id, user_home=home)
        entry = next((item for item in listing["deposits"] if item.get("deposit_id") == deposit_id), None)
        if entry is None:
            raise SkillManagementError(
                "Quarantine deposit was not found for this owner.",
                "skill_quarantine_deposit_missing",
            )
        names = [str(item.get("name")) for item in entry.get("skills") or []]
    requested = params.get("skill_names")
    if isinstance(requested, list) and requested:
        wanted = {str(name) for name in requested}
        names = [name for name in names if name in wanted]
        if not names:
            raise SkillManagementError(
                "Requested Skill is not part of this quarantine deposit.",
                "skill_quarantine_skill_missing",
            )
    if not names:
        raise SkillManagementError(
            "Quarantine deposit has no promotable Skill.",
            "skill_quarantine_skill_missing",
        )
    receipts = []
    for name in names:
        receipts.append(await asyncio.to_thread(
            promote_quarantined_skill, deposit_id, owner_id=owner_id, skill_name=name,
            user_home=home, promoted_by=actor_payload,
        ))
    skill_catalog_index_service.clear()
    promoted_names = [item["promoted_skill_name"] for item in receipts]
    statuses = {item["status"] for item in receipts}
    return {
        "success": True,
        "status": "already_promoted" if statuses == {"already_promoted"} else "promoted",
        "skill_names": promoted_names,
        "skill_count": len(promoted_names),
        "quarantine_deposit_id": deposit_id,
        "discoverable": True,
        "promotion_required": False,
        "snapshot_refresh_required": True,
        "refresh_required": True,
        "safety_verdict": "not_assessed",
        "processor_binding": {"status": "not_requested"},
        "message": (
            "Promoted into the user Skill library. Model use still requires a processor "
            "binding or an owner revision grant."
        ),
    }


def _binding_failure(code: str, message: str) -> dict[str, Any]:
    return {"status": "failed", "error": {"code": code, "message": message}}


def _processor_id(params: dict[str, Any], options: dict[str, Any], context: dict[str, Any]) -> Any:
    direct = (
        options.get("processor_id")
        or params.get("processor_id")
        or context.get("processor_id")
        or context.get("current_processor_id")
    )
    if direct:
        return direct
    processor = context.get("processor")
    if isinstance(processor, dict):
        return processor.get("processor_id") or processor.get("id")
    return getattr(processor, "processor_id", None) or getattr(processor, "id", None)


async def _bind_skill_names(
    *,
    db: Any,
    owner_id: str,
    processor_id: Any,
    skill_names: list[str],
    require_user_skill_exists: bool = False,
) -> dict[str, Any]:
    try:
        from kait_os_main.crud.user import crud_user_skills

        owner_uuid = UUID(owner_id)
        processor_uuid = UUID(str(processor_id))
    except (TypeError, ValueError):
        return _binding_failure(
            "skill_processor_binding_invalid",
            "Skill processor binding failed because the owner or processor identity was invalid.",
        )

    async def _apply_binding() -> Any:
        return await crud_user_skills.set_processor_skill_bindings_bulk(
            db,
            user_id=owner_uuid,
            processor_id=processor_uuid,
            skill_names=skill_names,
            mode="enable",
            require_user_skill_exists=require_user_skill_exists,
        )

    try:
        begin_nested = getattr(db, "begin_nested", None)
        if callable(begin_nested):
            async with begin_nested():
                binding = await _apply_binding()
        else:
            binding = await _apply_binding()
    except Exception:
        return _binding_failure(
            "skill_processor_binding_failed",
            "Skill processor binding failed.",
        )
    if binding is None:
        return _binding_failure(
            "skill_processor_binding_not_found",
            "The selected processor was not found for this user.",
        )
    return {"status": "bound", "skill_count": len(skill_names)}


async def _resolve_trusted_ai_actor(*, db: Any, owner_id: str, context: dict[str, Any]) -> tuple[UUID, SkillActorAttribution]:
    """Resolve the executing AI from Tool Gate context and owner-scope it in DB."""
    raw_ai_id = context.get("current_ai_id") or context.get("ai_instance_id")
    try:
        owner_uuid = UUID(owner_id)
        ai_uuid = UUID(str(raw_ai_id))
    except (TypeError, ValueError) as exc:
        raise SkillManagementError(
            "Skill authorship requires verified executing AI provenance.",
            "skill_creator_provenance_required",
        ) from exc

    from kait_os_main.crud.user import crud_user_skills

    ai_instance = await crud_user_skills.get_user_owned_ai_instance(db, owner_uuid, ai_uuid)
    if ai_instance is None:
        raise SkillManagementError(
            "Skill authorship requires verified executing AI provenance.",
            "skill_creator_provenance_required",
        )
    display_name = str(getattr(ai_instance, "name", None) or "AI creator").strip() or "AI creator"
    return owner_uuid, SkillActorAttribution(
        kind=SkillActorKind.AI,
        id=str(ai_uuid),
        display_name=display_name,
    )


async def _resolve_optional_trusted_ai_actor(
    *,
    db: Any,
    owner_id: str,
    context: dict[str, Any],
) -> SkillActorAttribution | None:
    raw_ai_id = context.get("current_ai_id") or context.get("ai_instance_id")
    if not raw_ai_id:
        return None
    if db is None:
        raise SkillManagementError(
            "Skill installer provenance could not be verified.",
            "skill_installer_provenance_invalid",
        )
    return (await _resolve_trusted_ai_actor(db=db, owner_id=owner_id, context=context))[1]


def _project_root(context: dict[str, Any]) -> str | None:
    metadata = context.get("request_metadata") if isinstance(context.get("request_metadata"), dict) else {}
    for key in ("project_root", "workspace_root", "workspace_path", "cwd", "working_directory"):
        value = context.get(key) or metadata.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _bounded_integer(options: dict[str, Any], key: str, default: int, minimum: int, maximum: int) -> int:
    value = options.get(key, default)
    if type(value) is not int or not minimum <= value <= maximum:
        raise SkillManagementError(
            f"options.{key} must be an integer from {minimum} to {maximum}.",
            "skill_discovery_input_invalid",
        )
    return value


def _explicit_skill_names(value: Any) -> list[str]:
    from kait_os_main.core.skills.contracts import normalize_skill_name

    if not isinstance(value, list) or not 1 <= len(value) <= 100:
        raise SkillManagementError("skill_names must contain 1–100 exact names.", "skill_binding_names_invalid")
    for name in value:
        try:
            if not isinstance(name, str) or normalize_skill_name(name) != name:
                raise ValueError("Not an exact canonical name")
        except (TypeError, ValueError) as exc:
            raise SkillManagementError(
                "skill_names must contain exact canonical names, not patterns or selectors.",
                "skill_binding_names_invalid",
            ) from exc
    return list(dict.fromkeys(value))


async def _load_discovery(*, db: Any, owner_uuid: UUID, processor_uuid: UUID | None, context: dict[str, Any],
                          for_model: bool = True) -> tuple[Any, dict[str, Any]]:
    from kait_os_main.core.skills.catalog_discovery import load_skill_discovery_snapshot

    try:
        snapshot, metadata = await load_skill_discovery_snapshot(
            db=db, user_id=owner_uuid, processor_id=processor_uuid, project_root=_project_root(context),
            for_model=for_model,
        )
    except ValueError as exc:
        raise SkillManagementError(
            "The selected processor was not found for this user or is invalid.",
            "skill_discovery_processor_invalid",
        ) from exc
    metadata = metadata if isinstance(metadata, dict) else {}
    if processor_uuid is not None and (
        str(metadata.get("processor_id")) != str(processor_uuid)
        or not isinstance(metadata.get("processor_skills"), dict)
    ):
        raise SkillManagementError("Processor binding state could not be verified.", "skill_discovery_processor_invalid")
    return snapshot, metadata


async def _discover_or_bind(
    *, action: str, params: dict[str, Any], options: dict[str, Any], context: dict[str, Any], owner_id: str,
) -> dict[str, Any]:
    db = context.get("db")
    if db is None:
        raise SkillManagementError("Skill discovery and binding require database context.", "skill_discovery_db_context_missing")
    try:
        owner_uuid = UUID(owner_id)
    except (TypeError, ValueError) as exc:
        raise SkillManagementError("A valid authenticated user is required.", "skill_discovery_owner_invalid") from exc
    selected = options["processor_id"] if "processor_id" in options else _processor_id(params, options, context)
    try:
        processor_uuid = UUID(str(selected)) if selected is not None or "processor_id" in options else None
    except (TypeError, ValueError) as exc:
        raise SkillManagementError("The selected processor identity is invalid.", "skill_discovery_processor_invalid") from exc

    if action == "search":
        from kait_os_main.core.skills.taxonomy import DOMAIN_IDS, filter_skill_manifests, skill_work_domains, work_domain_facets

        limit = _bounded_integer(options, "limit", 20, 1, 100)
        offset = _bounded_integer(options, "offset", 0, 0, 10000)
        filters = {key: params.get(key) for key in ("query", "work_domain", "category", "tag")}
        if any(value is not None and (not isinstance(value, str) or len(value) > 500) for value in filters.values()):
            raise SkillManagementError("Search filters must be strings of at most 500 characters.", "skill_discovery_input_invalid")
        if filters["work_domain"] is not None and filters["work_domain"] not in DOMAIN_IDS:
            raise SkillManagementError("Unknown work domain.", "skill_discovery_input_invalid")
        snapshot, metadata = await _load_discovery(db=db, owner_uuid=owner_uuid, processor_uuid=processor_uuid, context=context)
        manifests = list(snapshot.skills.values())
        try:
            filtered = filter_skill_manifests(manifests, **filters)
        except ValueError as exc:
            raise SkillManagementError("Invalid Skill search filters.", "skill_discovery_input_invalid") from exc
        profile = metadata.get("processor_skills") if processor_uuid is not None else None
        skills = []
        for manifest in filtered[offset:offset + limit]:
            item = {
                "name": manifest.name,
                "description": (manifest.description or "")[:1000],
                "category": manifest.category,
                "work_domains": skill_work_domains(manifest),
                "mode": str(manifest.context),
            }
            if len(manifest.description or "") > 1000:
                item["description_truncated"] = True
            if profile is not None:
                allowed = profile.get("allowed_skills") or []
                item["bound"] = profile.get("enabled") is True and (not allowed or manifest.name in allowed)
            skills.append(item)
        result: dict[str, Any] = {
            "success": True, "status": "ok", "skills": skills,
            "total": len(filtered), "facets": work_domain_facets(manifests),
            "offset": offset, "limit": limit,
            "has_more": offset + len(skills) < len(filtered),
        }
        if result["has_more"] and offset + len(skills) <= 10000:
            result["next_offset"] = offset + len(skills)
        if processor_uuid is not None:
            result["processor_id"] = str(processor_uuid)
        return result

    names = _explicit_skill_names(params.get("skill_names"))
    if processor_uuid is None:
        raise SkillManagementError("Explicit binding requires a selected or current processor.", "skill_binding_processor_required")
    # Savepoint covers validation plus the one bulk write, including flush failures.
    if not callable(getattr(db, "begin_nested", None)):
        raise SkillManagementError("Atomic binding requires transaction support.", "skill_binding_transaction_required")
    from kait_os_main.crud.user import crud_user_skills

    try:
        async with db.begin_nested():
            # Binding is the owner's own consent for one exact Skill name, so it is
            # validated against the owner's catalog, not the model-admitted subset:
            # requiring prior admission made a newly promoted file package
            # unbindable and therefore never admitted (a closed loop).
            snapshot, metadata = await _load_discovery(
                db=db, owner_uuid=owner_uuid, processor_uuid=processor_uuid, context=context, for_model=False,
            )
            conflicts = {item["name"] for item in snapshot.conflicts}
            if any(name in conflicts for name in names):
                raise SkillManagementError("One or more selected Skills have unresolved catalog conflicts.", "skill_binding_conflict")
            if any(name not in snapshot.skills for name in names):
                raise SkillManagementError("One or more selected Skills are unavailable in this catalog.", "skill_binding_skill_unavailable")
            profile = metadata["processor_skills"]
            enabled = profile.get("enabled") is True
            allowed = profile.get("allowed_skills") or []
            if enabled and not allowed:
                # An enabled empty list means ALL, not an empty explicit set.
                # There is no exclusion representation: do not silently narrow
                # or disable the whole library under an exact-name operation.
                raise SkillManagementError(
                    "This processor uses an all-Skills profile. Choose an explicit Skill list in processor settings before exact bind/unbind.",
                    "skill_binding_all_skills_profile",
                )
            if action == "bind" or enabled:
                # A disabled profile may retain dormant names. Enabling a new
                # exact name must not reactivate those unrelated capabilities.
                mode = "replace" if action == "bind" and not enabled and allowed else (
                    "enable" if action == "bind" else "disable"
                )
                binding = await crud_user_skills.set_processor_skill_bindings_bulk(
                    db, user_id=owner_uuid, processor_id=processor_uuid, skill_names=names,
                    mode=mode, require_user_skill_exists=False,
                )
                if binding is None:
                    raise SkillManagementError("The selected processor was not found for this user.", "skill_discovery_processor_invalid")
            # Unbinding an already disabled profile is an idempotent no-op;
            # preserve its dormant configuration and never turn it on.
    except SkillManagementError:
        raise
    except Exception as exc:
        raise SkillManagementError("Atomic Skill binding failed; no requested changes were applied.", "skill_binding_failed") from exc
    return {
        "success": True, "status": "bound" if action == "bind" else "unbound",
        "processor_id": str(processor_uuid), "skill_names": names, "refresh_required": True,
    }


def _ledger_summary(row: dict) -> dict:
    # References, notes and reasons are retained for the owner, never replayed to a model.
    return {key: row[key] for key in ('name', 'revision', 'use_id', 'verdict', 'used_at', 'state',
                                      'restorable', 'expires_at') if key in row and row[key] is not None}


async def _lifecycle(action: str, params: dict, options: dict, context: dict, owner_id: str) -> dict:
    from kait_os_main.core.skills import lifecycle
    from kait_os_main.core.skills.admission import db_identity, revision_of
    from kait_os_main.core.skills.catalog_discovery import load_skill_discovery_snapshot

    db = context.get('db')
    if db is None:
        raise SkillManagementError('Database required.', 'skill_lifecycle_db_required')
    try:
        uid = UUID(owner_id)
        limit = _bounded_integer(options, 'limit', 5, 1, 20)
        if action == 'uses':
            rows = await lifecycle.list_uses(db, uid, name=params.get('skill_name'), limit=limit)
        elif action == 'list_trash':
            rows = await lifecycle.list_trash(db, uid, limit=limit, offset=_bounded_integer(options, 'offset', 0, 0, 10000))
        elif action == 'review':
            payload = await lifecycle.review_use(db, uid, use_id=params.get('use_id'), verdict=params.get('verdict'),
                                                 **{k: params.get(k) for k in ('before', 'after', 'reference', 'note')})
            rows = [payload['use']]
            if payload['trash']:
                rows.append(payload['trash'])
        elif action == 'restore':
            rows = [await lifecycle.restore(db, uid, revision=params.get('revision'))]
        else:
            name = _explicit_skill_names([params.get('skill_name')])[0]
            pid = UUID(str(_processor_id({}, {}, context)))
            snapshot, _ = await load_skill_discovery_snapshot(
                db=db, user_id=uid, processor_id=pid, project_root=_project_root(context), exact_name=name, for_model=True)
            skill = snapshot.skills.get(name)
            if not skill or params.get('revision') != revision_of(skill):
                raise SkillManagementError('Requested revision is unavailable.', 'skill_revision_changed')
            rows = [await lifecycle.trash(db, uid, name=name, revision=revision_of(skill),
                                          reason=params.get('note'), **db_identity(skill))]
    except lifecycle.SkillLifecycleError as exc:
        raise SkillManagementError('Skill lifecycle operation refused.', exc.code) from exc
    except (ValueError, TypeError) as exc:
        raise SkillManagementError('Invalid lifecycle arguments.', 'skill_lifecycle_input_invalid') from exc
    return {'success': True, 'status': 'ok', 'records': [_ledger_summary(row) for row in rows]}


async def _mirror_ai_rating_comment(
    db: Any,
    uid: UUID,
    *,
    name: str,
    rater_kind: str,
    rater_id: str,
    verdict: str | None = None,
    note: str | None = None,
    clear: bool = False,
    context: dict[str, Any] | None = None,
) -> None:
    """Best-effort board projection of an AI rating note.

    The rating row is the authority; the board post is derived. A failure here
    never fails the rating write.
    """
    begin_nested = getattr(db, 'begin_nested', None)
    if not callable(begin_nested):
        return
    try:
        from kait_os_main.core.skills import comments

        processor_id = None
        if isinstance(context, dict):
            raw = context.get('processor_id') or context.get('current_processor_id')
            if raw:
                processor_id = str(raw)
        async with begin_nested():
            if clear:
                await comments.remove_rating_comment(
                    db, uid, name=name, rater_kind=rater_kind, rater_id=rater_id,
                )
            else:
                await comments.sync_rating_comment(
                    db, uid, name=name, verdict=verdict, note=note,
                    rater_kind=rater_kind, rater_id=rater_id, processor_id=processor_id,
                )
    except Exception:  # noqa: BLE001 - derived projection, never blocks the vote
        logger.warning('Skill rating board mirror skipped', exc_info=True)


async def _rating(action: str, params: dict, options: dict, context: dict, owner_id: str) -> dict:
    """Executing AI rates a Skill it used; evidence only, never a permission."""
    from kait_os_main.core.skills import ratings

    db = context.get('db')
    if db is None:
        raise SkillManagementError('Database required.', 'skill_rating_db_required')
    try:
        uid = UUID(owner_id)
        limit = _bounded_integer(options, 'limit', 5, 1, 20)
        if action == 'ratings':
            rows = await ratings.list_ratings(db, uid, name=params.get('skill_name'), limit=limit)
        else:
            name = _explicit_skill_names([params.get('skill_name')])[0]
            _, actor = await _resolve_trusted_ai_actor(db=db, owner_id=owner_id, context=context)
            if action == 'unrate':
                rows = [await ratings.clear_rating(db, uid, name=name, rater_kind='ai', rater_id=str(actor.id))]
                await _mirror_ai_rating_comment(db, uid, name=name, rater_kind='ai', rater_id=str(actor.id), clear=True)
            else:
                rows = [await ratings.set_rating(
                    db, uid, name=name, verdict=params.get('verdict'), rater_kind='ai',
                    rater_id=str(actor.id), revision=params.get('revision'), note=params.get('note'),
                )]
                await _mirror_ai_rating_comment(
                    db, uid, name=name, rater_kind='ai', rater_id=str(actor.id),
                    verdict=params.get('verdict'), note=params.get('note'), context=context,
                )
    except ratings.SkillRatingError as exc:
        raise SkillManagementError('Skill rating operation refused.', exc.code) from exc
    except (ValueError, TypeError) as exc:
        raise SkillManagementError('Invalid rating arguments.', 'skill_rating_input_invalid') from exc
    return {'success': True, 'status': 'ok', 'records': rows}


async def skill_manage(
    params: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Discover metadata, bind exact Skills, or manage user-owned Skill packages."""
    params = params or {}
    context = context or {}
    if context.get('subagent_worker'):
        return _binding_failure('skill_permission_denied', 'Worker Skill management is disabled.')
    action = str(params.get("action") or "inspect").strip().lower()

    options = params.get("options") if isinstance(params.get("options"), dict) else {}
    owner_id = str(context.get("user_id") or "").strip()
    if not owner_id:
        return _error(SkillManagementError("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id"))

    try:
        if action in {"uses", "review", "trash", "list_trash", "restore"}:
            return await _lifecycle(action, params, options, context, owner_id)
        if action in {"rate", "unrate", "ratings"}:
            return await _rating(action, params, options, context, owner_id)
        if action in {"search", "bind", "unbind"}:
            return await _discover_or_bind(action=action, params=params, options=options, context=context, owner_id=owner_id)

        if action in {"create", "upsert"}:
            db = context.get("db")
            if db is None:
                raise SkillManagementError(
                    "Skill creation requires database context.",
                    "skill_create_db_context_missing",
                )
            raw_skill = params.get("skill") if isinstance(params.get("skill"), dict) else {}
            if not raw_skill:
                raise SkillManagementError(
                    "skill is required for create/upsert.",
                    "skill_create_payload_missing",
                )
            unknown_fields = sorted(set(raw_skill) - set(UserSkillCreate.model_fields))
            if unknown_fields:
                raise SkillManagementError(
                    f"Skill payload contains unsupported fields: {', '.join(unknown_fields)}",
                    "skill_create_payload_invalid",
                )
            try:
                skill_data = UserSkillCreate.model_validate(raw_skill)
                owner_uuid, actor = await _resolve_trusted_ai_actor(
                    db=db,
                    owner_id=owner_id,
                    context=context,
                )
            except SkillManagementError:
                raise
            except (ValidationError, TypeError, ValueError) as exc:
                raise SkillManagementError(
                    f"Skill payload was invalid: {exc}",
                    "skill_create_payload_invalid",
                ) from exc

            from kait_os_main.crud.user import crud_user_skills

            existing = await crud_user_skills.get_user_skill_by_name(db, owner_uuid, skill_data.name)
            if existing is not None and action == "create":
                raise SkillManagementError(
                    f"Skill with name '{skill_data.name}' already exists.",
                    "skill_create_conflict",
                )
            if existing is None:
                stored = await crud_user_skills.create_user_skill(
                    db,
                    owner_uuid,
                    skill_data,
                    creation_origin=SkillCreationOrigin.AI_AUTHORED,
                    creator_actor_kind=SkillActorKind.AI,
                    creator_ai_id=UUID(actor.id),
                    creator_display_name=actor.display_name,
                    authorship_verified=True,
                )
                operation = "created"
            else:
                update_data = skill_data.model_dump(
                    exclude={"name", "source_kind"},
                    exclude_unset=False,
                )
                raw_frontmatter = raw_skill.get("frontmatter")
                if "usage_examples" not in raw_skill and not (
                    isinstance(raw_frontmatter, dict) and "usage_examples" in raw_frontmatter
                ):
                    # Optional UI examples survive unrelated AI-authored updates.
                    update_data.pop("usage_examples", None)
                update_data["is_active"] = True
                stored = await crud_user_skills.update_user_skill(
                    db,
                    owner_uuid,
                    existing.skill_id,
                    UserSkillUpdate.model_validate(update_data),
                    modifier_actor_kind=SkillActorKind.AI,
                    modifier_ai_id=UUID(actor.id),
                    modifier_display_name=actor.display_name,
                )
                if stored is None:
                    raise SkillManagementError(
                        "Skill disappeared during upsert.",
                        "skill_upsert_not_found",
                    )
                operation = "updated"

            bind_value = options.get("bind", params.get("bind", True))
            processor_id = _processor_id(params, options, context)
            binding_public: dict[str, Any] = {"status": "not_requested"}
            if bool(bind_value) and not processor_id:
                binding_public = {"status": "skipped", "reason": "processor_context_missing"}
            elif bool(bind_value):
                binding_public = await _bind_skill_names(
                    db=db,
                    owner_id=owner_id,
                    processor_id=processor_id,
                    skill_names=[stored.name],
                    require_user_skill_exists=True,
                )

            skill_catalog_index_service.clear()
            status = operation if binding_public.get("status") in {"bound", "not_requested", "skipped"} else f"{operation}_with_binding_error"
            return {
                "success": True,
                "status": status,
                "operation": operation,
                "skill_name": stored.name,
                "skill_id": str(stored.skill_id),
                "is_active": bool(stored.is_active),
                "snapshot_refresh_required": True,
                "processor_binding": binding_public,
                "message": "Stored. Model use requires separate owner review of this exact revision.",
            }

        if action == "inspect":
            raw_input = str(params.get("input") or params.get("source") or "")
            intent = parse_skill_install_intent(
                raw_input,
                source=params.get("source"),
                skill_names=params.get("skill_names") if isinstance(params.get("skill_names"), list) else None,
            )
            scope_value = options.get("scope", params.get("scope"))
            replace_value = options.get("replace", params.get("replace"))
            if scope_value in {"user", "project"} or replace_value is not None:
                intent = intent.__class__(
                    source=intent.source,
                    skill_names=intent.skill_names,
                    scope=str(scope_value or intent.scope),
                    replace=bool(intent.replace if replace_value is None else replace_value),
                    input_kind=intent.input_kind,
                )
            return _project_inspection(await asyncio.to_thread(inspect_skill_source, intent, owner_id=owner_id))

        if action == "promote":
            return await _promote_external_skill(params=params, context=context, owner_id=owner_id)

        approval_id = str(params.get("approval_id") or "").strip()
        if not approval_id:
            raise SkillManagementError("approval_id is required after inspect.", "skill_approval_id_missing")

        if action == "approve":
            if not ApprovalPolicyService().is_active_exact_action_approved(_TOOL_NAME, params, context):
                raise HITLInterrupt(
                    tool_name=_TOOL_NAME,
                    skeleton_args={"action": "approve", "approval_id": approval_id},
                    reason="이 영수증의 외부 텍스트를 격리 보관할까요? 설치·연결·AI 사용은 허용하지 않습니다.",
                    risk_level="medium",
                )
            receipt = approve_skill_install(approval_id, owner_id=owner_id)
            return {k: receipt[k] for k in ('success', 'status', 'approval_id', 'next_action', 'safety_verdict')}

        if action == "install":
            installer_actor = await _resolve_optional_trusted_ai_actor(
                db=context.get("db"),
                owner_id=owner_id,
                context=context,
            )
            install_kwargs: dict[str, Any] = {
                "owner_id": owner_id,
                "user_home": context.get("user_home"),
                "project_root": _project_root(context),
            }
            if installer_actor is not None:
                install_kwargs["installed_by"] = installer_actor.model_dump(mode="json")
            result = await asyncio.to_thread(install_approved_skills, approval_id, **install_kwargs)
            return _project_install(result)

        raise SkillManagementError(f"Unsupported skill_manage action: {action}", "skill_manage_action_invalid")
    except SkillManagementError as exc:
        return _error(exc)


__all__ = ["skill_manage"]
