"""Single owner of strict YAML loading for untrusted documents (SKILL.md frontmatter).

``safe_load_strict`` is ``yaml.safe_load`` with the constructs that make small
documents expand or read ambiguously removed:

* anchors and aliases (``&a`` / ``*a``) are rejected, so alias bombs cannot
  expand when the result is serialized;
* merge keys (``<<``) are rejected;
* a mapping that repeats a key is rejected instead of keeping the last value;
* nesting deeper than ``max_depth`` and documents larger than ``max_bytes``
  (UTF-8) are rejected.

Scalar typing is unchanged from ``yaml.SafeLoader``; a scalar that the loader
cannot construct (an impossible timestamp, an integer over Python's digit limit)
is ``yaml_invalid`` like any other malformed document, so every rejection is a
``SafeYamlError``. The shape of the top-level value (mapping, list, scalar) is
the caller's decision.
"""

from __future__ import annotations

from collections.abc import Hashable

import yaml

SAFE_YAML_ERROR_CODES: frozenset[str] = frozenset(
    {
        "yaml_alias_forbidden",
        "yaml_duplicate_key",
        "yaml_invalid",
        "yaml_merge_key_forbidden",
        "yaml_too_deep",
        "yaml_too_large",
    }
)
DEFAULT_MAX_YAML_BYTES = 64 * 1024
DEFAULT_MAX_YAML_DEPTH = 64
_MERGE_TAG = "tag:yaml.org,2002:merge"


class SafeYamlError(yaml.YAMLError, ValueError):
    """A YAML document was rejected; ``code`` is a registered machine code."""

    def __init__(self, code: str, message: str, *, line: int | None = None) -> None:
        if code not in SAFE_YAML_ERROR_CODES:
            raise ValueError(f"unregistered safe YAML error code: {code}")
        self.code = code
        self.message = message
        self.line = line
        location = f" (line {line})" if line is not None else ""
        super().__init__(f"{code}: {message}{location}")

    @property
    def details(self) -> dict[str, int]:
        return {"line": self.line} if self.line is not None else {}


def _line_of(node_or_event: object) -> int | None:
    mark = getattr(node_or_event, "start_mark", None)
    return mark.line + 1 if mark is not None else None


class _StrictSafeLoader(yaml.SafeLoader):
    """SafeLoader without anchors, aliases, merge keys or duplicate keys."""

    def __init__(self, stream: str, *, max_depth: int) -> None:
        super().__init__(stream)
        self._max_depth = max_depth
        self._depth = 0
        # Line of the node being constructed, for construction errors that carry no mark.
        self.construct_line: int | None = None

    def compose_node(self, parent: yaml.Node | None, index: object) -> yaml.Node | None:
        if self.check_event(yaml.AliasEvent):
            event = self.peek_event()
            raise SafeYamlError("yaml_alias_forbidden", "aliases are not allowed", line=_line_of(event))
        event = self.peek_event()
        if getattr(event, "anchor", None) is not None:
            raise SafeYamlError("yaml_alias_forbidden", "anchors are not allowed", line=_line_of(event))
        self._depth += 1
        try:
            if self._depth > self._max_depth:
                raise SafeYamlError(
                    "yaml_too_deep",
                    f"nesting exceeds {self._max_depth} levels",
                    line=_line_of(event),
                )
            return super().compose_node(parent, index)
        finally:
            self._depth -= 1

    def construct_object(self, node: yaml.Node, deep: bool = False) -> object:
        self.construct_line = _line_of(node)
        return super().construct_object(node, deep=deep)

    def construct_mapping(self, node: yaml.Node, deep: bool = False) -> dict[Hashable, object]:
        if not isinstance(node, yaml.MappingNode):
            # The base constructor reports the node-type error.
            return super().construct_mapping(node, deep=deep)
        seen: set[Hashable] = set()
        for key_node, _value_node in node.value:
            if key_node.tag == _MERGE_TAG:
                raise SafeYamlError("yaml_merge_key_forbidden", "merge keys are not allowed", line=_line_of(key_node))
            key = self.construct_object(key_node, deep=True)
            try:
                duplicate = key in seen
            except TypeError as exc:
                raise SafeYamlError("yaml_invalid", "mapping key is not hashable", line=_line_of(key_node)) from exc
            if duplicate:
                raise SafeYamlError("yaml_duplicate_key", f"duplicate mapping key {key!r}", line=_line_of(key_node))
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def safe_load_strict(
    text: str,
    *,
    max_bytes: int = DEFAULT_MAX_YAML_BYTES,
    max_depth: int = DEFAULT_MAX_YAML_DEPTH,
) -> object:
    """Parse one YAML document under the strict rules above; every rejection is a ``SafeYamlError``."""

    if not isinstance(text, str):
        raise TypeError(f"safe_load_strict expects str, not {type(text).__name__}")
    if max_bytes <= 0 or max_depth <= 0:
        raise ValueError("max_bytes and max_depth must be positive")
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise SafeYamlError("yaml_invalid", "document is not encodable as UTF-8") from exc
    if size > max_bytes:
        raise SafeYamlError("yaml_too_large", f"document is {size} bytes; limit is {max_bytes}")
    loader = _StrictSafeLoader(text, max_depth=max_depth)
    try:
        return loader.get_single_data()
    except SafeYamlError:
        raise
    except RecursionError as exc:
        raise SafeYamlError("yaml_too_deep", f"nesting exceeds {max_depth} levels") from exc
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark is not None else None
        raise SafeYamlError("yaml_invalid", str(exc), line=line) from exc
    except (ValueError, OverflowError, TypeError) as exc:
        # SafeLoader scalar constructors call datetime/int/base64 directly; their
        # errors are not YAMLError (for example month 13, or an int over 4300 digits).
        raise SafeYamlError(
            "yaml_invalid",
            f"a value could not be constructed: {exc}",
            line=loader.construct_line,
        ) from exc
    finally:
        loader.dispose()


__all__ = [
    "DEFAULT_MAX_YAML_BYTES",
    "DEFAULT_MAX_YAML_DEPTH",
    "SAFE_YAML_ERROR_CODES",
    "SafeYamlError",
    "safe_load_strict",
]
