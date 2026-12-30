from __future__ import annotations

import logging
from collections import defaultdict
from html import escape
from typing import Any, Iterable

from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.core.context.session_prompt_pins import record_skill_scope
from kait_os_main.core.skills.contracts import (
    DEFAULT_SKILL_CATEGORY,
    ProcessorSkillProfile,
    SkillManifest,
    normalize_skill_category,
    normalize_skill_name,
)
from kait_os_main.core.skills.request_snapshot import (
    SkillManifestSnapshotError,
    SkillManifestSnapshotMissingError,
    coerce_skill_manifest_conflicts,
    coerce_skill_manifest_snapshot,
    get_request_skill_manifest_conflicts,
    get_request_skill_manifests,
    has_request_skill_manifest_snapshot,
)
from kait_os_main.core.skills.resolver import resolve_processor_visible_skills
from kait_os_main.core.skills.directives import (
    DEFAULT_SKILL_DIRECTIVE_VERSION,
    catalog_projection_version,
    render_catalog_header,
    render_search_tool_directive,
    resolve_skill_directives,
    search_tool_projection_version,
)
from kait_os_main.core.skills.search_mode import (
    resolve_skill_context_mode,
    resolve_skill_directive_version,
    skill_search_bound,
)
from kait_os_main.core.skills.taxonomy import WORK_DOMAINS, skill_work_domains
from kait_os_main.schemas.context import ContextPart

logger = logging.getLogger(__name__)


class SkillContextFilter(BaseContextFilter):
    """Compact Skill catalog disclosure filter.

    This filter never loads full Skill bodies and never executes Skill logic.
    It only discloses active Skill metadata for the current ProcessorUnit.
    """

    filter_type = "skill_context"

    @staticmethod
    def requires_database_for(*, processor, pipeline_state, **_):
        from kait_os_main.core.agents.worker_contract import extract_worker_contract_from_pipeline_state

        if extract_worker_contract_from_pipeline_state(pipeline_state) is not None:
            return False
        try:
            profile = ProcessorSkillProfile.from_processor_config(getattr(processor, 'config', None))
        except (TypeError, ValueError):
            return False
        return resolve_skill_context_mode(profile=profile, processor=processor) == 'catalog'

    _DEFAULT_CHAR_BUDGET = 8000
    _CHARS_PER_TOKEN = 4

    def __init__(self, db_connection=None):
        super().__init__(db_connection)

    async def apply(
        self,
        processor=None,
        pipeline_state: dict[str, Any] | None = None,
        user_id: Any | None = None,
        **_: Any,
    ) -> list[ContextPart]:
        try:
            profile = ProcessorSkillProfile.from_processor_config(getattr(processor, "config", {}) or {})
        except Exception as exc:
            logger.warning("[SkillContextFilter] Invalid processor skill profile: %s", exc, exc_info=True)
            return _skill_catalog_diagnostic(
                error_code="skill_profile_invalid",
                message="Skill catalog unavailable because the processor skill profile is invalid.",
            )
        if not profile.enabled:
            return []

        # A subagent worker must not inherit the parent's Skill catalog: the
        # worker's tool narrowing already removes `invoke_skill`, and injecting
        # the catalog would leak Skill bodies into a context that cannot use them.
        from kait_os_main.core.agents.worker_contract import extract_worker_contract_from_pipeline_state

        worker_contract = extract_worker_contract_from_pipeline_state(pipeline_state)
        # Only SystemPromptFilter may emit a verified, explicitly named preload.
        if worker_contract is not None:
            return []

        try:
            request_conflicts = self._load_skill_conflicts(pipeline_state=pipeline_state or {})
        except SkillManifestSnapshotError as exc:
            logger.warning("[SkillContextFilter] Invalid Skill manifest conflict snapshot: %s", exc, exc_info=True)
            return _skill_catalog_diagnostic(
                error_code=exc.error_code,
                message='Skill snapshot unavailable or invalid.',
            )
        applicable_conflicts = _applicable_skill_conflicts(request_conflicts, profile)
        if applicable_conflicts:
            return _skill_catalog_diagnostic(
                error_code="skill_name_conflict",
                message="Skill catalog unavailable because duplicate Skill names have the same priority.",
                conflict_count=len(applicable_conflicts),
            )

        try:
            manifests = await self._load_skill_manifests(
                pipeline_state=pipeline_state or {},
            )
        except SkillManifestSnapshotError as exc:
            logger.warning("[SkillContextFilter] Invalid Skill manifest snapshot: %s", exc, exc_info=True)
            return _skill_catalog_diagnostic(
                error_code=exc.error_code,
                message='Skill snapshot unavailable or invalid.',
            )
        except Exception as exc:
            logger.warning("[SkillContextFilter] Failed to load Skill catalog: %s", exc, exc_info=True)
            return _skill_catalog_diagnostic(
                error_code="skill_catalog_load_failed",
                message="Skill catalog unavailable because Skill manifest loading failed.",
            )
        resolved = resolve_processor_visible_skills(
            manifests,
            profile,
            active_paths=extract_active_skill_paths(pipeline_state or {}),
        )
        if not resolved.skills and resolved.conflicts:
            return _skill_catalog_diagnostic(
                error_code="skill_name_conflict",
                message="Skill catalog unavailable because duplicate Skill names have the same priority.",
                conflict_count=len(resolved.conflicts),
            )
        from kait_os_main.tools.allowed_tools import (
            is_tool_name_allowed,
            resolve_processor_hard_bound_tool_names,
        )

        if not is_tool_name_allowed("invoke_skill", resolve_processor_hard_bound_tool_names(processor)):
            return _skill_catalog_diagnostic(
                error_code="skill_invoke_binding_missing",
                message=(
                    "Skill invocation unavailable: missing explicit invoke_skill binding. "
                    "Enable the native-skills connector and explicitly bind invoke_skill to this processor; "
                    "an enabled Skill profile or legacy tool mirror does not grant invocation authority."
                ),
            )
        if not resolved.skills:
            return []

        # The snapshot limits membership, never authorizes or supplies text.
        # Old checkpoints predate admission and may contain arbitrary triggers.
        try:
            visible = await self._current_catalog(processor, user_id, pipeline_state or {}, resolved.skills)
        except Exception as exc:
            logger.warning('Skill catalog withheld (%s)', type(exc).__name__)
            return []
        if not visible:
            return []
        record_skill_scope(visible.values())
        directive_version = resolve_skill_directive_version(processor)
        directives = resolve_skill_directives(directive_version)
        content = format_skill_catalog(
            visible.values(),
            char_budget=self._char_budget(profile, pipeline_state or {}),
            directives=directives,
        )
        if not content:
            return []

        parts = [
            ContextPart(
                type="system_prompt",
                content=content,
                metadata={
                    "source_filter": "skill_context_filter",
                    "projection_mode": "catalog",
                    "stable_projection_version": catalog_projection_version(directive_version),
                    "directive_version": directive_version,
                    "skill_count": len(visible),
                    "conflict_count": len(resolved.conflicts),
                    "body_loaded": False,
                },
            )
        ]
        # skill_search is an additional discovery tool, never a replacement for
        # the bound catalog. It adds a fixed directive so the model knows the
        # tool exists and that results outside the catalog are metadata only.
        # External-install and lifecycle sentences appear only when
        # skill_manage is hard-bound, so a processor never reads a tool name it
        # cannot call.
        if skill_search_bound(processor):
            bound_tools = resolve_processor_hard_bound_tool_names(processor)
            include_manage = is_tool_name_allowed("skill_manage", bound_tools)
            parts.append(
                ContextPart(
                    type="system_prompt",
                    content=render_search_tool_directive(directives, include_manage=include_manage),
                    metadata={
                        "source_filter": "skill_context_filter",
                        "projection_mode": "search_tool",
                        "stable_projection_version": search_tool_projection_version(directive_version),
                        "directive_version": directive_version,
                        "body_loaded": False,
                    },
                )
            )
        return parts

    async def _current_catalog(self, processor, user_id, state, frozen):
        from uuid import UUID

        from sqlalchemy.ext.asyncio import AsyncSession

        from kait_os_main.core.skills.admission import revision_of
        from kait_os_main.core.skills.catalog_discovery import load_skill_discovery_snapshot

        if not isinstance(self.db, AsyncSession) or not user_id:
            return {}
        metadata = state.get('request_metadata') or {}
        current, authority = await load_skill_discovery_snapshot(
            db=self.db, user_id=UUID(str(user_id)), processor_id=UUID(str(processor.processor_id)),
            project_root=metadata.get('project_root'), exact_names=set(frozen),
            for_model=True, required_tool='invoke_skill',
        )
        if authority.get('skill_context_mode') == 'disabled':
            return {}
        persisted = ProcessorSkillProfile.model_validate(authority['processor_skills'])
        paths = extract_active_skill_paths(state)
        still_allowed = resolve_processor_visible_skills(current.skills.values(), persisted, active_paths=paths)
        local = ProcessorSkillProfile.from_processor_config(processor.config)
        narrowed = resolve_processor_visible_skills(still_allowed.skills.values(), local, active_paths=paths)
        return {name: item for name, item in narrowed.skills.items() if name in frozen and (
            item.source_kind, item.source_ref, revision_of(item)
        ) == (frozen[name].source_kind, frozen[name].source_ref, revision_of(frozen[name]))}

    async def _load_skill_manifests(
        self,
        *,
        pipeline_state: dict[str, Any],
    ) -> list[SkillManifest]:
        if "skill_manifest_snapshot" in pipeline_state:
            return list(
                coerce_skill_manifest_snapshot(
                    pipeline_state.get("skill_manifest_snapshot"),
                    source="pipeline_state.skill_manifest_snapshot",
                ).values()
            )

        if has_request_skill_manifest_snapshot():
            return list(get_request_skill_manifests().values())

        raise SkillManifestSnapshotMissingError(
            "Skill manifest snapshot is missing. Conversation preflight must load Skill manifests before "
            "SkillContextFilter exposes invoke_skill instructions."
        )

    def _load_skill_conflicts(
        self,
        *,
        pipeline_state: dict[str, Any],
    ) -> list[dict[str, Any]]:
        if "skill_manifest_conflicts" in pipeline_state:
            return coerce_skill_manifest_conflicts(
                pipeline_state.get("skill_manifest_conflicts"),
                source="pipeline_state.skill_manifest_conflicts",
            )
        return get_request_skill_manifest_conflicts()

    def _char_budget(self, profile: ProcessorSkillProfile, pipeline_state: dict[str, Any]) -> int:
        context_window = pipeline_state.get("context_window_tokens") or pipeline_state.get("context_window")
        if isinstance(context_window, int) and context_window > 0:
            return max(1000, int(context_window * self._CHARS_PER_TOKEN * profile.max_catalog_tokens_ratio))
        return self._DEFAULT_CHAR_BUDGET


def extract_active_skill_paths(pipeline_state: dict[str, Any] | None) -> list[str]:
    """Extract current/open file paths for Skill paths activation."""
    if not isinstance(pipeline_state, dict):
        return []

    candidates: list[Any] = []
    for key in (
        "current_file",
        "current_file_path",
        "active_file",
        "active_file_path",
        "opened_file",
        "opened_file_path",
        "file_path",
        "path",
    ):
        candidates.append(pipeline_state.get(key))

    request_metadata = pipeline_state.get("request_metadata")
    if isinstance(request_metadata, dict):
        for key in (
            "current_file",
            "current_file_path",
            "active_file",
            "active_file_path",
            "opened_file",
            "opened_file_path",
            "file_path",
            "path",
        ):
            candidates.append(request_metadata.get(key))
        for key in ("opened_files", "active_files", "files", "paths"):
            value = request_metadata.get(key)
            if isinstance(value, list):
                candidates.extend(value)

    for key in ("opened_files", "active_files", "files", "paths"):
        value = pipeline_state.get(key)
        if isinstance(value, list):
            candidates.extend(value)

    result: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        normalized = candidate.strip().replace("\\", "/")
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


def _applicable_skill_conflicts(
    conflicts: Iterable[dict[str, Any]],
    profile: ProcessorSkillProfile,
) -> list[dict[str, Any]]:
    allowed = {normalize_skill_name(name) for name in profile.allowed_skills}
    if not allowed:
        return list(conflicts)
    return [conflict for conflict in conflicts if conflict.get("name") in allowed]


def format_skill_catalog(
    manifests: Iterable[SkillManifest],
    *,
    char_budget: int = 8000,
    directives: dict[str, str] | None = None,
) -> str:
    """Render compact model-facing Skill catalog from metadata only.

    KAIT keeps every visible Skill name discoverable and groups entries by
    taxonomy category. Category is a discovery aid only; invocation still uses
    the exact Skill name.
    """
    catalog_entries: list[tuple[str, str, str, str]] = []
    for manifest in sorted(
        manifests,
        key=lambda item: (_manifest_catalog_category(item), item.name, str(item.source_kind)),
    ):
        category = _manifest_catalog_category(manifest)
        description = manifest.description or manifest.when_to_use or "No description provided."
        when = f" Use when: {manifest.when_to_use}" if manifest.when_to_use else ""
        args = f" Args: {manifest.argument_hint}" if manifest.argument_hint else ""
        mode = f" Mode: {manifest.context}."
        domains = skill_work_domains(manifest)
        catalog_entries.append((domains[0], category, manifest.name, f"{description}{when}{args}{mode}"))

    if not catalog_entries:
        return ""

    header = render_catalog_header(
        directives if directives is not None else resolve_skill_directives(DEFAULT_SKILL_DIRECTIVE_VERSION)
    )
    footer = "\n</available_skills>"
    budget = max(0, char_budget - len(header) - len(footer))

    full_lines = _format_catalog_lines(catalog_entries)
    full_total = sum(len(line) for line in full_lines) + max(0, len(full_lines) - 1)
    if full_total <= budget:
        return header + "\n".join(escape(line) for line in full_lines) + footer

    name_only_entries = [(domain, category, name, "") for domain, category, name, _ in catalog_entries]
    name_only_lines = _format_catalog_lines(name_only_entries, name_only=True)
    name_overhead = sum(len(line) for line in name_only_lines) + max(0, len(name_only_lines) - 1)
    available_for_descriptions = budget - name_overhead - (len(catalog_entries) * len(": "))
    min_desc_length = 20

    if available_for_descriptions < len(catalog_entries) * min_desc_length:
        notice = "- (catalog budget tight; descriptions omitted, but invoke_skill loads the full selected SKILL body)"
        return header + "\n".join(escape(line) for line in [notice, *name_only_lines]) + footer

    max_desc_len = max(min_desc_length, available_for_descriptions // len(catalog_entries))
    body_lines = _format_catalog_lines(
        [
            (domain, category, name, _truncate_catalog_description(description, max_desc_len))
            for domain, category, name, description in catalog_entries
        ]
    )
    return header + "\n".join(escape(line) for line in body_lines) + footer


def _manifest_catalog_category(manifest: SkillManifest) -> str:
    raw = manifest.category or (manifest.metadata or {}).get("category") or DEFAULT_SKILL_CATEGORY
    return normalize_skill_category(raw) or DEFAULT_SKILL_CATEGORY


def _format_catalog_lines(entries: list[tuple[str, str, str, str]], *, name_only: bool = False) -> list[str]:
    grouped: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    for domain, category, name, description in entries:
        grouped[(domain, category)].append((name, description))

    lines: list[str] = []
    for domain, _label, label_en, *_ in WORK_DOMAINS:
        categories = sorted(category for group_domain, category in grouped if group_domain == domain)
        if not categories:
            continue
        if lines:
            lines.append("")
        lines.append(f"[Work domain: {label_en} ({domain})]")
        for category in categories:
            lines.append(f"[{category}]")
            for name, description in grouped[(domain, category)]:
                lines.append(f"- {name}" if name_only else f"- {name}: {description}")
    return lines


def _truncate_catalog_description(value: str, max_chars: int) -> str:
    if max_chars <= 1:
        return "…"
    if len(value) <= max_chars:
        return value
    return value[: max_chars - 1].rstrip() + "…"


def _skill_catalog_diagnostic(
    *,
    error_code: str,
    message: str,
    conflict_count: int | None = None,
) -> list[ContextPart]:
    metadata: dict[str, Any] = {
        "source_filter": "skill_context_filter",
        "status": "error",
        "error_code": error_code,
        "body_loaded": False,
    }
    if conflict_count is not None:
        metadata["conflict_count"] = conflict_count
    safe_code = escape(error_code)
    safe_message = escape(message)
    content = (
        f'<skill_catalog_unavailable error_code="{safe_code}">\n'
        f"{safe_message}\n"
        "Do not call invoke_skill from an unavailable Skill catalog.\n"
        "</skill_catalog_unavailable>"
    )
    return [ContextPart(type="system_prompt", content=content, metadata=metadata)]
