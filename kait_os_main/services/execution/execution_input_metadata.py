"""Metadata-only execution turn identity shared by runtime consumers."""
from __future__ import annotations

from kait_os_main.utils.text_coercion import coerce_optional_text


def extract_execution_turn_id(input_data: object) -> str | None:
    if not isinstance(input_data, dict):
        return None
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return None
    return coerce_optional_text(metadata.get("turn_id"))
