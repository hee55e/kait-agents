from __future__ import annotations

from kait_os_main.db_models.custom_template import CustomTemplate
from kait_os_main.schemas.template_catalog import (
    TemplateCatalogEntry,
    TemplateCatalogMaterialization,
    TemplateCatalogSource,
)


def adapt_custom_template(row: CustomTemplate) -> TemplateCatalogEntry:
    applies_to_map: dict[str, list[str]] = {
        "ai_blueprint": ["ai_instance"],
        "ai_profile": ["ai_instance"],
        "context_filter_combo": ["processor_unit"],
        "tool_combo": ["processor_unit", "llm_node"],
        "llm_config": ["processor_unit", "llm_node"],
        "corpus_bundle": ["corpus_selection"],
        "trigger": ["trigger_definition"],
    }
    mode_map: dict[str, str] = {
        "ai_blueprint": "instantiate",
        "trigger": "instantiate",
        "llm_config": "merge",
    }
    return TemplateCatalogEntry(
        template_id=f"custom:{row.template_id}",
        scope="custom",
        family=row.family,
        name=row.name,
        slug=row.slug,
        description=row.description,
        category=row.category,
        tags=list(row.tags or []),
        status=row.status,
        payload_schema_version=row.payload_schema_version,
        payload=row.payload or {},
        source=TemplateCatalogSource(
            kind=row.source_kind or "custom_db",
            ref=row.source_ref or str(row.template_id),
        ),
        materialization=TemplateCatalogMaterialization(
            applies_to=applies_to_map.get(row.family, []),
            mode=mode_map.get(row.family, "replace"),
        ),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )
