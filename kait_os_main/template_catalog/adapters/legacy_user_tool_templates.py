from __future__ import annotations

from kait_os_main.db_models.user_tool_templates import UserToolTemplate
from kait_os_main.schemas.template_catalog import (
    TemplateCatalogEntry,
    TemplateCatalogMaterialization,
    TemplateCatalogSource,
)


def adapt_user_tool_template(row: UserToolTemplate) -> TemplateCatalogEntry:
    return TemplateCatalogEntry(
        template_id=f"legacy:user_tool_template:{row.template_id}",
        scope="custom",
        family="tool_combo",
        name=row.name,
        slug=str(row.template_id),
        description=row.description,
        category=row.category,
        tags=[],
        status="active" if row.is_active else "archived",
        payload_schema_version=1,
        payload={
            "tool_refs": list(row.tool_names or []),
            "resolution_policy": "allow_partial",
        },
        source=TemplateCatalogSource(
            kind="legacy_user_tool_template",
            ref=str(row.template_id),
        ),
        materialization=TemplateCatalogMaterialization(
            applies_to=["processor_unit", "llm_node"],
            mode="replace",
        ),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )
