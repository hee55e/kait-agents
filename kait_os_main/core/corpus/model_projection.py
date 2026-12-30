"""Model-only projection for corpus mutation results.

The corpus ``mutation_diff`` is Studio Diff Review evidence (rendered by
``CorpusStyle`` from the tool result) and its full form is also persisted to the
corpus revision ledger. The provider-facing tool message, however, does not need
the full unified patch: on a create the patch is the entire body the model just
authored, so echoing it back floods the perception window. This projection bounds
the patch for the MODEL only; the live/persisted tool result (and therefore Studio
and the ledger) keep the lossless diff, exactly like
``project_filesystem_mutation_result_for_model``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kait_os_main.core.corpus.revision_events import MUTATION_DIFF_SCHEMA

# Keep a bounded head of the patch for verification while dropping the tail. The
# model already sent the authored content in its tool call, so a short receipt is
# enough to confirm what changed.
_MODEL_CORPUS_PATCH_MAX_CHARS = 1200


def _looks_like_corpus_mutation_diff(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    if value.get("schema") == MUTATION_DIFF_SCHEMA:
        return True
    content = value.get("content")
    return isinstance(content, Mapping) and isinstance(content.get("patch"), str)


def result_has_corpus_mutation_diff(result: Any) -> bool:
    if not isinstance(result, Mapping):
        return False
    if _looks_like_corpus_mutation_diff(result.get("mutation_diff")):
        return True
    receipt = result.get("receipt")
    if isinstance(receipt, Mapping) and _looks_like_corpus_mutation_diff(receipt.get("mutation_diff")):
        return True
    return False


def _project_one_mutation_diff(mutation_diff: Mapping[str, Any]) -> dict[str, Any]:
    content = mutation_diff.get("content")
    if not isinstance(content, Mapping):
        return dict(mutation_diff)
    patch = content.get("patch")
    if not isinstance(patch, str) or len(patch) <= _MODEL_CORPUS_PATCH_MAX_CHARS:
        return dict(mutation_diff)

    projected = dict(mutation_diff)
    projected_content = dict(content)
    head = patch[:_MODEL_CORPUS_PATCH_MAX_CHARS]
    omitted = len(patch) - len(head)
    projected_content["patch"] = (
        f"{head}\n[... {omitted} chars of diff omitted from model context; "
        "full diff is in Studio Diff Review and the corpus revision ledger ...]"
    )
    projected_content["model_truncated"] = True
    projected_content["full_patch_chars"] = len(patch)
    projected["content"] = projected_content
    return projected


def project_corpus_mutation_result_for_model(result: Any) -> Any:
    """Bound the corpus mutation patch in the model-facing tool result.

    Returns ``result`` unchanged when it carries no corpus mutation diff (self-gating
    so the recursion projection can call it without a tool-name allowlist).
    """
    if not result_has_corpus_mutation_diff(result):
        return result

    projected = dict(result)
    top_level = projected.get("mutation_diff")
    if _looks_like_corpus_mutation_diff(top_level):
        projected["mutation_diff"] = _project_one_mutation_diff(top_level)

    receipt = projected.get("receipt")
    if isinstance(receipt, Mapping) and _looks_like_corpus_mutation_diff(receipt.get("mutation_diff")):
        new_receipt = dict(receipt)
        new_receipt["mutation_diff"] = _project_one_mutation_diff(receipt["mutation_diff"])
        projected["receipt"] = new_receipt

    return projected


__all__ = [
    "project_corpus_mutation_result_for_model",
    "result_has_corpus_mutation_diff",
]
