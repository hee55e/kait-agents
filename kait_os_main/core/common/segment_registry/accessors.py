from __future__ import annotations

from typing import Any


class SegmentRegistryAccessorMixin:
    """Segment type metadata accessor methods."""

    # =========================================================================
    # Behavior Accessors
    # =========================================================================

    def get_persist_default(self, type_name: str) -> bool:
        type_def = self.get_type(type_name)
        if not type_def:
            return False
        return type_def.get("behavior", {}).get("persist", {}).get("default", False)

    def get_stream_default(self, type_name: str) -> bool:
        type_def = self.get_type(type_name)
        if not type_def:
            return True
        return type_def.get("behavior", {}).get("stream", {}).get("default", True)

    # =========================================================================
    # Style Accessors
    # =========================================================================

    def get_style_preset(self, type_name: str) -> str | None:
        type_def = self.get_type(type_name)
        if not type_def:
            return None
        return type_def.get("style", {}).get("preset")

    # =========================================================================
    # Style Schema Accessors
    # =========================================================================

    def get_style_schema(self, type_name: str) -> dict[str, Any] | None:
        canonical = self.canonicalize_type_name(type_name)
        return self._styles.get(canonical)

    def has_style_schema(self, type_name: str) -> bool:
        canonical = self.canonicalize_type_name(type_name)
        return canonical in self._styles

    def list_styleable_types(self) -> list[str]:
        self._ensure_loaded()
        return list(self._styles.keys())

    def get_style_presets(self, type_name: str) -> list[dict[str, Any]]:
        style_def = self.get_style_schema(type_name)
        if not style_def:
            return []
        return style_def.get("presets", [])

    # =========================================================================
    # Frontend Template Accessors
    # =========================================================================

    def get_frontend_templates(self, type_name: str) -> list[str]:
        type_def = self.get_type(type_name)
        if not type_def:
            return []
        return type_def.get("frontend", {}).get("available_templates", [])

    def get_default_template(self, type_name: str) -> str | None:
        type_def = self.get_type(type_name)
        if not type_def:
            return None
        return type_def.get("frontend", {}).get("default_template")

    def get_template_hints(self, type_name: str) -> dict[str, str]:
        type_def = self.get_type(type_name)
        if not type_def:
            return {}
        return type_def.get("frontend", {}).get("template_hints", {})

    def get_category(self, type_name: str) -> str | None:
        type_def = self.get_type(type_name)
        if not type_def:
            return None
        return type_def.get("category")
