"""Shared utilities for tool handlers."""

from .coercion import coerce_bool, coerce_int, normalize_uuid_str
from .hitl_preapproval import is_hitl_preapproved
from .template_rendering import render_payload_template, render_text_template

__all__ = [
    "coerce_bool",
    "coerce_int",
    "normalize_uuid_str",
    "is_hitl_preapproved",
    "render_payload_template",
    "render_text_template",
]
