from __future__ import annotations

import re

KIND_TO_IMPRINT_TYPE = {"knowledge": "module", "memory": "memory"}
IMPRINT_TYPE_TO_KIND = {"module": "knowledge", "knowledge": "knowledge", "memory": "memory"}
VALID_KINDS = {"knowledge", "memory", "all", "other"}
VFS_ROOT_KINDS = {"knowledge", "memory", "other"}
PUBLIC_LIST_FIELD_PROJECTION_FIELDS = {
    "path",
    "kind",
    "context_projection",
    "is_dir",
    "name",
    "version",
    "folder",
    "tags",
    "asset_contract",
}
PUBLIC_SEARCH_FIELD_PROJECTION_FIELDS = {
    "path",
    "kind",
    "context_projection",
    "name",
    "version",
    "score",
    "reasons",
    "snippet",
    "read",
    "tags",
    "asset_contract",
    # Why the returned order can be non-monotonic in `score`: a reranker judged
    # these records and its rank outranks the fused score. Absent when no rerank
    # judged the record. Exposed so the order is auditable rather than opaque.
    "rerank_rank",
}
PUBLIC_READ_FIELD_PROJECTION_FIELDS = {
    "path",
    "kind",
    "context_projection",
    "version",
    "content",
    "asset_contract",
}
PUBLIC_FIELD_PROJECTION_FIELDS = (
    PUBLIC_LIST_FIELD_PROJECTION_FIELDS
    | PUBLIC_SEARCH_FIELD_PROJECTION_FIELDS
    | PUBLIC_READ_FIELD_PROJECTION_FIELDS
)

PUBLIC_AUDIT_FINDING_FIELD_PROJECTION_FIELDS = PUBLIC_FIELD_PROJECTION_FIELDS | {
    "type",
    "severity",
}
PATH_ARG_CANDIDATES = ("path", "source_path", "current_path", "vfs_path", "file_path")
NEW_PATH_ARG_CANDIDATES = ("new_path", "target_path", "destination_path")
CANONICAL_ACTIONS = {
    "corpus_write",
    "corpus_list",
    "corpus_read",
    "corpus_search",
    "corpus_edit",
    "corpus_move",
    "corpus_delete",
    "corpus_context_projection",
    "corpus_audit",
    "corpus_bulk",
}
# Unified `corpus` tool action vocabulary; both handler error paths that quote it
# are reachable only from the unified tool. `bulk` is deliberately absent: it has
# no UNIFIED_ALLOWED_KEYS_BY_ACTION entry and its op/items contract is not part of
# the unified inputs, so advertising it made the tool promise a verb that every
# call path then rejected. Bulk remains reachable through the corpus_bulk manual.
ACTION_VERB_HINTS = ("list", "search", "read", "write", "patch", "move", "delete", "context_projection", "audit")
PUBLIC_ACTION_BY_CANONICAL = {
    "corpus_list": "list",
    "corpus_read": "read",
    "corpus_search": "search",
    "corpus_write": "write",
    "corpus_edit": "patch",
    "corpus_move": "move",
    "corpus_delete": "delete",
    "corpus_context_projection": "context_projection",
    "corpus_audit": "audit",
    "corpus_bulk": "bulk",
}
ACTION_ALIASES = {
    "create": "corpus_write",
    "new": "corpus_write",
    "add": "corpus_write",
    "insert": "corpus_write",
    "write": "corpus_write",
    "save": "corpus_write",
    "corpus_create": "corpus_write",
    "list": "corpus_list",
    "ls": "corpus_list",
    "tree": "corpus_list",
    "show_all": "corpus_list",
    "read": "corpus_read",
    "get": "corpus_read",
    "search": "corpus_search",
    "find": "corpus_search",
    "lookup": "corpus_search",
    "grep": "corpus_search",
    "query": "corpus_search",
    "view": "corpus_read",
    "show": "corpus_read",
    "cat": "corpus_read",
    "open": "corpus_read",
    "edit": "corpus_edit",
    "update": "corpus_edit",
    "modify": "corpus_edit",
    "patch": "corpus_edit",
    "move": "corpus_move",
    "mv": "corpus_move",
    "rename": "corpus_move",
    "delete": "corpus_delete",
    "remove": "corpus_delete",
    "del": "corpus_delete",
    "rm": "corpus_delete",
    "unlink": "corpus_delete",
    "context_projection": "corpus_context_projection",
    "set_active": "corpus_context_projection",
    "corpus_set_active": "corpus_context_projection",
    "audit": "corpus_audit",
    "hygiene": "corpus_audit",
    "corpus_hygiene": "corpus_audit",
    "corpus_audit": "corpus_audit",
    "bulk": "corpus_bulk",
    "batch": "corpus_bulk",
    "corpus_batch": "corpus_bulk",
}
UNIFIED_ALLOWED_KEYS_BY_ACTION = {
    "corpus_list": {
        "action",
        "options",
        "kind",
        "path_prefix",
        "format",
        "page_size",
        # `limit` is advertised by the per-action list schema and consumed by
        # _list as the page_size fallback; `fuzzy` is advertised in the unified
        # schema and consumed by _list for did_you_mean suggestions. Both were
        # missing here, so a caller using either was rejected as an unexpected
        # parameter even though the tool itself offered it.
        "limit",
        "fuzzy",
        "page_token",
        "include_dirs",
        "recursive",
        "projection_scope",
        "fields",
        "response_mode",
        "include_open",
        "include_imprint",
    },
    "corpus_read": {
        "action",
        "options",
        "path",
        "paths",
        "kind",
        "fields",
        "max_chars",
        "cursor",
        "response_mode",
        "include_open",
        "include_imprint",
    },
    "corpus_search": {
        "action",
        "options",
        "search",
        "query",
        "mode",
        "kind",
        "path_prefix",
        "page_size",
        "page_token",
        "max_results",
        "snippet_chars",
        "projection_scope",
        "include_dirs",
        "include_tags",
        "fields",
        "format",
        "response_mode",
        "include_open",
        "include_imprint",
    },
    "corpus_audit": {
        "action",
        "options",
        "path_prefix",
        "max_findings",

        # The unified flat schema exposes recursive for list/delete/projection. Audit
        # path_prefix is already subtree-scoped, so tolerate this inert cross-action
        # boolean instead of failing a natural read-only inspection call.
        "recursive",
        # Tolerated inert compat key, no longer advertised in the manifest. Audit
        # is a read-only report: it never receives dry_run and always reports
        # read_only/dry_run true. Keep accepting it so habitual callers do not
        # fail on an inspection call, but do not offer it as a control.
        "dry_run",
        "fields",
        "max_chars",
        "response_mode",
    },
    "corpus_write": {
        "action",
        "options",
        "path",
        "content",
        "kind",
        "context_projection",
        "asset_contract",
        "overwrite",
        "expected_version",
        "reason",
        "dry_run",
        "response_mode",
        "include_open",
        "include_imprint",
    },
    "corpus_edit": {
        "action",
        "options",
        "path",
        "paths",
        "path_prefix",
        "kind",
        "patches",
        "content",
        "context_projection",
        "asset_contract",
        "expected_version",
        "reason",
        "dry_run",
        "response_mode",
        "include_open",
        "include_imprint",
    },
    "corpus_move": {
        "action",
        "options",
        "path",
        "new_path",
        "kind",
        "expected_version",
        "reason",
        "dry_run",
        "response_mode",
        "include_open",
        "include_imprint",
    },
    "corpus_delete": {
        "action",
        "options",
        "path",
        "paths",
        "kind",
        "recursive",
        "expected_version",
        "reason",
        "dry_run",
        "response_mode",
        "include_open",
        "include_imprint",
    },
    "corpus_context_projection": {
        "action",
        "options",
        "path",
        "paths",
        "path_prefix",
        "fuzzy",
        "context_projection",
        "expected_version",
        "reason",
        "recursive",
        "atomic",
        "dry_run",
        "response_mode",
        "include_open",
        "include_imprint",
    },
}
UNIFIED_REQUIRED_KEYS_BY_ACTION = {
    "corpus_list": {"action"},
    "corpus_read": {"action"},
    "corpus_search": {"action"},
    "corpus_audit": {"action"},
    "corpus_write": {"action", "path"},
    "corpus_edit": {"action"},
    "corpus_move": {"action", "path", "new_path"},
    "corpus_delete": {"action"},
    "corpus_context_projection": {"action"},
}
PATCH_MATCH_MODES = {"auto", "section", "text", "flexible"}
WHOLE_CONTENT_TARGET_TOKENS = {
    "content",
    "body",
    "document",
    "body/document",
    "full_content",
    "__content__",
    "/",
}
PATCH_OPERATION_ALIASES = {
    "replace": "replace",
    "set": "replace",
    "update": "replace",
    "append": "append",
    "add": "append",
    "insert": "append",
    "insert_before": "insert_before",
    "before": "insert_before",
    "insert_after": "insert_after",
    "after": "insert_after",
    "remove": "remove",
    "delete": "remove",
    "rm": "remove",
}
RESPONSE_MODE_VALUES = {"compact", "full"}
INCLUDE_IMPRINT_VALUES = {"none", "minimal", "full"}
MARKDOWN_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*$")
