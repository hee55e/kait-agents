from __future__ import annotations

from typing import Any

from .constants import PUBLIC_ACTION_BY_CANONICAL


class CorpusManagerOptionsMixin:
    """Canonical `options` handling for the unified corpus action surface."""

    @staticmethod
    def _to_public_action(action: str) -> str:
        return PUBLIC_ACTION_BY_CANONICAL.get(action, action)

    @staticmethod
    def _get_options_mapping(args: dict[str, Any]) -> dict[str, Any]:
        options = args.get("options")
        return options if isinstance(options, dict) else {}

    @staticmethod
    def _get_nested_mapping(mapping: dict[str, Any], key: str) -> dict[str, Any]:
        value = mapping.get(key)
        return value if isinstance(value, dict) else {}

    def _promote_flat_option_alias(
        self,
        options: dict[str, Any],
        *,
        nested_key: str,
        target_key: str,
        aliases: tuple[str, ...],
    ) -> dict[str, Any]:
        """Move natural flat option aliases into their canonical nested owner."""
        normalized_options = dict(options or {})
        nested = dict(self._get_nested_mapping(normalized_options, nested_key))
        if self._is_blank_placeholder(nested.get(target_key)):
            for alias in aliases:
                if alias in normalized_options and not self._is_blank_placeholder(normalized_options.get(alias)):
                    nested[target_key] = normalized_options.get(alias)
                    break
        for alias in aliases:
            normalized_options.pop(alias, None)
        if nested:
            normalized_options[nested_key] = nested
        return normalized_options

    def _normalize_search_scope_aliases(self, options: dict[str, Any]) -> dict[str, Any]:
        """Normalize optional list/search scope anchors into options.search.

        Search anchors are deliberately optional: omitting them keeps the broad
        active-corpus search.  When callers do provide a natural anchor, keep a
        single canonical owner under options.search.kind/path_prefix.
        """
        normalized_options = dict(options or {})
        search = dict(self._get_nested_mapping(normalized_options, "search"))

        kind_aliases = ("kind", "namespace")
        path_aliases = (
            "path_prefix",
            "anchor_path",
            "base_path",
            "within_path",
            "folder",
            "folder_path",
            "directory",
            "file_path",
            "path",
        )
        root_aliases = ("root", "scope_root")

        def _promote_kind(value: Any) -> bool:
            token = str(value or "").strip().lower().strip("/")
            if token in {"all", "knowledge", "memory", "other"}:
                if self._is_blank_placeholder(search.get("kind")):
                    search["kind"] = token
                return True
            return False

        def _promote_path(value: Any) -> None:
            if self._is_blank_placeholder(search.get("path_prefix")):
                search["path_prefix"] = value

        # Normalize aliases already nested in options.search first.
        for alias in kind_aliases:
            if alias in search and not self._is_blank_placeholder(search.get(alias)):
                _promote_kind(search.get(alias))
        for alias in path_aliases:
            if alias in search and not self._is_blank_placeholder(search.get(alias)):
                _promote_path(search.get(alias))
        for alias in root_aliases:
            if alias not in search or self._is_blank_placeholder(search.get(alias)):
                continue
            root_value = search.get(alias)
            if not _promote_kind(root_value):
                _promote_path(root_value)

        # Normalize natural aliases placed directly under options.
        for alias in kind_aliases:
            if alias in normalized_options and not self._is_blank_placeholder(normalized_options.get(alias)):
                _promote_kind(normalized_options.get(alias))
        for alias in path_aliases:
            if alias in normalized_options and not self._is_blank_placeholder(normalized_options.get(alias)):
                _promote_path(normalized_options.get(alias))
        for alias in root_aliases:
            if alias not in normalized_options or self._is_blank_placeholder(normalized_options.get(alias)):
                continue
            root_value = normalized_options.get(alias)
            if not _promote_kind(root_value):
                _promote_path(root_value)

        canonical_search_keys = {"kind", "path_prefix"}
        for alias in (*kind_aliases, *path_aliases, *root_aliases):
            normalized_options.pop(alias, None)
            if alias not in canonical_search_keys:
                search.pop(alias, None)

        if search:
            normalized_options["search"] = search
        elif "search" in normalized_options and self._is_blank_placeholder(normalized_options.get("search")):
            normalized_options.pop("search", None)
        return normalized_options

    def _normalize_options_aliases(self, args: dict[str, Any], action: str) -> dict[str, Any]:
        """
        Collapse the canonical corpus `options` object into the legacy flat
        fields consumed by existing action implementations. `options` is the
        canonical caller surface; flat fields remain compatibility aliases.
        When both are supplied, `options` wins so there is a single owner after
        normalization.
        """
        normalized = dict(args or {})
        if action == "corpus_read":
            # Read always returns the addressed content; context_projection is a
            # flat-schema cross-action field here, not a read selector or
            # mutation request.  Accept and drop it before strict validation so
            # natural calls such as read(..., context_projection='content') do
            # not fail.
            normalized.pop("context_projection", None)
        elif action in {"corpus_list", "corpus_search"}:
            # Natural read-only calls often use the write/projection field name
            # as a filter (e.g. context_projection='content'). Keep the public
            # owner for list/search as projection_scope, but normalize this
            # flat-schema alias before strict unexpected-arg validation runs.
            if (
                "context_projection" in normalized
                and self._is_blank_placeholder(normalized.get("projection_scope"))
                and not self._is_blank_placeholder(normalized.get("context_projection"))
            ):
                normalized["projection_scope"] = normalized.get("context_projection")
            normalized.pop("context_projection", None)

        # Lenient execution preserves undeclared root fields in an internal bag.
        # Recover this read-only shorthand, never promote arbitrary execution args.
        if action in {"corpus_list", "corpus_search", "corpus_audit", "corpus_read"}:
            extras = normalized.get("_adaptive_kwargs")
            if isinstance(extras, dict) and "guardrails" in extras:
                normalized.setdefault("guardrails", extras["guardrails"])
                remaining = {k: v for k, v in extras.items() if k != "guardrails"}
                if remaining:
                    normalized["_adaptive_kwargs"] = remaining
                else:
                    normalized.pop("_adaptive_kwargs")
            if "guardrails" in normalized:
                group = normalized.pop("guardrails")
                options = normalized.get("options", {})
                if isinstance(options, dict):
                    # The canonical group wins. Keep sibling option groups intact.
                    normalized["options"] = {"guardrails": group, **options}
        options = self._get_options_mapping(normalized)
        if not options:
            if "options" in normalized and self._is_blank_placeholder(normalized.get("options")):
                normalized.pop("options", None)
            return normalized

        canonical_options = dict(options)
        output = self._get_nested_mapping(canonical_options, "output")
        output = dict(output) if output else {}

        if action == "corpus_read":
            # `options.guardrails.max_results` is a shared callable-schema control,
            # but a direct read has no result-set cardinality to bound. Treat a
            # schema-valid value as an inert no-op, while leaving malformed values
            # in place for structured validation below.
            read_guardrails = canonical_options.get("guardrails")
            if isinstance(read_guardrails, dict) and set(read_guardrails) <= {"max_results"}:
                raw_max_results = read_guardrails.get("max_results")
                if self._is_blank_placeholder(raw_max_results) or (
                    isinstance(raw_max_results, int)
                    and not isinstance(raw_max_results, bool)
                    and 1 <= raw_max_results <= 1000
                ):
                    canonical_options.pop("guardrails", None)

        # The public owner is options.output, but unified flat object schemas make
        # natural calls such as options={"view": "full", "max_chars": 30000}
        # predictable. Normalize those compatibility aliases before strict
        # validation; an explicit non-blank nested value remains authoritative.
        for option_key in (
            "view",
            "format",
            "fields",
            "include_dirs",
            "include_open",
            "include_imprint",
            "max_chars",
            "cursor",
        ):
            if option_key not in canonical_options:
                continue
            alias_value = canonical_options.pop(option_key)
            if self._is_blank_placeholder(output.get(option_key)) and not self._is_blank_placeholder(alias_value):
                output[option_key] = alias_value

        if "max_length" in canonical_options and "max_chars" not in output:
            output["max_chars"] = canonical_options.pop("max_length")
        if "max_length" in output and "max_chars" not in output:
            output["max_chars"] = output.pop("max_length")
        elif "max_length" in output:
            output.pop("max_length", None)
        if action in {"corpus_list", "corpus_search", "corpus_audit"}:
            if action in {"corpus_list", "corpus_search"}:
                canonical_options = self._promote_flat_option_alias(
                    canonical_options,
                    nested_key="search",
                    target_key="projection_scope",
                    aliases=("projection_scope",),
                )
            canonical_options = self._promote_flat_option_alias(
                canonical_options,
                nested_key="guardrails",
                target_key="max_results",
                aliases=("max_results", "limit"),
            )
            if action in {"corpus_list", "corpus_search"}:
                canonical_options = self._normalize_search_scope_aliases(canonical_options)

        if output:
            canonical_options["output"] = output
        normalized["options"] = canonical_options

        if output:
            output_aliases = {
                "format": "format",
                "fields": "fields",
                "include_dirs": "include_dirs",
                "include_open": "include_open",
                "include_imprint": "include_imprint",
            }
            output_aliases["view"] = "response_mode"
            if action == "corpus_read":
                output_aliases.update({"max_chars": "max_chars", "cursor": "cursor"})

            elif action == "corpus_audit":
                output_aliases["max_chars"] = "max_chars"
            for option_key, flat_key in output_aliases.items():
                if option_key in output and not self._is_blank_placeholder(output.get(option_key)):
                    normalized[flat_key] = output.get(option_key)

        if action in {"corpus_list", "corpus_search", "corpus_audit"}:
            guardrails = self._get_nested_mapping(canonical_options, "guardrails")
            if "max_results" in guardrails and not self._is_blank_placeholder(guardrails.get("max_results")):
                if action == "corpus_search":
                    target_key = "max_results"
                elif action == "corpus_audit":
                    target_key = "max_findings"
                else:
                    target_key = "page_size"
                normalized[target_key] = guardrails.get("max_results")

            page = self._get_nested_mapping(canonical_options, "page")
            if "token" in page and not self._is_blank_placeholder(page.get("token")):
                normalized["page_token"] = page.get("token")

        if action == "corpus_list":
            search = self._get_nested_mapping(canonical_options, "search")
            for key in ("kind", "path_prefix", "projection_scope"):
                if key in search and not self._is_blank_placeholder(search.get(key)):
                    normalized[key] = search.get(key)

        if action == "corpus_search":
            search = self._get_nested_mapping(canonical_options, "search")
            if search:
                existing_search = normalized.get("search") if isinstance(normalized.get("search"), dict) else {}
                merged_search = dict(existing_search)
                for key, value in search.items():
                    if not self._is_blank_placeholder(value):
                        merged_search[key] = value
                if merged_search:
                    normalized["search"] = merged_search

        return normalized

    def _validate_unified_options_args(self, *, action: str, args: dict[str, Any]) -> dict[str, Any] | None:
        if "options" not in args or self._is_blank_placeholder(args.get("options")):
            return None

        options = args.get("options")
        public_action = self._to_public_action(action)
        if not isinstance(options, dict):
            return {
                "message": f"action={public_action}의 options는 object여야 합니다.",
                "code": "invalid_options",
                "hint": '예: options={"output": {"view": "compact"}}',
                "details": {"action": public_action, "field": "options", "expected": "object"},
            }

        allowed_option_keys = {"output"}
        if action == "corpus_read":
            allowed_option_keys.add("guardrails")
        if action == "corpus_list":
            allowed_option_keys.update({"search", "guardrails", "page"})
        if action == "corpus_search":
            allowed_option_keys.update({"guardrails", "page", "search"})
        if action == "corpus_audit":
            allowed_option_keys.add("guardrails")

        unexpected_option_keys = sorted(key for key in options if key not in allowed_option_keys)
        if unexpected_option_keys:
            return {
                "message": f"action={public_action}의 options에 허용되지 않은 키가 있습니다: {', '.join(unexpected_option_keys)}",
                "code": "invalid_options",
                "hint": "corpus options는 search/filter, guardrails/page, output으로 나뉩니다. 예: options={\"search\": {\"projection_scope\": \"all\"}, \"guardrails\": {\"max_results\": 20}}",
                "details": {
                    "action": public_action,
                    "field": "options",
                    "unexpected_fields": unexpected_option_keys,
                    "allowed_fields": sorted(allowed_option_keys),
                },
            }

        output = options.get("output")
        if output is not None:
            if not isinstance(output, dict):
                return {
                    "message": f"action={public_action}의 options.output은 object여야 합니다.",
                    "code": "invalid_options",
                    "details": {"action": public_action, "field": "options.output", "expected": "object"},
                }
            allowed_output_keys = {"view", "include_open", "include_imprint", "max_chars", "cursor"}
            if action == "corpus_read":
                allowed_output_keys.update({"fields", "max_chars", "cursor"})
            if action in {"corpus_list", "corpus_search"}:
                allowed_output_keys.update({"format", "fields", "include_dirs"})

            if action == "corpus_audit":
                allowed_output_keys.add("fields")
            unexpected_output_keys = sorted(key for key in output if key not in allowed_output_keys)
            if unexpected_output_keys:
                projection_hint = (
                    'Omit fields; use options.output.view="compact" (default) or "full". '
                    "max_chars and cursor do not limit projection receipts."
                    if action == "corpus_context_projection"
                    else None
                )
                return {
                    "message": f"action={public_action}의 options.output에 허용되지 않은 키가 있습니다: {', '.join(unexpected_output_keys)}",
                    "code": "invalid_options",
                    "hint": projection_hint or (
                        "format/include_dirs는 list/search 전용이며, "
                        "fields는 list/search/read 또는 audit finding 출력 projection에서 사용할 수 있습니다."
                    ),
                    "details": {
                        "action": public_action,
                        "field": "options.output",
                        "unexpected_fields": unexpected_output_keys,
                        "allowed_fields": sorted(allowed_output_keys),
                    },
                }

        if action in {"corpus_read", "corpus_list", "corpus_search", "corpus_audit"}:
            guardrails = options.get("guardrails")
            if guardrails is not None:
                if not isinstance(guardrails, dict):
                    return {
                        "message": f"action={public_action}의 options.guardrails는 object여야 합니다.",
                        "code": "invalid_options",
                        "details": {"action": public_action, "field": "options.guardrails", "expected": "object"},
                    }
                unexpected_guardrails = sorted(key for key in guardrails if key not in {"max_results"})
                if unexpected_guardrails:
                    return {
                        "message": f"action={public_action}의 options.guardrails에 허용되지 않은 키가 있습니다: {', '.join(unexpected_guardrails)}",
                        "code": "invalid_options",
                        "details": {
                            "action": public_action,
                            "field": "options.guardrails",
                            "unexpected_fields": unexpected_guardrails,
                            "allowed_fields": ["max_results"],
                        },
                    }

                if "max_results" in guardrails and not self._is_blank_placeholder(guardrails.get("max_results")):
                    raw_max_results = guardrails.get("max_results")
                    if action == "corpus_read":
                        if (
                            isinstance(raw_max_results, bool)
                            or not isinstance(raw_max_results, int)
                            or not (1 <= raw_max_results <= 1000)
                        ):
                            return {
                                "message": (
                                    f"action={public_action}의 options.guardrails.max_results는 "
                                    "1~1000 범위의 정수여야 합니다."
                                ),
                                "code": "invalid_options",
                                "details": {
                                    "action": public_action,
                                    "field": "options.guardrails.max_results",
                                    "expected": "integer in [1, 1000]",
                                    "received": raw_max_results,
                                },
                            }
                    else:
                        action_maximum = {
                            "corpus_list": 1000,
                            "corpus_search": 100,
                            "corpus_audit": 500,
                        }[action]
                        try:
                            parsed_max_results = int(raw_max_results)
                        except (TypeError, ValueError):
                            parsed_max_results = None
                        if (
                            isinstance(raw_max_results, bool)
                            or parsed_max_results is None
                            or not (1 <= parsed_max_results <= action_maximum)
                        ):
                            return {
                                "message": (
                                    f"action={public_action}의 options.guardrails.max_results는 "
                                    f"1~{action_maximum} 범위의 정수여야 합니다."
                                ),
                                "code": "invalid_options",
                                "details": {
                                    "action": public_action,
                                    "field": "options.guardrails.max_results",
                                    "expected": f"integer in [1, {action_maximum}]",
                                    "received": raw_max_results,
                                },
                            }

            page = options.get("page")
            if page is not None:
                if not isinstance(page, dict):
                    return {
                        "message": f"action={public_action}의 options.page는 object여야 합니다.",
                        "code": "invalid_options",
                        "details": {"action": public_action, "field": "options.page", "expected": "object"},
                    }
                unexpected_page = sorted(key for key in page if key not in {"token"})
                if unexpected_page:
                    return {
                        "message": f"action={public_action}의 options.page에 허용되지 않은 키가 있습니다: {', '.join(unexpected_page)}",
                        "code": "invalid_options",
                        "details": {
                            "action": public_action,
                            "field": "options.page",
                            "unexpected_fields": unexpected_page,
                            "allowed_fields": ["token"],
                        },
                    }

        if action == "corpus_list":
            search = options.get("search")
            if search is not None:
                if not isinstance(search, dict):
                    return {
                        "message": "action=list의 options.search는 object여야 합니다.",
                        "code": "invalid_options",
                        "details": {"action": public_action, "field": "options.search", "expected": "object"},
                    }
                allowed_search_keys = {
                    "kind",
                    "namespace",
                    "root",
                    "scope_root",
                    "path_prefix",
                    "anchor_path",
                    "base_path",
                    "within_path",
                    "folder",
                    "folder_path",
                    "directory",
                    "file_path",
                    "path",
                    "projection_scope",
                }
                unexpected_search = sorted(key for key in search if key not in allowed_search_keys)
                if unexpected_search:
                    return {
                        "message": f"action=list의 options.search에 허용되지 않은 키가 있습니다: {', '.join(unexpected_search)}",
                        "code": "invalid_options",
                        "details": {
                            "action": public_action,
                            "field": "options.search",
                            "unexpected_fields": unexpected_search,
                            "allowed_fields": sorted(allowed_search_keys),
                        },
                    }

        if action == "corpus_search":
            search = options.get("search")
            if search is not None:
                if not isinstance(search, dict):
                    return {
                        "message": "action=search의 options.search는 object여야 합니다.",
                        "code": "invalid_options",
                        "details": {"action": public_action, "field": "options.search", "expected": "object"},
                    }
                allowed_search_keys = {
                    "query",
                    "mode",
                    "kind",
                    "namespace",
                    "root",
                    "scope_root",
                    "path_prefix",
                    "anchor_path",
                    "base_path",
                    "within_path",
                    "folder",
                    "folder_path",
                    "directory",
                    "file_path",
                    "path",
                    "projection_scope",
                    "include_dirs",
                    "include_tags",
                    "snippet_chars",
                    "fields",
                }
                unexpected_search = sorted(key for key in search if key not in allowed_search_keys)
                if unexpected_search:
                    return {
                        "message": f"action=search의 options.search에 허용되지 않은 키가 있습니다: {', '.join(unexpected_search)}",
                        "code": "invalid_options",
                        "details": {
                            "action": public_action,
                            "field": "options.search",
                            "unexpected_fields": unexpected_search,
                            "allowed_fields": sorted(allowed_search_keys),
                        },
                    }

        return None
