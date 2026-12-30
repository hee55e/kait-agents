"""Model admission is narrower than browsing, binding, or installation.

A matching label, author field, checksum supplied by an archive, or a scanner
verdict is never consent. Only the distribution and an owner's exact reviewed
revision can enter the model lane. An unavailable ledger is not an empty one.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.skills.contracts import SkillManifest
from kait_os_main.core.skills.file_sources import get_system_skills_root
from kait_os_main.core.skills.inert import classify_member, text_hazards
from kait_os_main.core.skills.package_reader import (
    SkillPackageReadError, is_file_backed_skill, list_physical_skill_package, resolve_physical_skill_package,
)
from kait_os_main.db_models.skill_revision_grants import SkillRevisionGrant

_DIGEST = re.compile('[0-9a-f]{64}')
_DANGEROUS_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\u202a-\u202e\u2066-\u2069]')
_MAX_REVIEW_BYTES = 32 * 1024 * 1024
# A promoted package may carry up to 400 inert files plus directories (quarantine
# bound); the walk must cover them or the review would read as truncated.
_MAX_REVIEW_ENTRIES = 1024
_PORTABLE_MARKERS = frozenset({'SKILL.md', 'KAIT_SKILL_META.json'})

# Pin normalized package content, not a self-declared label or an arbitrary new file in the distribution.
_BUNDLE_PINS = {
    "chatgpt-image-handoff-card": "060b8a67e8c3bdc58682f114b3f6619076b8c6a3bb085eb502c654ba9d23d47e",
    "doc": "f89ceef207becf3f8c8ad66862c631eb00568d664b6679616f65df3b1c132089",
    "gameplay-reference-director": "a3fa943f05cd8930b142fda1c5153aba64b8569ef82b58cd52f50b5cd6911322",
    "kait-commons": "b8e8a911f20f8b1c0cd4c5118291f1f9d329cff97045a6d60b15a719d6a9a0b7",
    "kait-docs": "ca0d3f64eb3110cc8cc441fb3d4ed5bf5ecc091146ec4bb588fc02280472eb37",
    "openai-docs": "5dfc745e9ec94646a0ba80c196ceef66834e79c9f542ad2edbc66fa9817e4190",
    "pixelcore": "b729d885eb74a0af9bf7a6f991a96c0bf99f7888ad2850ea81d2e00ba050e89c",
    "skill-creator": "99f7a1ee2b92e8ae6c59d29bb6d68dde592bd3ea928a55767ee0535e9329eb5f",
    "subculture-character-director": "96c3e0e1ff1aecc53cb17a53bc02b72604ecd67ddb8ddf313e58098612123ae1"
}


def _digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def revision_of(skill: SkillManifest) -> str:
    """Stable under a touch, usage counter change, or reimport of the same artifact."""
    if is_file_backed_skill(skill):
        value = skill.metadata.get('skill_file_sha256')
        return value if isinstance(value, str) and _DIGEST.fullmatch(value) else ''
    value = skill.metadata.get('body_sha256')
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        return ''
    payload = skill.model_dump(mode='json', exclude={
        'body', 'metadata', 'source_ref', 'source_kind', 'authorship', 'priority',
    })
    return _digest([payload, value])


def db_identity(skill: SkillManifest) -> dict:
    if skill.source_kind == 'user' and skill.metadata.get('skill_id'):
        return {'skill_id': UUID(skill.metadata['skill_id']), 'updated_at': skill.metadata.get('updated_at')}
    return {}


def is_distribution_skill(skill: SkillManifest) -> bool:
    return (skill.source_kind == 'system' and bool(skill.source_ref)
            and skill.metadata.get('skills_root') == str(get_system_skills_root())
            and skill.name in _BUNDLE_PINS
            and Path(skill.source_ref) == get_system_skills_root() / skill.name)


def reviewable(skill: SkillManifest, user_id: UUID) -> bool:
    if not revision_of(skill) or skill.disable_model_invocation or skill.hooks or skill.shell:
        return False
    if is_distribution_skill(skill):
        return True
    if skill.source_kind not in {'user', 'project', 'managed'} or skill.context != 'inline':
        return False
    if is_file_backed_skill(skill):
        return bool(skill.metadata.get('skills_root') and skill.metadata.get('file_path'))
    return (skill.source_kind == 'user' and skill.metadata.get('user_id') == str(user_id)
            and bool(skill.metadata.get('skill_id')) and skill.source_ref == 'user_skill:' + skill.metadata['skill_id'])


def owner_bound(skill: SkillManifest, bound_names: set[str] | None) -> bool:
    """A Skill the owner explicitly bound to this processor.

    Binding is the owner's own grant: the processor profile names this exact
    Skill, and the resolver already narrowed the catalog to it. Structural
    gates in ``reviewable`` (revision identity, author opt-out, hooks, shell)
    still apply; manifest ``allowed_tools``/``model``/``effort`` are policy-gated
    hints downstream and never widen authority, so they do not disqualify a
    bound Skill.
    """
    if not bound_names or skill.name not in bound_names:
        return False
    if not revision_of(skill) or skill.disable_model_invocation or skill.hooks or skill.shell:
        return False
    if skill.source_kind not in {'user', 'project', 'managed', 'system'}:
        return False
    if is_file_backed_skill(skill):
        return bool(skill.metadata.get('skills_root') and skill.metadata.get('file_path'))
    return bool(skill.metadata.get('skill_id') or skill.source_kind == 'system')


def review_source_id(skill: SkillManifest) -> str:
    """Hash the bounded entire package on review and again on use, not at preflight.

    Truncated, linked, malformed or oversized packages must not acquire approval.
    Approval of a document is not permission for a later bundled script swap.
    """
    evidence = [str(skill.source_kind), skill.source_ref, revision_of(skill)]
    if not is_file_backed_skill(skill):
        return _digest(evidence)
    package = resolve_physical_skill_package(skill)
    entries, truncated = list_physical_skill_package(package, max_entries=_MAX_REVIEW_ENTRIES)
    if truncated:
        raise ValueError('skill_review_incomplete')
    bundled = is_distribution_skill(skill)
    remaining = _MAX_REVIEW_BYTES
    files = []
    for entry in entries:
        if entry['kind'] != 'file':
            continue
        rel = str(entry['path'])
        if bundled and '__pycache__' in Path(rel).parts and rel.endswith('.pyc'):
            continue
        path = package.root / rel
        size = int(entry['size_bytes'])
        if size > remaining or not path.resolve(strict=True).is_relative_to(package.root):
            raise ValueError('skill_review_incomplete')
        remaining -= size
        with path.open('rb') as handle:
            data = handle.read(size + 1)
        digest = hashlib.sha256(data).hexdigest()
        if len(data) != size or (rel == 'SKILL.md' and digest != revision_of(skill)):
            raise ValueError('skill_revision_changed')
        if not bundled and rel not in _PORTABLE_MARKERS:
            # A non-distribution package may carry resources only when every one
            # is inert text with no shell/script hazards: the same gate that
            # decides what quarantine may deposit, so a promoted package is
            # exactly a package the model lane can admit. Anything executable,
            # opaque or unknown still fails closed.
            inert, _reason = classify_member(rel, data)
            if not inert:
                raise ValueError('skill_external_resources_not_admitted')
            if text_hazards(data.decode('utf-8')):
                raise ValueError('skill_external_resources_not_admitted')
        files.append((rel, hashlib.sha256(data.replace(b'\r\n', b'\n')).hexdigest() if bundled else digest))
    if not any(rel == 'SKILL.md' for rel, _ in files):
        raise ValueError('skill_review_incomplete')
    if bundled and _digest(sorted(files)) != _BUNDLE_PINS[skill.name]:
        raise ValueError('skill_distribution_mismatch')
    evidence.append(sorted(files))
    return _digest(evidence)


def _matching_grants(items: list[SkillManifest], grants: set[tuple[str, str]],
                     bound: set[str] | None = None) -> set[str]:
    approved = set()
    for item in items:
        if bound and item.name in bound:
            approved.add(item.name)
            continue
        try:
            identity = review_source_id(item)
        except (OSError, ValueError, SkillPackageReadError):
            # A broken package disables itself, not the entire library.
            continue
        if is_distribution_skill(item) or (revision_of(item), identity) in grants:
            approved.add(item.name)
    return approved


async def filter_library(db: AsyncSession, user_id: UUID, skills: dict[str, SkillManifest], *,
                         for_model: bool, bound_names: set[str] | None = None) -> dict[str, SkillManifest]:
    """Resolve source priority first. A rejected winner never exposes a shadow copy.

    ``bound_names`` is the processor's explicit Skill binding list. A bound
    Skill is admitted to the model lane by that binding (see ``owner_bound``);
    everything else still needs a distribution pin or an exact revision grant.
    """
    from kait_os_main.core.skills.lifecycle import MAX_BLOCKED_INPUT, blocked_revisions

    if not skills:
        return {}
    revisions = {name: revision_of(skill) for name, skill in skills.items()}
    keys = list({key for key in revisions.values() if key})
    denied = set()
    for start in range(0, len(keys), MAX_BLOCKED_INPUT):
        denied.update(await blocked_revisions(db, user_id, keys[start:start + MAX_BLOCKED_INPUT]))
    visible = {name: item for name, item in skills.items() if revisions[name] not in denied}
    if not for_model:
        return visible
    visible = {name: item for name, item in visible.items() if reviewable(item, user_id) or owner_bound(item, bound_names)}
    bundled = {name for name, item in visible.items() if is_distribution_skill(item)}
    bound = {name for name, item in visible.items() if owner_bound(item, bound_names)}
    approved: set[str] = set()
    required = list({revisions[name] for name in visible.keys() - bundled - bound})
    grants = set()
    for start in range(0, len(required), 500):
        rows = await db.execute(select(SkillRevisionGrant.revision, SkillRevisionGrant.source_id).where(
            SkillRevisionGrant.user_id == user_id, SkillRevisionGrant.revision.in_(required[start:start + 500])))
        grants.update((rev, src) for rev, src in rows)
    granted_revisions = {rev for rev, _ in grants}
    candidates = [item for name, item in visible.items()
                  if name in bundled or name in bound or revisions[name] in granted_revisions]
    if candidates:
        approved.update(await asyncio.to_thread(_matching_grants, candidates, grants, bound))
    return {name: item for name, item in visible.items() if name in approved}


def validate_review_text(text: str) -> None:
    # Structural rejections only. Free-form instructions still require human review.
    if not text.strip() or _DANGEROUS_CONTROL.search(text) or '!`' in text or '```!' in text:
        raise ValueError('skill_document_not_admitted')
