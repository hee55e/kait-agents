"""ASK-owned model-facing result projection.

The handler result remains the compatibility/storage contract. Model history uses
``answers`` as the canonical owner-response body and omits the derived
``by_header`` convenience map so the same owner words are not delivered twice.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .contracts import TOOL_NAME


def project_ask_result_for_model(result: Any, *, tool_name: Any = None) -> Any:
    """Remove only ASK's duplicate model-facing convenience projection.

    Fail open for unrelated or non-mapping results. ``by_header`` remains present
    in the raw handler result, live/public event, journal, and stored tool result
    for compatibility consumers; only the provider-history/model copy is reduced.
    """

    if str(tool_name or "").strip().lower() != TOOL_NAME or not isinstance(result, Mapping):
        return result
    if "answers" not in result or "by_header" not in result:
        return result

    projected = dict(result)
    projected.pop("by_header", None)
    return projected


__all__ = ["project_ask_result_for_model"]
