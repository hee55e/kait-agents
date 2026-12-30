from __future__ import annotations

from kait_os_main.db_models.template import AITemplate
from kait_os_main.schemas.ai_export import (
    ConnectorProfilePortabilityMarker,
    strip_nonportable_connector_state,
)
from kait_os_main.schemas.template_catalog import (
    TemplateCatalogEntry,
    TemplateCatalogMaterialization,
    TemplateCatalogSource,
)


def adapt_ai_template(row: AITemplate) -> TemplateCatalogEntry:
    return TemplateCatalogEntry(
        template_id=f"legacy:ai_template:{row.template_id}",
        scope="custom",
        family="ai_blueprint",
        name=row.name,
        slug=str(row.template_id),
        description=row.description,
        category=row.category,
        tags=list(row.tags or []),
        status="active",
        payload_schema_version=1,
        payload={
            "graph": strip_nonportable_connector_state(row.cognitive_pipeline or {}),
            "node_configs": strip_nonportable_connector_state(row.processor_configs or {}),
            "connector_profile_portability": ConnectorProfilePortabilityMarker().model_dump(
                mode="json"
            ),
        },
        source=TemplateCatalogSource(
            kind="legacy_ai_template",
            ref=str(row.template_id),
        ),
        materialization=TemplateCatalogMaterialization(
            applies_to=["ai_instance"],
            mode="instantiate",
        ),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )
