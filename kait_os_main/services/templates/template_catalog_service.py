from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.crud.ai import crud_cognitive_architecture, crud_template
from kait_os_main.crud.templates import crud_custom_templates
from kait_os_main.crud.user import crud_user_tool_templates, crud_user_tools
from kait_os_main.schemas.cognitive_architecture import (
    normalize_trigger_config,
    normalize_trigger_invocation_limits,
    normalize_trigger_type,
)
from kait_os_main.schemas.template_catalog import (
    CustomTemplateCreate,
    CustomTemplateRecord,
    CustomTemplateUpdate,
    TemplateCaptureAIStateRequest,
    TemplateCatalogEntry,
    TemplateForkRequest,
    TemplateMaterializeResponse,
    TemplatePromoteSystemRequest,
    TemplatePromoteSystemResponse,
    TemplateResolveResponse,
)
from kait_os_main.schemas.ai_export import (
    AIExportData,
    AIImportRequest,
    ConnectorProfilePortabilityMarker,
    strip_nonportable_connector_state,
)
from kait_os_main.services.ai.export_service import AIExportService, AIImportService
from kait_os_main.services.system.provider_credentials_projection import (
    build_provider_availability_index,
)
from kait_os_main.template_catalog.adapters.custom_templates import adapt_custom_template
from kait_os_main.template_catalog.adapters.legacy_ai_templates import adapt_ai_template
from kait_os_main.template_catalog.loader import SYSTEM_TEMPLATE_ROOT, load_system_templates
from kait_os_main.services.templates.materialize_apply import (
    apply_context_filter_combo_to_processor,
    apply_llm_config_to_processor,
    apply_tool_combo_to_processor,
    apply_trigger_to_ai_instance,
)
from kait_os_main.template_catalog.adapters.legacy_user_tool_templates import adapt_user_tool_template


def _flatten_template_llm_config(config_payload: dict) -> dict:
    root = dict(config_payload or {})
    nested_config = root.pop("config", None)
    if isinstance(nested_config, dict):
        root.update(nested_config)
    return root


def _context_filter_perception_config_patch(payload: dict) -> dict:
    patch = dict((payload or {}).get("perception_config_patch") or {})
    overrides = (payload or {}).get("filter_overrides")
    if isinstance(overrides, dict):
        filter_configs = dict(patch.get("filter_configs") or {})
        filter_configs.update(overrides)
        patch["filter_configs"] = filter_configs
    return patch


def _normalize_slug(value: str) -> str:
    normalized = re.sub(r"[^0-9A-Za-z가-힣_-]+", "_", value.strip()).strip("_").lower()
    normalized = re.sub(r"_+", "_", normalized)
    return normalized[:160] or "ai_state_snapshot"


def _ai_state_export_payload(entry: TemplateCatalogEntry) -> dict | None:
    payload = dict(entry.payload or {})
    # Missing markers are accepted for old templates and normalize to the safe
    # omission contract. A marker that claims Connector Profile state is carried
    # cannot validate because every includes_* field is Literal[False].
    ConnectorProfilePortabilityMarker.model_validate(
        payload.get("connector_profile_portability") or {}
    )
    if payload.get("snapshot_kind") == "ai_full_state" and isinstance(payload.get("export_data"), dict):
        return strip_nonportable_connector_state(dict(payload["export_data"]))
    if {"ai_instance", "processors", "filters", "tools"}.issubset(payload.keys()):
        return strip_nonportable_connector_state(payload)
    return None


def _blueprint_provider_targets(export_payload: dict) -> list[tuple[str, str, str]]:
    """(processor name, provider, auth_mode) for every llm processor in a blueprint."""
    targets: list[tuple[str, str, str]] = []
    for proc in export_payload.get("processors") or []:
        if not isinstance(proc, dict):
            continue
        cfg = proc.get("config") if isinstance(proc.get("config"), dict) else {}
        provider = str(cfg.get("provider") or "").strip().lower()
        if not provider:
            continue
        auth_mode = str(cfg.get("auth_mode") or cfg.get("auth_method") or "").strip()
        targets.append((str(proc.get("name") or "processor"), provider, auth_mode))
    return targets


class TemplateCatalogService:
    def __init__(self, db: AsyncSession, user_id: UUID):
        self.db = db
        self.user_id = user_id

    async def list_templates(
        self,
        *,
        scope: Literal["system", "custom", "all"] = "all",
        family: str | None = None,
        status: str | None = "active",
        q: str | None = None,
    ) -> list[TemplateCatalogEntry]:
        items: list[TemplateCatalogEntry] = []

        if scope in ("system", "all"):
            items.extend(load_system_templates())

        if scope in ("custom", "all"):
            items.extend(await self._load_custom_scope_templates(status=status, family=family))

        items = self._filter(items, family=family, status=status, q=q)
        items.sort(key=lambda x: (x.scope, x.family, x.name.lower()))
        return items

    async def get_template(self, template_id: str) -> TemplateCatalogEntry | None:
        items = await self.list_templates(scope="all", status=None)
        for item in items:
            if item.template_id == template_id:
                return item
        return None

    async def resolve_template(self, template_id: str, target_type: str) -> TemplateResolveResponse:
        entry = await self.get_template(template_id)
        if entry is None:
            raise ValueError(f"Template not found: {template_id}")

        if entry.family == "tool_combo":
            return await self._resolve_tool_combo(entry, target_type)

        if entry.family == "llm_config":
            return TemplateResolveResponse(
                template_id=entry.template_id,
                family=entry.family,
                target_type=target_type,
                patch_preview={"config": _flatten_template_llm_config(entry.payload)},
                warnings=[],
            )

        if entry.family == "trigger":
            payload = dict(entry.payload or {})
            trigger_type = normalize_trigger_type(payload.get("trigger_type"))
            trigger_config = normalize_trigger_config(trigger_type, payload.get("config"))
            normalized = normalize_trigger_invocation_limits(
                {
                    "type": trigger_type,
                    "config": trigger_config,
                    "max_invocations": payload.get("max_invocations"),
                }
            )
            if "input_payload" in payload:
                normalized["input_payload"] = payload.get("input_payload")
            return TemplateResolveResponse(
                template_id=entry.template_id,
                family=entry.family,
                target_type=target_type,
                patch_preview=normalized,
                warnings=[],
            )

        return TemplateResolveResponse(
            template_id=entry.template_id,
            family=entry.family,
            target_type=target_type,
            patch_preview={"payload": entry.payload},
            warnings=[f"resolve preview is not yet specialized for family={entry.family} in Phase 1"],
        )

    async def create_custom_template(self, template_data: CustomTemplateCreate) -> CustomTemplateRecord:
        row = await crud_custom_templates.create_custom_template(
            db=self.db,
            user_id=self.user_id,
            template_data=template_data,
        )
        return CustomTemplateRecord.model_validate(row)

    async def capture_ai_state_template(
        self,
        *,
        ai_instance_id: UUID,
        request: TemplateCaptureAIStateRequest,
    ) -> CustomTemplateRecord:
        ai_instance = await crud_cognitive_architecture.get_ai_instance(self.db, ai_instance_id, self.user_id)
        if ai_instance is None:
            raise LookupError("AI instance not found")

        export_data = await AIExportService.export_ai(
            db=self.db,
            ai_instance_id=ai_instance_id,
            user_id=self.user_id,
            include_system_tools=request.include_system_tools,
            include_profile_image=request.include_profile_image,
        )
        export_payload = strip_nonportable_connector_state(
            AIExportService.prepare_export_payload(export_data)
        )
        template_name = request.name or f"{ai_instance.name} Full State"
        template_slug = request.slug or _normalize_slug(template_name)
        template_category = request.category or getattr(ai_instance, "category", None) or "ai/full-state"
        template_tags = request.tags if request.tags is not None else ["ai-state", "full-state"]

        row = await crud_custom_templates.create_custom_template(
            db=self.db,
            user_id=self.user_id,
            template_data=CustomTemplateCreate(
                family="ai_blueprint",
                slug=template_slug,
                name=template_name,
                description=request.description if request.description is not None else ai_instance.description,
                category=template_category,
                tags=template_tags,
                status="active",
                payload_schema_version=2,
                payload={
                    "snapshot_kind": "ai_full_state",
                    "snapshot_version": 1,
                    "connector_profile_portability": ConnectorProfilePortabilityMarker().model_dump(
                        mode="json"
                    ),
                    "export_data": export_payload,
                },
                source_kind="ai_full_state_snapshot",
                source_ref=str(ai_instance_id),
            ),
        )
        return CustomTemplateRecord.model_validate(row)

    async def _provider_connection_warnings(self, export_payload: dict) -> list[str]:
        """Warn when a materialized processor uses a provider the user has not connected.

        Importing a blueprint does not validate provider credentials, so a fresh
        install could create an AI whose first turn fails with "OAuth access token
        is required". Report that at materialize time instead of at first chat.
        """
        targets = _blueprint_provider_targets(export_payload)
        if not targets:
            return []
        providers = list(dict.fromkeys(provider for _name, provider, _auth in targets))
        try:
            availability = await build_provider_availability_index(self.db, self.user_id, providers)
        except Exception:
            return []
        warnings: list[str] = []
        for name, provider, auth_mode in targets:
            state = availability.get(provider) or {}
            if state.get("status") == "available":
                continue
            setup = ", ".join(str(item) for item in (state.get("setup") or []))
            auth_note = f" (auth: {auth_mode})" if auth_mode else ""
            setup_note = f" Needed: {setup}." if setup else ""
            warnings.append(
                f"Processor '{name}' uses provider '{provider}'{auth_note}, which is not connected yet."
                f"{setup_note} The AI was created, but its first conversation will fail until you"
                " connect this provider in Settings > Providers or switch the processor to one you have configured."
            )
        return warnings


    async def materialize_template(
        self,
        *,
        template_id: str,
        target_type: str,
        target_id: UUID | None = None,
        trigger_id: str | None = None,
        new_name: str | None = None,
        skip_existing: bool = True,
    ) -> TemplateMaterializeResponse:
        entry = await self.get_template(template_id)
        if entry is None:
            raise LookupError(f"Template not found: {template_id}")

        if entry.family == "tool_combo" and target_type == "processor_unit":
            if target_id is None:
                raise ValueError("processor_unit materialize requires target_id")
            processor = await crud_cognitive_architecture.get_processor_unit(self.db, target_id)
            if processor is None or processor.user_id != self.user_id:
                raise LookupError("Processor not found")
            result = await apply_tool_combo_to_processor(
                db=self.db,
                processor=processor,
                user_id=self.user_id,
                tool_refs=list((entry.payload or {}).get("tool_refs") or []),
            )
            return TemplateMaterializeResponse(
                template_id=entry.template_id,
                family=entry.family,
                **result,
            )

        if entry.family == "context_filter_combo" and target_type == "processor_unit":
            if target_id is None:
                raise ValueError("processor_unit materialize requires target_id")
            processor = await crud_cognitive_architecture.get_processor_unit(self.db, target_id)
            if processor is None or processor.user_id != self.user_id:
                raise LookupError("Processor not found")
            result = await apply_context_filter_combo_to_processor(
                db=self.db,
                processor=processor,
                user_id=self.user_id,
                filter_refs=list((entry.payload or {}).get("filter_refs") or []),
                perception_config_patch=_context_filter_perception_config_patch(entry.payload),
            )
            return TemplateMaterializeResponse(
                template_id=entry.template_id,
                family=entry.family,
                **result,
            )

        if entry.family == "llm_config" and target_type == "processor_unit":
            if target_id is None:
                raise ValueError("processor_unit materialize requires target_id")
            processor = await crud_cognitive_architecture.get_processor_unit(self.db, target_id)
            if processor is None or processor.user_id != self.user_id:
                raise LookupError("Processor not found")
            result = await apply_llm_config_to_processor(
                db=self.db,
                processor=processor,
                config_payload=dict(entry.payload or {}),
            )
            return TemplateMaterializeResponse(
                template_id=entry.template_id,
                family=entry.family,
                **result,
            )

        if entry.family == "trigger" and target_type == "ai_instance":
            if target_id is None:
                raise ValueError("trigger materialize requires target_id")
            if not trigger_id or not str(trigger_id).strip():
                raise ValueError("trigger materialize requires trigger_id")
            ai_instance = await crud_cognitive_architecture.get_ai_instance(self.db, target_id, self.user_id)
            if ai_instance is None:
                raise LookupError("AI instance not found")
            trigger_payload = dict(entry.payload or {})
            trigger_payload["trigger_id"] = str(trigger_id).strip()
            result = await apply_trigger_to_ai_instance(
                db=self.db,
                ai_instance=ai_instance,
                trigger_payload=trigger_payload,
            )
            return TemplateMaterializeResponse(
                template_id=entry.template_id,
                family=entry.family,
                **result,
            )

        if entry.family == "ai_blueprint" and target_type == "ai_instance":
            export_payload = _ai_state_export_payload(entry)
            if export_payload is None:
                raise ValueError("ai_blueprint materialize requires ai_full_state export_data payload")
            import_request = AIImportRequest(
                export_data=AIExportData.model_validate(export_payload),
                new_name=new_name,
                import_processors=True,
                import_filters=True,
                import_user_tools=True,
                skip_existing=skip_existing,
            )
            import_result = await AIImportService.import_ai(
                db=self.db,
                request=import_request,
                user_id=self.user_id,
            )
            if not import_result.success or not import_result.ai_instance_id:
                raise ValueError("AI state template materialize failed: " + "; ".join(import_result.errors or []))
            return TemplateMaterializeResponse(
                template_id=entry.template_id,
                family=entry.family,
                target_type="ai_instance",
                target_id=import_result.ai_instance_id,
                applied_fields=[
                    "ai_instance",
                    "processors",
                    "filters",
                    "tools",
                    "corpus_imprints",
                    "corpus_edges",
                ],
                patch_preview={
                    "ai_instance_id": import_result.ai_instance_id,
                    "primary_processor_id": import_result.id_mapping.get("processor_primary"),
                    "id_mapping": import_result.id_mapping,
                    "processors_created": import_result.processors_created,
                    "filters_created": import_result.filters_created,
                    "tools_created": import_result.tools_created,
                    "corpus_imprints_created": import_result.corpus_imprints_created,
                    "corpus_edges_created": import_result.corpus_edges_created,

                    "connector_profile_portability": import_result.connector_profile_portability.model_dump(
                        mode="json"
                    ),
                },
                warnings=list(import_result.warnings)
                + await self._provider_connection_warnings(export_payload),
            )

        raise ValueError(
            f"unsupported materialize combination: family={entry.family} target_type={target_type}"
        )

    async def update_custom_template(self, template_id: UUID, template_update: CustomTemplateUpdate) -> CustomTemplateRecord | None:
        row = await crud_custom_templates.update_custom_template(
            db=self.db,
            user_id=self.user_id,
            template_id=template_id,
            template_update=template_update,
        )
        if row is None:
            return None
        return CustomTemplateRecord.model_validate(row)

    async def delete_custom_template(self, template_id: UUID) -> bool:
        return await crud_custom_templates.delete_custom_template(
            db=self.db,
            user_id=self.user_id,
            template_id=template_id,
        )

    async def promote_template_to_system(
        self,
        *,
        template_id: str,
        request: TemplatePromoteSystemRequest,
    ) -> TemplatePromoteSystemResponse:
        source = await self.get_template(template_id)
        if source is None:
            raise LookupError(f"Template not found: {template_id}")
        if source.scope == "system" and not request.overwrite:
            raise ValueError("Template is already system-scoped; set overwrite=true to rewrite the system file")

        slug = request.slug or _normalize_slug(source.slug or source.name)
        family = source.family
        relative_ref = f"template_catalog/system/{family}/{slug}.json"
        system_entry = TemplateCatalogEntry(
            template_id=f"system:{family}:{slug}",
            scope="system",
            family=family,
            name=request.name or source.name,
            slug=slug,
            description=request.description if request.description is not None else source.description,
            category=request.category if request.category is not None else source.category,
            tags=request.tags if request.tags is not None else source.tags,
            status="active",
            payload_schema_version=source.payload_schema_version,
            payload=source.payload,
            source={"kind": "system_manifest", "ref": relative_ref},
            materialization=source.materialization,
        )

        target_path = (SYSTEM_TEMPLATE_ROOT / family / f"{slug}.json").resolve()
        root = SYSTEM_TEMPLATE_ROOT.resolve()
        if root not in target_path.parents:
            raise ValueError("Resolved system template path escapes template root")
        if target_path.exists() and not request.overwrite:
            raise ValueError(f"System template already exists: {family}/{slug}.json")

        target_path.parent.mkdir(parents=True, exist_ok=True)
        payload = system_entry.model_dump(mode="json", exclude_none=True)
        target_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
            encoding="utf-8",
        )

        return TemplatePromoteSystemResponse(
            template_id=system_entry.template_id,
            family=family,
            slug=slug,
            path=str(Path("template_catalog") / "system" / family / f"{slug}.json"),
            entry=system_entry,
        )

    async def fork_template(self, source_template_id: str, fork: TemplateForkRequest) -> CustomTemplateRecord:
        source = await self.get_template(source_template_id)
        if source is None:
            raise ValueError(f"Template not found: {source_template_id}")

        row = await crud_custom_templates.create_custom_template(
            db=self.db,
            user_id=self.user_id,
            template_data=CustomTemplateCreate(
                family=source.family,
                slug=fork.slug,
                name=fork.name,
                description=fork.description if fork.description is not None else source.description,
                category=fork.category if fork.category is not None else source.category,
                tags=fork.tags if fork.tags is not None else source.tags,
                payload_schema_version=source.payload_schema_version,
                payload=source.payload,
                source_kind=source.source.kind,
                source_ref=source.template_id,
            ),
        )
        return CustomTemplateRecord.model_validate(row)

    async def _load_custom_scope_templates(
        self,
        *,
        status: str | None,
        family: str | None,
    ) -> list[TemplateCatalogEntry]:
        items: list[TemplateCatalogEntry] = []

        custom_rows = await crud_custom_templates.list_custom_templates(
            db=self.db,
            user_id=self.user_id,
            family=family,
            status=status,
        )
        items.extend(adapt_custom_template(row) for row in custom_rows)

        ai_rows = await crud_template.list_templates(
            db=self.db,
            user_id=self.user_id,
            include_public=True,
        )
        items.extend(adapt_ai_template(row) for row in ai_rows)

        if status is None:
            active_tool_rows = await crud_user_tool_templates.list_user_tool_templates(
                db=self.db,
                user_id=self.user_id,
                is_active=True,
            )
            archived_tool_rows = await crud_user_tool_templates.list_user_tool_templates(
                db=self.db,
                user_id=self.user_id,
                is_active=False,
            )
            tool_rows = [*active_tool_rows, *archived_tool_rows]
        else:
            tool_rows = await crud_user_tool_templates.list_user_tool_templates(
                db=self.db,
                user_id=self.user_id,
                is_active=True if status != "archived" else False,
            )
        items.extend(adapt_user_tool_template(row) for row in tool_rows)

        return items

    async def _resolve_tool_combo(self, entry: TemplateCatalogEntry, target_type: str) -> TemplateResolveResponse:
        tool_refs = list((entry.payload or {}).get("tool_refs") or [])

        available_names: set[str] = set()
        try:
            from kait_os_main.tools.tool_registry import get_all_tool_names

            available_names.update(get_all_tool_names())
        except Exception:
            pass

        user_tools = await crud_user_tools.get_user_tools(
            db=self.db,
            user_id=self.user_id,
            is_active=True,
        )
        available_names.update(tool.name for tool in user_tools if getattr(tool, "name", None))

        resolved = [name for name in tool_refs if name in available_names]
        missing = [name for name in tool_refs if name not in available_names]

        return TemplateResolveResponse(
            template_id=entry.template_id,
            family=entry.family,
            target_type=target_type,
            patch_preview={
                "allowed_tools": resolved,
                "resolved_tool_names": resolved,
                "missing_tool_names": missing,
            },
            warnings=[] if not missing else [f"missing tools: {', '.join(missing)}"],
        )

    def _filter(
        self,
        items: list[TemplateCatalogEntry],
        *,
        family: str | None,
        status: str | None,
        q: str | None,
    ) -> list[TemplateCatalogEntry]:
        result = items
        if family:
            result = [item for item in result if item.family == family]
        if status:
            result = [item for item in result if item.status == status]
        if q:
            ql = q.strip().lower()
            result = [
                item
                for item in result
                if ql in item.name.lower()
                or ql in (item.description or "").lower()
                or ql in item.category.lower()
            ]
        return result
