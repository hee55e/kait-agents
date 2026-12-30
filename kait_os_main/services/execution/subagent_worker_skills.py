"""Worker Skill preloads: exact text, never tools, mounts, forks or an inherited catalog.

The server contract freezes a declaration and opaque receipts, not authority. Both
spawn and replay check the persisted parent and intersect with the worker profile.
No request-scoped manifest or body can supply a preload, even at spawn.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

logger = logging.getLogger(__name__)
SKILL_PRELOAD_MAX_BODY_CHARS: Final[int] = 65_536
SKILL_PRELOAD_PART_TYPE: Final[str] = 'system_prompt'
SKILL_PRELOAD_SOURCE_FILTER: Final[str] = 'subagent_skill_preload'


class SkillPreloadError(RuntimeError):
    def __init__(self, message: str, *, error_code: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.details = details


def _digest(body: str) -> str:
    return 'sha256:' + hashlib.sha256(body.encode('utf-8')).hexdigest()


def _normalize_names(names: Any) -> list[str]:
    from kait_os_main.core.skills.contracts import normalize_skill_name

    if not isinstance(names, (list, tuple)) or not all(isinstance(x, str) for x in names):
        raise ValueError('skill_preload_invalid')
    return list(dict.fromkeys(normalize_skill_name(item) for item in names))


async def _visible_manifests(db, *, user_id, parent_processor_id, request_metadata, processor_config, names):
    from sqlalchemy.ext.asyncio import AsyncSession

    from kait_os_main.core.context.filters.system_prompt_parts.base.skill_context_filter import extract_active_skill_paths
    from kait_os_main.core.skills.catalog_discovery import load_skill_discovery_snapshot
    from kait_os_main.core.skills.contracts import ProcessorSkillProfile
    from kait_os_main.core.skills.resolver import resolve_processor_visible_skills

    if not isinstance(db, AsyncSession) or not user_id or not parent_processor_id:
        return {}
    local = dict((processor_config or {}).get('skills') or {})
    if local.pop('_worker_preloads_revoked', None):
        return {}
    narrowed = ProcessorSkillProfile.model_validate(local)
    if not narrowed.enabled:
        return {}
    metadata = dict(request_metadata or {})
    snapshot, authority = await load_skill_discovery_snapshot(
        db=db, user_id=UUID(str(user_id)), processor_id=UUID(str(parent_processor_id)),
        project_root=metadata.get('project_root'), exact_names=set(names),
        required_tool='invoke_skill', for_model=True,
    )
    persisted = ProcessorSkillProfile.model_validate(authority['processor_skills'])
    paths = extract_active_skill_paths({'request_metadata': metadata})
    allowed = resolve_processor_visible_skills(snapshot.skills.values(), persisted, active_paths=paths)
    visible = resolve_processor_visible_skills(allowed.skills.values(), narrowed, active_paths=paths)
    return {name: item for name, item in visible.skills.items() if item.context == 'inline' and name in names}


async def _identity(manifest) -> dict:
    from kait_os_main.core.skills.admission import review_source_id, revision_of

    revision = revision_of(manifest)
    if not revision:
        raise ValueError('skill_revision_missing')
    return {'name': manifest.name, 'revision': revision,
            'source_id': await asyncio.to_thread(review_source_id, manifest)}


async def _checked_bodies(db, *, user_id, parent_processor_id, request_metadata, processor_config, names):
    from kait_os_main.core.skills.body_loader import ensure_skill_body_loaded

    scope = dict(user_id=user_id, parent_processor_id=parent_processor_id, request_metadata=request_metadata,
                 processor_config=processor_config, names=names)
    checked = []
    try:
        visible = await _visible_manifests(db, **scope)
        for name in names:
            manifest = visible.get(name)
            if manifest is None:
                raise ValueError('not_visible')
            origin = await _identity(manifest)
            loaded = await ensure_skill_body_loaded(manifest.model_copy(update={'body': None}), db=db, user_id=user_id)
            if await _identity(loaded) != origin:
                raise ValueError('changed')
            body = loaded.body or ''
            if not body.strip() or len(body) > SKILL_PRELOAD_MAX_BODY_CHARS:
                code = 'too_large' if body.strip() else 'empty'
                raise SkillPreloadError('Skill body does not meet preload limits.',
                                        error_code='subagent_skill_preload_' + code)
            checked.append(({**origin, 'digest': _digest(body), 'chars': len(body)}, body))
        # The grant, winner, trash or profile can change while reading the body.
        current = await _visible_manifests(db, **scope)
        for receipt, _body in checked:
            item = current.get(receipt['name'])
            if item is None or any(receipt[k] != v for k, v in (await _identity(item)).items()):
                raise ValueError('changed')
        return checked
    except SkillPreloadError:
        raise
    except Exception as exc:  # Fail closed; never echo a path, SQL, content or exception text.
        logger.warning('Skill preload withheld (%s)', type(exc).__name__)
        raise SkillPreloadError('Skill preload unavailable or not approved.',
                                error_code='subagent_skill_preload_not_visible') from None


async def resolve_worker_skill_preloads(
    db: Any, *, user_id: UUID, parent_processor_id: UUID | str | None,
    request_metadata: Mapping[str, Any] | None, processor_config: Mapping[str, Any] | None, names: Any,
) -> list[dict[str, Any]]:
    try:
        wanted = _normalize_names(names)
    except ValueError:
        raise SkillPreloadError('Invalid Skill declaration.', error_code='subagent_skill_preload_not_visible') from None
    if not wanted:
        return []
    checked = await _checked_bodies(db, user_id=user_id, parent_processor_id=parent_processor_id,
                                    processor_config=processor_config, request_metadata=request_metadata, names=wanted)
    return [receipt for receipt, _ in checked]


def render_skill_preload_part(receipt: Mapping[str, Any], body: str) -> str:
    name = receipt['name']
    return (f'<skill_preload name="{name}" digest="{receipt["digest"]}">\n'
            f'{body}\n</skill_preload name="{name}">')


async def load_worker_skill_preload_parts(
    db: Any, *, user_id: UUID | str | None, parent_processor_id: UUID | str | None,
    request_metadata: Mapping[str, Any] | None, processor_config: Mapping[str, Any] | None,
    declared_names: list[str], receipts: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Return the complete declared set or refusals; never emit a partially checked set."""
    def refused(code, names=()):
        return [dict(name=name, ok=False, error='skill_preload_' + code, content=None)
                for name in names or ['unavailable']]

    try:
        names = _normalize_names(declared_names)
    except ValueError:
        return refused('declaration_invalid')
    if names != [item.get('name') for item in receipts]:
        return refused('declaration_invalid')
    if not names:
        return []
    if any(set(item) != {'name', 'source_id', 'revision', 'digest', 'chars'} for item in receipts):
        return refused('source_mismatch', names)
    try:
        checked = await _checked_bodies(db, user_id=user_id, parent_processor_id=parent_processor_id,
                                        processor_config=processor_config, request_metadata=request_metadata, names=names)
    except SkillPreloadError:
        return refused('not_visible', names)
    for frozen, (actual, _) in zip(receipts, checked, strict=True):
        if actual != frozen:
            return refused('digest_mismatch' if frozen['digest'] != actual['digest'] else 'source_mismatch', names)
    return [dict(name=r['name'], ok=True, error=None, content=render_skill_preload_part(r, body))
            for r, body in checked]


__all__ = [
    'SKILL_PRELOAD_MAX_BODY_CHARS', 'SKILL_PRELOAD_PART_TYPE', 'SKILL_PRELOAD_SOURCE_FILTER', 'SkillPreloadError',
    'load_worker_skill_preload_parts', 'render_skill_preload_part', 'resolve_worker_skill_preloads',
]
