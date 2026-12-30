# 파일명: kait_os_main/core/context/filters/system_prompt_parts/base/ai_profile_filter/ai_profile_filter.py
import logging
from html import escape
from typing import Any
from uuid import UUID

from kait_os_main.contracts.intelligence_taxonomy import UNCATEGORIZED_CATEGORY, normalize_category_path
from kait_os_main.core.common.ai_profile_read_model_cache import (
    get_ai_profile_snapshot_for_user,
    get_user_ai_profile_snapshots,
)
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.schemas.context import ContextPart
from kait_os_main.core.context.prompt_variables import REFERENCE_SPANS, prompt_reference_spans
from kait_os_main.schemas.context_keys import PIPELINE_STATE_RUN_CACHE

from kait_os_main.core.context.filters.base import BaseContextFilter

logger = logging.getLogger(__name__)


# The operating scaffold is versioned so the previous behaviour stays inspectable
# and selectable. The directives registry owns the default. A processor may
# pin a version through config["ai_profile_filter"]["directive_version"].
from .directives import (
    DEFAULT_DIRECTIVE_VERSION,
    normalize_directive_version,
    resolve_directives,
)

_ACTIVE_DIRECTIVES = resolve_directives(DEFAULT_DIRECTIVE_VERSION)

# Module-level aliases keep the historical import surface (tests and the manifest
# contract read these names) while apply() resolves the *selected* version below.
IDENTITY_AGENCY_DIRECTIVE = _ACTIVE_DIRECTIVES["IDENTITY_AGENCY_DIRECTIVE"]
CONTEXT_AWARENESS_DIRECTIVE = _ACTIVE_DIRECTIVES["CONTEXT_AWARENESS_DIRECTIVE"]
CONVERSATIONAL_PRESENCE_DIRECTIVE = _ACTIVE_DIRECTIVES["CONVERSATIONAL_PRESENCE_DIRECTIVE"]
INTERACTION_CONTINUITY_DIRECTIVE = _ACTIVE_DIRECTIVES["INTERACTION_CONTINUITY_DIRECTIVE"]
WORKSTREAM_AWARENESS_DIRECTIVE = _ACTIVE_DIRECTIVES["WORKSTREAM_AWARENESS_DIRECTIVE"]
OUTCOME_DISCIPLINE_DIRECTIVE = _ACTIVE_DIRECTIVES["OUTCOME_DISCIPLINE_DIRECTIVE"]

#: Prompt tag -> directive name, in prompt order. Each entry is an independent
#: switch: config["ai_profile_filter"][f"enable_{tag}"] = false omits that block.
#: Default is enabled, so an unconfigured processor renders exactly what it did
#: before this switch existed.
DIRECTIVE_TAGS: tuple[tuple[str, str], ...] = (
    ("identity_agency", "IDENTITY_AGENCY_DIRECTIVE"),
    ("context_awareness", "CONTEXT_AWARENESS_DIRECTIVE"),
    ("conversational_presence", "CONVERSATIONAL_PRESENCE_DIRECTIVE"),
    ("interaction_continuity", "INTERACTION_CONTINUITY_DIRECTIVE"),
    ("workstream_awareness", "WORKSTREAM_AWARENESS_DIRECTIVE"),
    ("outcome_discipline", "OUTCOME_DISCIPLINE_DIRECTIVE"),
)


class AiProfileFilter(BaseContextFilter):
    filter_type = "ai_profile"
    def __init__(self, db_connection):
        super().__init__(db_connection)

    @staticmethod
    def _coerce_uuid(value: Any) -> UUID | None:
        if isinstance(value, UUID):
            return value
        if value is None:
            return None
        try:
            return UUID(str(value))
        except Exception:
            return None

    @staticmethod
    def _read_field(source: Any, field_name: str, default: Any = None) -> Any:
        if isinstance(source, dict):
            return source.get(field_name, default)
        return getattr(source, field_name, default)

    @staticmethod
    def _coerce_bool(value: Any, *, default: bool) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"1", "true", "yes", "on"}:
                return True
            if lowered in {"0", "false", "no", "off"}:
                return False
        return default

    @staticmethod
    def _normalize_org_chart_scope(value: Any) -> str:
        scope = str(value or "").strip().lower()
        if scope == "current":
            return "current"
        return "root_ancestor"

    @staticmethod
    def _resolve_directive_version(processor: Any, config: dict[str, Any] | None) -> str:
        """Selected operating-scaffold version for this processor.

        Precedence: explicit apply() config, then the processor's stored filter
        config, then the default. Unknown values fall back instead of failing a
        turn, and the resolved version is recorded in the part metadata so a
        transcript can always be traced back to the scaffold that produced it.
        """

        if isinstance(config, dict):
            explicit = config.get("directive_version")
            if explicit is not None:
                return normalize_directive_version(explicit)

        processor_config = getattr(processor, "config", None)
        if isinstance(processor_config, dict):
            ai_profile_config = processor_config.get("ai_profile_filter")
            if isinstance(ai_profile_config, dict):
                stored = ai_profile_config.get("directive_version")
                if stored is not None:
                    return normalize_directive_version(stored)

        return DEFAULT_DIRECTIVE_VERSION

    @classmethod
    def _resolve_directive_enablement(
        cls, processor: Any, config: dict[str, Any] | None
    ) -> dict[str, bool]:
        """Per-directive switches, defaulting to enabled.

        Precedence matches the org-chart resolver: explicit apply() config first,
        then the processor's stored filter config. A missing key means enabled, so
        adding a switch never silently drops a block from an existing processor.
        """

        enabled = {tag: True for tag, _ in DIRECTIVE_TAGS}
        sources: list[dict[str, Any]] = []
        if isinstance(config, dict):
            sources.append(config)
        processor_config = getattr(processor, "config", None)
        if isinstance(processor_config, dict):
            nested = processor_config.get("ai_profile_filter")
            if isinstance(nested, dict):
                sources.append(nested)

        for source in sources:
            for tag, _ in DIRECTIVE_TAGS:
                key = f"enable_{tag}"
                if key in source:
                    enabled[tag] = cls._coerce_bool(source.get(key), default=True)
        return enabled

    @classmethod
    def _resolve_org_chart_config(cls, processor: Any, config: dict[str, Any] | None) -> dict[str, Any]:
        merged: dict[str, Any] = {
            "show_org_chart": False,
            "org_chart_scope": "root_ancestor",
            # The <ai id="..."> attribute already carries the UUID, so the
            # <instance_id> child node is a byte-for-byte duplicate that no
            # consumer parses. Keep the attribute (it is the delegation handle),
            # drop the copy by default.
            "include_ids": False,
            "include_org_purpose": False,
        }
        if isinstance(config, dict):
            merged.update(config)

        processor_config = getattr(processor, "config", None)
        if isinstance(processor_config, dict):
            ai_profile_config = processor_config.get("ai_profile_filter")
            if isinstance(ai_profile_config, dict):
                merged.update(ai_profile_config)

        return {
            "show_org_chart": cls._coerce_bool(merged.get("show_org_chart"), default=False),
            "org_chart_scope": cls._normalize_org_chart_scope(merged.get("org_chart_scope")),
            "include_ids": cls._coerce_bool(merged.get("include_ids"), default=False),
            "include_org_purpose": cls._coerce_bool(merged.get("include_org_purpose"), default=False),
        }

    @staticmethod
    def _snapshot_from_source(source: Any, ai_instance_id: UUID) -> dict[str, Any] | None:
        if source is None:
            return None

        source_id = AiProfileFilter._coerce_uuid(
            AiProfileFilter._read_field(source, "ai_instance_id")
            or AiProfileFilter._read_field(source, "instance_id")
            or AiProfileFilter._read_field(source, "id")
        )
        if source_id is not None and source_id != ai_instance_id:
            return None

        name = (AiProfileFilter._read_field(source, "name", "") or "").strip()
        description = (AiProfileFilter._read_field(source, "description", "") or "").strip()
        if not name and not description:
            return None

        payload: dict[str, Any] = {
            "name": name or "Unnamed AI",
            "description": description or "No description provided.",
            "instance_id": str(source_id or ai_instance_id),
        }
        user_id = AiProfileFilter._read_field(source, "user_id")
        if user_id:
            payload["user_id"] = str(user_id)
        for key in ("purpose", "category", "tags", "profile_image_url"):
            value = AiProfileFilter._read_field(source, key)
            if value not in (None, "", []):
                payload[key] = value
        return payload

    @staticmethod
    def _profile_source_version(source: Any) -> int | None:
        for key in ("ai_profile_version", "profile_version", "read_model_version"):
            value = AiProfileFilter._read_field(source, key)
            if value is None:
                continue
            try:
                return int(value)
            except (TypeError, ValueError):
                continue
        return None

    @staticmethod
    def _pipeline_profile_source_is_fresh(
        source: Any,
        *,
        owner_user_id: UUID | None,
        profile_version: int,
    ) -> bool:
        if owner_user_id is None or profile_version <= 0:
            return True
        source_version = AiProfileFilter._profile_source_version(source)
        return source_version is not None and source_version == profile_version

    @staticmethod
    def _get_profile_from_pipeline_state(
        pipeline_state: dict[str, Any],
        ai_instance_id: UUID,
        *,
        owner_user_id: UUID | None = None,
        profile_version: int = 0,
    ) -> dict[str, Any] | None:
        if not isinstance(pipeline_state, dict):
            return None
        for key in ("ai_profile", "ai_instance_profile", "current_ai_profile"):
            source = pipeline_state.get(key)
            if not AiProfileFilter._pipeline_profile_source_is_fresh(
                source,
                owner_user_id=owner_user_id,
                profile_version=profile_version,
            ):
                continue
            snapshot = AiProfileFilter._snapshot_from_source(source, ai_instance_id)
            if snapshot:
                return snapshot
        source = pipeline_state.get("ai_instance")
        if not AiProfileFilter._pipeline_profile_source_is_fresh(
            source,
            owner_user_id=owner_user_id,
            profile_version=profile_version,
        ):
            return None
        return AiProfileFilter._snapshot_from_source(source, ai_instance_id)

    @staticmethod
    def _resolve_profile_version(pipeline_state: dict[str, Any], owner_user_id: UUID | None = None) -> int:
        explicit_int: int | None = None
        explicit_version = pipeline_state.get("ai_profile_version") if isinstance(pipeline_state, dict) else None
        if explicit_version is not None:
            try:
                explicit_int = int(explicit_version)
            except (TypeError, ValueError):
                explicit_int = None
        if explicit_int is not None and pipeline_state.get("ai_profile_version_source") == "db_revision":
            return explicit_int

        from kait_os_main.core.common.ai_profile_read_model_cache import (
            get_ai_profile_read_model_cache_version,
        )

        read_model_version = get_ai_profile_read_model_cache_version(owner_user_id or pipeline_state.get("user_id"))
        if explicit_int is None:
            return read_model_version
        return max(explicit_int, read_model_version)

    @staticmethod
    def _profile_cache_key(ai_instance_id: UUID, version: int) -> str:
        return f"ai_profile:{ai_instance_id}:v{version}"

    @staticmethod
    def _get_profile_from_run_cache(
        pipeline_state: dict[str, Any], ai_instance_id: UUID, version: int
    ) -> dict[str, Any] | None:
        run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
        if not isinstance(run_cache, dict):
            return None
        cached = run_cache.get(AiProfileFilter._profile_cache_key(ai_instance_id, version))
        if isinstance(cached, dict):
            return cached
        return None

    @staticmethod
    def _set_profile_to_run_cache(
        pipeline_state: dict[str, Any], ai_instance_id: UUID, version: int, payload: dict[str, Any]
    ) -> None:
        run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
        if not isinstance(run_cache, dict):
            return
        prefix = f"ai_profile:{ai_instance_id}:"
        for key in list(run_cache.keys()):
            if isinstance(key, str) and key.startswith(prefix):
                run_cache.pop(key, None)
        run_cache[AiProfileFilter._profile_cache_key(ai_instance_id, version)] = payload

    @staticmethod
    def _get_org_chart_from_run_cache(pipeline_state: dict[str, Any], cache_key: str) -> str | None:
        run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
        if not isinstance(run_cache, dict):
            return None
        cached = run_cache.get(cache_key)
        if isinstance(cached, str):
            return cached
        return None

    @staticmethod
    def _set_org_chart_to_run_cache(pipeline_state: dict[str, Any], cache_key: str, payload: str) -> None:
        run_cache = pipeline_state.get(PIPELINE_STATE_RUN_CACHE)
        if not isinstance(run_cache, dict):
            return
        parts = cache_key.split(":")
        prefix = ":".join(parts[:2]) + ":" if len(parts) > 2 else cache_key
        for key in list(run_cache.keys()):
            if isinstance(key, str) and key.startswith(prefix) and key != cache_key:
                run_cache.pop(key, None)
        run_cache[cache_key] = payload

    @staticmethod
    def _normalize_optional_category(value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        if text.lower() in {"_uncategorized", "uncategorized", "none", "null"}:
            return None
        return text

    @staticmethod
    def _normalize_optional_purpose(value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @staticmethod
    def _normalize_optional_tags(value: Any) -> list[str]:
        if not isinstance(value, (list, tuple, set)):
            return []
        normalized: list[str] = []
        for raw in value:
            text = str(raw).strip()
            if not text:
                continue
            if text.lower() in {"none", "null"}:
                continue
            normalized.append(text)
        return normalized

    @staticmethod
    def _normalize_category_path_optional(value: Any) -> str | None:
        optional = AiProfileFilter._normalize_optional_category(value)
        if optional is None:
            return None
        try:
            normalized = normalize_category_path(optional)
        except ValueError:
            logger.warning("AIProfileFilter: invalid category path found in org-chart source: %s", optional)
            return None
        if normalized == UNCATEGORIZED_CATEGORY:
            return None
        return normalized

    @staticmethod
    def _resolve_org_chart_root(category: str | None, scope: str) -> str | None:
        if not category:
            return None
        if scope == "current":
            return category
        return category.split(".", 1)[0]

    @staticmethod
    def _is_in_org_scope(category: str | None, root_category: str) -> bool:
        if not category:
            return False
        return category == root_category or category.startswith(f"{root_category}.")

    @staticmethod
    def _build_org_chart_cache_key(
        *,
        ai_instance_id: UUID,
        scope: str,
        root_category: str | None,
        include_ids: bool,
        include_org_purpose: bool,
        version: int,
    ) -> str:
        root_key = root_category or "self"
        include_ids_key = "ids" if include_ids else "attr_only"
        purpose_key = "purpose" if include_org_purpose else "no_purpose"
        return f"ai_org_chart:{ai_instance_id}:v{version}:{scope}:{root_key}:{include_ids_key}:{purpose_key}"

    @staticmethod
    def _org_member_sort_key(member: dict[str, Any]) -> tuple[int, str, str, str]:
        category = str(member.get("category") or "")
        depth = category.count(".")
        name = str(member.get("name") or "").lower()
        instance_id = str(member.get("instance_id") or "")
        return (depth, category, name, instance_id)

    async def _collect_org_members(
        self,
        *,
        current_ai_instance_id: UUID,
        current_name: str,
        current_category: str | None,
        current_purpose: str | None,
        root_category: str | None,
        owner_user_id: UUID | None,
        include_org_purpose: bool,
        version: int,
    ) -> list[dict[str, Any]]:
        current_member: dict[str, Any] = {
            "name": current_name,
            "instance_id": str(current_ai_instance_id),
            "category": current_category,
            "is_current": True,
        }
        if include_org_purpose and current_purpose:
            current_member["purpose"] = current_purpose
        if not root_category or owner_user_id is None:
            return [current_member]

        members_by_id: dict[str, dict[str, Any]] = {str(current_ai_instance_id): current_member}
        try:
            ai_instances = await get_user_ai_profile_snapshots(self.db, owner_user_id, version=version)
        except Exception as exc:
            logger.warning("AIProfileFilter: failed to load org-chart candidates: %s", exc)
            return [current_member]

        for ai_instance in ai_instances:
            instance_uuid = self._coerce_uuid(
                self._read_field(ai_instance, "ai_instance_id") or self._read_field(ai_instance, "instance_id")
            )
            if instance_uuid is None:
                continue

            instance_category = self._normalize_category_path_optional(self._read_field(ai_instance, "category"))
            if not self._is_in_org_scope(instance_category, root_category):
                continue

            name = (self._read_field(ai_instance, "name", "") or "").strip() or "Unnamed AI"
            member_payload = {
                "name": name,
                "instance_id": str(instance_uuid),
                "category": instance_category,
                "is_current": instance_uuid == current_ai_instance_id,
            }
            if include_org_purpose:
                member_purpose = self._normalize_optional_purpose(self._read_field(ai_instance, "purpose"))
                if member_purpose:
                    member_payload["purpose"] = member_purpose
                elif instance_uuid == current_ai_instance_id and current_member.get("purpose"):
                    member_payload["purpose"] = current_member["purpose"]
            members_by_id[str(instance_uuid)] = member_payload

        members = list(members_by_id.values())
        members.sort(key=self._org_member_sort_key)
        return members

    @staticmethod
    def _build_org_tree(
        members: list[dict[str, Any]],
        *,
        root_category: str | None,
    ) -> dict[str, Any]:
        root_path = root_category or "self"
        root: dict[str, Any] = {"path": root_path, "children": {}, "members": []}
        root_parts = root_category.split(".") if root_category else []

        for member in members:
            category = str(member.get("category") or "")
            relative_parts: list[str] = []
            if category:
                category_parts = category.split(".")
                if root_parts and category_parts[: len(root_parts)] == root_parts:
                    relative_parts = category_parts[len(root_parts) :]
                elif not root_parts:
                    relative_parts = category_parts

            current = root
            running_parts = list(root_parts)
            for part in relative_parts:
                running_parts.append(part)
                child = current["children"].get(part)
                if not child:
                    child = {
                        "path": ".".join(running_parts) if running_parts else "self",
                        "children": {},
                        "members": [],
                    }
                    current["children"][part] = child
                current = child
            current["members"].append(member)

        AiProfileFilter._sort_org_tree(root)
        return root

    @staticmethod
    def _sort_org_tree(node: dict[str, Any]) -> None:
        node["members"] = sorted(node.get("members", []), key=AiProfileFilter._org_member_sort_key)

        children = node.get("children", {})
        ordered_children: dict[str, dict[str, Any]] = {}
        for key in sorted(children.keys()):
            child = children[key]
            AiProfileFilter._sort_org_tree(child)
            ordered_children[key] = child
        node["children"] = ordered_children

    @staticmethod
    def _render_org_member_xml(
        member: dict[str, Any],
        *,
        indent: int,
        include_ids: bool,
        include_org_purpose: bool,
    ) -> list[str]:
        pad = " " * indent
        instance_id = str(member.get("instance_id") or "")
        name = str(member.get("name") or "Unnamed AI")
        category = str(member.get("category") or "")
        is_current = bool(member.get("is_current", False))
        purpose = AiProfileFilter._normalize_optional_purpose(member.get("purpose"))

        attrs = [
            f'id="{escape(instance_id)}"',
            f'current="{"true" if is_current else "false"}"',
        ]
        if category:
            attrs.append(f'category="{escape(category)}"')

        lines = [f"{pad}<ai {' '.join(attrs)}>"]
        lines.append(f"{pad}  <name>{escape(name)}</name>")
        if include_ids:
            lines.append(f"{pad}  <instance_id>{escape(instance_id)}</instance_id>")
        if include_org_purpose and purpose:
            lines.append(f"{pad}  <purpose>{escape(purpose)}</purpose>")
        lines.append(f"{pad}</ai>")
        return lines

    @classmethod
    def _render_org_tree_xml(
        cls,
        node: dict[str, Any],
        *,
        indent: int,
        include_ids: bool,
        include_org_purpose: bool,
    ) -> list[str]:
        pad = " " * indent
        path = str(node.get("path") or "self")
        lines = [f'{pad}<category path="{escape(path)}">']

        for member in node.get("members", []):
            lines.extend(
                cls._render_org_member_xml(
                    member,
                    indent=indent + 2,
                    include_ids=include_ids,
                    include_org_purpose=include_org_purpose,
                )
            )

        for child in node.get("children", {}).values():
            lines.extend(
                cls._render_org_tree_xml(
                    child,
                    indent=indent + 2,
                    include_ids=include_ids,
                    include_org_purpose=include_org_purpose,
                )
            )

        lines.append(f"{pad}</category>")
        return lines

    async def _build_org_chart_block(
        self,
        *,
        pipeline_state: dict[str, Any],
        current_ai_instance_id: UUID,
        current_name: str,
        current_category: str | None,
        current_purpose: str | None,
        scope: str,
        include_ids: bool,
        include_org_purpose: bool,
        owner_user_id: UUID | None,
        version: int,
    ) -> str | None:
        root_category = self._resolve_org_chart_root(current_category, scope)
        cache_key = self._build_org_chart_cache_key(
            ai_instance_id=current_ai_instance_id,
            scope=scope,
            root_category=root_category,
            include_ids=include_ids,
            include_org_purpose=include_org_purpose,
            version=version,
        )
        cached = self._get_org_chart_from_run_cache(pipeline_state, cache_key)
        if cached:
            return cached

        members = await self._collect_org_members(
            current_ai_instance_id=current_ai_instance_id,
            current_name=current_name,
            current_category=current_category,
            current_purpose=current_purpose,
            root_category=root_category,
            owner_user_id=owner_user_id,
            include_org_purpose=include_org_purpose,
            version=version,
        )
        tree = self._build_org_tree(members, root_category=root_category)
        chart_root = root_category or "self"

        lines = [
            f'  <ai_intelligence_org_chart root="{escape(chart_root)}" scope="{escape(scope)}">',
            f'    <current_ai id="{escape(str(current_ai_instance_id))}" name="{escape(current_name)}" />',
            # The id attribute is the delegation handle. Say so here, where the
            # model actually reads it: a note that lives only in manifest.json
            # is invisible to the prompt and cannot change behaviour.
            '    <!-- Each <ai id=".."> is a ready target_ai_id for ai_network.delegate,'
            ' continue_ticket and delegate_batch. Choose the peer by name+category and',
            ' pass that id directly; do not spend a lookup to rediscover a UUID that is',
            ' already in front of you. -->',
        ]
        lines.extend(
            self._render_org_tree_xml(
                tree,
                indent=4,
                include_ids=include_ids,
                include_org_purpose=include_org_purpose,
            )
        )
        lines.append("  </ai_intelligence_org_chart>")

        payload = "\n".join(lines)
        self._set_org_chart_to_run_cache(pipeline_state, cache_key, payload)
        return payload

    async def apply(
        self,
        processor,
        pipeline_state: dict[str, Any],
        user_id: UUID | None = None,
        config: dict[str, Any] | None = None,
    ) -> list[ContextPart]:
        """AI 인스턴스 정체성 컨텍스트를 XML 블록으로 생성합니다."""
        org_chart_config = self._resolve_org_chart_config(processor, config)
        directive_version = self._resolve_directive_version(processor, config)
        directives = resolve_directives(directive_version)
        directive_enabled = self._resolve_directive_enablement(processor, config)
        ai_instance_id = self._coerce_uuid(pipeline_state.get("ai_instance_id"))
        if ai_instance_id is None:
            logger.warning("AIProfileFilter: No ai_instance_id found in pipeline_state.")
            return []

        owner_user_id: UUID | None = self._coerce_uuid(user_id) or self._coerce_uuid(pipeline_state.get("user_id"))
        profile_version = self._resolve_profile_version(pipeline_state, owner_user_id)
        cached_profile = self._get_profile_from_run_cache(pipeline_state, ai_instance_id, profile_version)
        if cached_profile is None:
            cached_profile = self._get_profile_from_pipeline_state(
                pipeline_state,
                ai_instance_id,
                owner_user_id=owner_user_id,
                profile_version=profile_version,
            )
            if cached_profile:
                self._set_profile_to_run_cache(pipeline_state, ai_instance_id, profile_version, cached_profile)
        if cached_profile is None and owner_user_id is not None and (profile_version > 0 or org_chart_config["show_org_chart"]):
            try:
                cached_profile = await get_ai_profile_snapshot_for_user(
                    self.db,
                    user_id=owner_user_id,
                    ai_instance_id=ai_instance_id,
                    version=profile_version,
                )
            except Exception as exc:
                logger.debug("AIProfileFilter: failed to read current profile snapshot cache: %s", exc)
                cached_profile = None
            if cached_profile:
                self._set_profile_to_run_cache(pipeline_state, ai_instance_id, profile_version, cached_profile)

        if cached_profile:
            name = cached_profile.get("name", "Unnamed AI")
            description = cached_profile.get("description", "No description provided.")
            purpose = self._normalize_optional_purpose(cached_profile.get("purpose"))
            category = self._normalize_optional_category(cached_profile.get("category"))
            tags = self._normalize_optional_tags(cached_profile.get("tags"))
            instance_id_value = str(cached_profile.get("instance_id", ai_instance_id))
            owner_user_id = self._coerce_uuid(cached_profile.get("user_id"))
        else:
            ai_instance = await crud_cognitive_architecture.get_ai_instance(self.db, ai_instance_id)
            if not ai_instance:
                logger.warning(f"AIProfileFilter: AIInstance with ID {ai_instance_id} not found in the database.")
                return []

            name = (getattr(ai_instance, "name", "") or "").strip() or "Unnamed AI"
            description = (getattr(ai_instance, "description", "") or "").strip() or "No description provided."
            purpose = self._normalize_optional_purpose(getattr(ai_instance, "purpose", None))
            category = self._normalize_optional_category(getattr(ai_instance, "category", None))
            tags = self._normalize_optional_tags(getattr(ai_instance, "tags", None))
            instance_id_value = str(ai_instance.ai_instance_id)
            owner_user_id = self._coerce_uuid(getattr(ai_instance, "user_id", None))

            cache_payload: dict[str, Any] = {
                "name": name,
                "description": description,
                "instance_id": instance_id_value,
            }
            if owner_user_id:
                cache_payload["user_id"] = str(owner_user_id)
            if purpose:
                cache_payload["purpose"] = purpose
            if category:
                cache_payload["category"] = category
            if tags:
                cache_payload["tags"] = tags
            self._set_profile_to_run_cache(pipeline_state, ai_instance_id, profile_version, cache_payload)

        if owner_user_id is None:
            owner_user_id = self._coerce_uuid(user_id) or self._coerce_uuid(pipeline_state.get("user_id"))

        identity_lines = [
            "  <identity>",
            f"    <name>{escape(name)}</name>",
            f"    <description>{escape(description)}</description>",
            f"    <instance_id>{escape(instance_id_value)}</instance_id>",
        ]
        if purpose:
            identity_lines.append(f"    <purpose>{escape(purpose)}</purpose>")
        if category:
            identity_lines.append(f"    <category>{escape(category)}</category>")
        if tags:
            identity_lines.append("    <tags>")
            identity_lines.extend(f"      <tag>{escape(tag)}</tag>" for tag in tags)
            identity_lines.append("    </tags>")
        identity_lines.append("  </identity>")

        # The presentation surface catalog is a separate filter: it describes the
        # output surface every text-producing processor shares, not this identity.
        prompt_lines = [
            "<identity_profile>",
            f"  <core_directive>You are &quot;{escape(name)}&quot;.</core_directive>",
        ]
        for tag, directive_name in DIRECTIVE_TAGS:
            if directive_enabled[tag]:
                prompt_lines.append(f"  <{tag}>{directives[directive_name]}</{tag}>")
        prompt_lines.extend(identity_lines)
        if org_chart_config["show_org_chart"]:
            normalized_category_for_graph = self._normalize_category_path_optional(category)
            org_chart_block = await self._build_org_chart_block(
                pipeline_state=pipeline_state,
                current_ai_instance_id=ai_instance_id,
                current_name=name,
                current_category=normalized_category_for_graph,
                current_purpose=purpose,
                scope=org_chart_config["org_chart_scope"],
                include_ids=org_chart_config["include_ids"],
                include_org_purpose=org_chart_config["include_org_purpose"],
                owner_user_id=owner_user_id,
                version=profile_version,
            )
            if org_chart_block:
                prompt_lines.extend(org_chart_block.splitlines())
        prompt_lines.append("</identity_profile>")

        prompt = "\n".join(prompt_lines)

        spans = []
        offset = 0
        for line in prompt_lines[:prompt_lines.index("  </identity>")]:
            if line.startswith(("    <description>", "    <purpose>")):
                spans.extend(prompt_reference_spans(line, offset=offset))
            offset += len(line) + 1
        metadata = {
            "source_filter": "ai_profile_filter",
            "directive_version": directive_version,
            "disabled_directives": [tag for tag, _ in DIRECTIVE_TAGS if not directive_enabled[tag]],
        }
        if spans:
            metadata[REFERENCE_SPANS] = spans
        return [ContextPart(type="system_prompt", content=prompt, metadata=metadata)]
