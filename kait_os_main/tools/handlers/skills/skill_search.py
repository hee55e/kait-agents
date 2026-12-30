"""Small, explicitly requested search result. Never a binding or an activation."""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from kait_os_main.core.context.filters.system_prompt_parts.base.skill_context_filter import extract_active_skill_paths
from kait_os_main.core.skills.admission import filter_library, revision_of
from kait_os_main.core.skills.catalog_discovery import load_skill_discovery_snapshot, skill_discovery_metadata
from kait_os_main.core.skills.contracts import ProcessorSkillProfile
from kait_os_main.core.skills.resolver import resolve_processor_visible_skills
from kait_os_main.core.skills.taxonomy import DOMAIN_IDS, skill_work_domains
from kait_os_main.tools.handlers.skills.skill_manage import _processor_id, _project_root

logger = logging.getLogger(__name__)

_SCOPES = ('catalog', 'bound')


def _failure(code: str) -> dict:
    return {'success': False, 'status': 'error', 'error': {'code': code, 'message': 'Skill discovery unavailable.'}}


async def _full_catalog_allowed(context: dict[str, Any]) -> bool:
    """Connector policy SKILLS_CONFIG.allow_full_catalog_search (default true).

    Read through the shared config provider so the user env row, the process
    env var and the typed default resolve in one place. An unreadable policy
    fails closed to the bound lane instead of widening discovery.
    """
    try:
        from kait_os_main.services.system.config_provider import load_skills_config

        config = await load_skills_config(context)
        return bool(getattr(config, 'allow_full_catalog_search', True))
    except Exception as exc:  # noqa: BLE001 - policy read failure never widens scope
        logger.info('Skill search catalog scope unavailable (%s)', type(exc).__name__)
        return False


async def skill_search(params: dict[str, Any] | None = None, context: dict[str, Any] | None = None) -> dict:
    args = params or {}
    context = context or {}
    if context.get('subagent_worker'):
        return _failure('skill_search_not_bound')
    query = args.get('query')
    source = args.get('source', 'library')
    limit = args.get('limit', 3)
    domain = args.get('work_domain')
    scope_arg = args.get('scope')
    if (set(args) - {'query', 'source', 'limit', 'work_domain', 'scope'} or not isinstance(query, str)
            or not 1 <= len(query) <= 500 or not query.strip() or type(limit) is not int or not 1 <= limit <= 5
            or source not in ('external', 'library') or (domain is not None and (
                source == 'external' or not isinstance(domain, str) or domain not in DOMAIN_IDS))
            or (scope_arg is not None and (source == 'external' or scope_arg not in _SCOPES))):
        return _failure('skill_search_input_invalid')
    db = context.get('db')
    if db is None:
        return _failure('skill_search_db_required')
    try:
        user_id = UUID(str(context.get('user_id')))
        pid = UUID(str(_processor_id({}, {}, context)))
        scope = dict(db=db, user_id=user_id, processor_id=pid, project_root=_project_root(context))
        if source == 'external':
            metadata = await skill_discovery_metadata(**scope)
        else:
            catalog_allowed = await _full_catalog_allowed(context)
            if scope_arg == 'catalog' and not catalog_allowed:
                return _failure('skill_search_catalog_disabled')
            use_catalog = catalog_allowed if scope_arg is None else scope_arg == 'catalog'
            snapshot, metadata = await load_skill_discovery_snapshot(
                **scope, for_model=True, required_tool='skill_search', full_catalog=use_catalog,
            )
        if (not metadata or metadata.get('processor_id') != str(pid)
                or 'skill_search' not in metadata.get('skill_bound_tools', ())):
            return _failure('skill_search_not_bound')
        if source == 'external':
            from kait_os_main.core.skills.external_discovery import discover_external

            # Nothing from the current request other than this explicit public topic is sent.
            from kait_os_main.core.skills.external_discovery import ExternalDiscoveryError

            try:
                results = await discover_external(query, limit=limit)
            except ExternalDiscoveryError as exc:
                return _failure(exc.error_code)
            return {'success': True, 'status': 'discovery_only', 'mode': 'external', 'skills': results[:limit]}

        from kait_os_main.core.skills.search_retrieval import rank_skills

        profile = ProcessorSkillProfile.model_validate(metadata['processor_skills'])
        active_paths = extract_active_skill_paths(context)
        candidates = [item for item in snapshot.skills.values() if not domain or domain in skill_work_domains(item)]
        # catalog scope drops the processor's allowed_skills whitelist, path activation
        # and the revision-review filter. Lifecycle blocks and the author's
        # disable_model_invocation stay in force (applied by the loader), and the
        # result is discovery metadata only: `bound` still reports whether this
        # processor may invoke the Skill at this revision.
        pool = (candidates if use_catalog
                else list(resolve_processor_visible_skills(candidates, profile, active_paths=active_paths).skills.values()))
        hits, mode = await rank_skills(pool, query=query.strip(), user_id=user_id, limit=limit, db=db)
        # Ranking can wait on a provider. Revalidate the few winners, not the
        # whole catalog, before returning any previously approved text.
        rows = []
        names = {item.name for item in hits[:limit] if item.name in {m.name for m in pool}}
        if not names:
            return {'success': True, 'status': 'ok', 'mode': 'none', 'skills': [], 'scope': 'catalog' if use_catalog else 'bound'}
        fresh, current = await load_skill_discovery_snapshot(
            **scope, exact_names=names, for_model=True, required_tool='skill_search', full_catalog=use_catalog,
        )
        if current['processor_skills'] != metadata['processor_skills']:
            return _failure('skill_search_not_bound')
        # "bound" keeps its exact meaning in both lanes: the processor may invoke
        # this Skill at this revision. Catalog results outside that set are
        # discovery metadata only.
        if use_catalog:
            visible = resolve_processor_visible_skills(
                [fresh.skills[name] for name in names if name in fresh.skills],
                profile, active_paths=active_paths,
            ).skills
            bound_names = set(profile.allowed_skills) if profile.allowed_skills else None
            approved = set(await filter_library(
                db, user_id, visible, for_model=True, bound_names=bound_names,
            )) if visible else set()
        else:
            approved = set(names)
        for hit in hits[:limit]:
            item = fresh.skills.get(hit.name)
            if not item or hit.name not in names or (item.source_kind, item.source_ref, revision_of(item)) != (
                    hit.source_kind, hit.source_ref, revision_of(hit)):
                continue
            summary = ' '.join((item.description or item.when_to_use or '').split())
            rows.append({'name': item.name, 'use': summary[:130], 'revision': revision_of(item),
                         'bound': hit.name in approved and 'invoke_skill' in metadata['skill_bound_tools']})
        if use_catalog and rows and 'invoke_skill' in metadata['skill_bound_tools']:
            # A hit returned here is invocable in this same execution, pinned to
            # the revision just reported. The grant lives only in the execution's
            # run_cache: no prompt, profile or snapshot byte changes, so the
            # provider prefix and its cache stay intact.
            from kait_os_main.core.skills.turn_grants import (
                project_search_grants, record_search_grants, search_grant,
            )

            written = record_search_grants(
                context.get('run_cache'),
                user_id=user_id, processor_id=pid, execution_id=context.get('execution_id'),
                hits=rows,
            )
            if written:
                for row in rows:
                    # Only a row whose exact name+revision is in this execution's
                    # grant bucket is invocable now. The bucket is capped at
                    # MAX_GRANTS, so one search can record some rows and drop
                    # others; stamping every row would promise an invocation
                    # that invoke_skill refuses.
                    granted = search_grant(
                        context.get('run_cache'), name=row['name'], user_id=user_id,
                        processor_id=pid, execution_id=context.get('execution_id'),
                    )
                    if granted and granted == row['revision']:
                        row['invocable_now'] = True
                # Durability is best-effort: the in-memory grant already governs
                # this turn, and a search must never fail because the projection
                # row lock or write was unavailable.
                try:
                    await project_search_grants(context.get('execution_id'), context.get('run_cache'))
                except Exception as exc:  # noqa: BLE001 - durability is advisory here
                    logger.debug('Skill search grant projection skipped (%s)', type(exc).__name__)
        return {'success': True, 'status': 'ok', 'mode': mode if rows else 'none', 'skills': rows,
                'scope': 'catalog' if use_catalog else 'bound'}
    except PermissionError:
        return _failure('skill_search_not_bound')
    except (ValueError, SQLAlchemyError, OSError, TimeoutError) as exc:
        logger.warning('Skill search withheld (%s)', type(exc).__name__)
        return _failure('skill_external_unavailable' if source == 'external' else 'skill_search_unavailable')
