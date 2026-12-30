from __future__ import annotations

import logging
from typing import Any

from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.schemas.context import ContextPart

from .surface_catalog_directive import (
    OPT_IN_SURFACES,
    SURFACE_DIRECTIVE_BLOCKS,
    build_surface_directive,
)

logger = logging.getLogger(__name__)

#: Surfaces that can be switched off one at a time. The order is the order they appear in a reply.
SURFACE_NAMES: tuple[str, ...] = tuple(SURFACE_DIRECTIVE_BLOCKS)


def _disabled_surfaces(config: Any) -> set[str]:
    """Which declared surfaces this processor turned off.

    Only an explicit ``False`` disables. A missing key, a missing config, or a non-boolean value all
    keep the surface on, because the default is "everything is available" and a typo must not
    silently remove a capability the model was relying on. ``enabled`` is the whole-filter switch
    and is read the same way.
    """
    if not isinstance(config, dict):
        return set()
    return {name for name in SURFACE_NAMES if config.get(name) is False}


def _enabled_surfaces(config: Any) -> list[str]:
    """Which surfaces this processor should be told about, in reply order.

    Two different defaults coexist on purpose. A normal surface is on unless explicitly disabled,
    because a typo must not silently remove a capability. An opt-in surface is off unless explicitly
    enabled, because teaching the model to emit a marker while a client that cannot read it is still
    installed turns a presentation feature into visible garbage. The opt-in set is declared beside
    the surfaces themselves; this function only honours it.

    The distinction has to live here rather than in ``build_surface_directive``'s ``enabled=None``
    branch: this filter always passes an explicit list, so a default expressed only in that branch
    would never run and the opt-in surface would be on for every processor.
    """
    disabled = _disabled_surfaces(config)
    explicit = config if isinstance(config, dict) else {}
    return [
        name
        for name in SURFACE_NAMES
        if name not in disabled and (name not in OPT_IN_SURFACES or explicit.get(name) is True)
    ]


def _surface_options(config: Any) -> dict[str, dict[str, Any]]:
    """Per-surface settings, keyed by surface name.

    A surface's own preference is stored as `<surface>-<setting>` in the same flat config Studio
    already writes, so adding one does not need a nested schema the filter editor would have to
    learn. Values are passed through untouched: the directive module owns which values are legal
    and what the default is, so this layer cannot disagree with the contract.
    """
    if not isinstance(config, dict):
        return {}
    options: dict[str, dict[str, Any]] = {}
    for name in SURFACE_NAMES:
        prefix = f"{name}-"
        per_surface = {
            key[len(prefix):]: value
            for key, value in config.items()
            if key.startswith(prefix) and not isinstance(value, bool)
        }
        if per_surface:
            options[name] = per_surface
    return options


class SurfaceCatalogFilter(BaseContextFilter):
    """Read-only disclosure of the assistant presentation surfaces.

    SSOT boundary:
    - ``kait_os_main/contracts/rich_media_surface.json`` owns every kait-media
      layout, field, count and limit. This filter only phrases them.
    - ``kait_os_main/contracts/choice_surface.json`` owns the kait-choice wire shape.
    - ``kait_os_main/contracts/ui_surface.json`` owns the kait-ui payload bound, frame
      bounds, sandbox set and bridge message names.
    - Studio owns parsing, validation and rendering. This filter renders nothing.
    - It is not a runtime registry and grants no authority to a payload.

    Why this is its own filter rather than part of ``ai_profile``: the directive
    describes the *output surface*, which every text-producing processor shares,
    while ``ai_profile`` describes *who* a processor is and is therefore bound
    per AI instance with per-instance caching. Declaring the surface inside the
    identity filter made the directive reach only the processors that happened to
    list ``ai_profile`` in their perception pipeline.

    Per-surface switching lives here rather than in the pipeline-ordering layer because
    turning off one card is not the same decision as removing the whole contract: a
    processor that never wants a dynamic card still wants media and choice cards, and
    dropping the filter to express that would cost it all three.
    """

    filter_type = "surface_catalog"
    requires_database = False

    def __init__(self, db_connection: Any | None = None) -> None:
        super().__init__(db_connection)

    async def apply(
        self,
        processor: Any | None = None,
        pipeline_state: dict[str, Any] | None = None,
        user_id: Any | None = None,
        config: Any | None = None,
        **_: Any,
    ) -> list[ContextPart]:
        # `config` arrives because the manifest declares `apply_signature: configurable` with
        # `config_source: processor.config.surface_catalog` — the same key Studio's filter editor
        # writes. Reading the perception_config store here instead would make the Studio toggle
        # unreachable, which is the exact failure this replaced.
        if isinstance(config, dict) and config.get("enabled") is False:
            return []

        disabled = _disabled_surfaces(config)
        enabled_surfaces = _enabled_surfaces(config)
        if not enabled_surfaces:
            # Every surface individually off is a real answer, not a reason to fall back to all.
            return []

        options = _surface_options(config)

        return [
            ContextPart(
                type="system_prompt",
                content=f"<surface_catalog>{build_surface_directive(enabled_surfaces, options)}</surface_catalog>",
                metadata={
                    "source_filter": "surface_catalog_filter",
                    "surface_count": len(enabled_surfaces),
                    "surfaces": enabled_surfaces,
                    "disabled_surfaces": sorted(disabled),
                    "contract_path": "kait_os_main/contracts/rich_media_surface.json",
                    "choice_contract_path": "kait_os_main/contracts/choice_surface.json",
                    "ui_contract_path": "kait_os_main/contracts/ui_surface.json",
                    "runtime_registry": False,
                    "renders": False,
                    "side_effects": False,
                },
            )
        ]
