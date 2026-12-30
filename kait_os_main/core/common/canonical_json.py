"""Single owner of KAIT canonical JSON bytes and strict JSON reading.

Writing (``canonical_json_bytes``/``canonical_digest``)
    Accepts JSON primitives only: ``dict`` with ``str`` keys, ``list``/``tuple``,
    ``str``, ``int``, finite ``float``, ``bool`` and ``None``. Anything else is a
    ``CanonicalJsonTypeError`` naming the JSON Pointer of the offending value.
    Non-finite floats and strings that cannot be encoded as strict UTF-8 (lone
    surrogates) are ``CanonicalJsonError``. Nothing is coerced: callers that hold
    UUIDs, datetimes, Decimals, enums or sets convert them explicitly at their
    own call site before hashing.

    The byte form is ``json.dumps(sort_keys=True, separators=(",", ":"),
    ensure_ascii=False, allow_nan=False)`` encoded as strict UTF-8. Keys sort in
    Unicode code point order and floats use Python's shortest round-trip repr;
    this is KAIT canonical JSON, not RFC 8785 (JCS).

Reading (``strict_json_loads``)
    For untrusted bytes. Rejects a UTF-8 BOM, invalid UTF-8, duplicate object
    keys, ``NaN``/``Infinity``/``-Infinity`` and numbers that overflow to an
    infinite float, lone surrogate escapes, documents over ``max_bytes`` and
    nesting over ``max_depth``. Every rejection is one ``StrictJsonError`` with a
    machine ``code`` and, where the location is known, an RFC 6901 ``pointer``.
    Validate the returned tree with ``Model.model_validate`` (never
    ``model_validate_json`` for untrusted input) and hash the original bytes.

Legacy hash inputs with stored values keep their own documented functions
(for example ``core.corpus.revision_events.legacy_corpus_canonical_json_dumps``);
new callers use this module.
"""

from __future__ import annotations

import json
import math

from kait_os_main.core.common.content_digest import sha256_digest_of_bytes

STRICT_JSON_ERROR_CODES: frozenset[str] = frozenset(
    {
        "json_bom_present",
        "json_duplicate_key",
        "json_invalid",
        "json_invalid_utf8",
        "json_non_finite_number",
        "json_too_deep",
        "json_too_large",
    }
)
DEFAULT_MAX_JSON_DEPTH = 64
MAX_SUPPORTED_JSON_DEPTH = 256

_UTF8_BOM = b"\xef\xbb\xbf"


# ---------------------------------------------------------------------------
# JSON Pointer (RFC 6901)
# ---------------------------------------------------------------------------


def escape_json_pointer_token(token: str | int) -> str:
    """Escape one reference token (``~`` -> ``~0``, ``/`` -> ``~1``)."""

    return str(token).replace("~", "~0").replace("/", "~1")


def format_json_pointer(tokens: tuple[str | int, ...] | list[str | int]) -> str:
    """Build an RFC 6901 pointer; the empty token sequence is the root ``""``."""

    return "".join("/" + escape_json_pointer_token(token) for token in tokens)


def is_json_pointer(value: object) -> bool:
    """Return whether ``value`` is a syntactically valid RFC 6901 pointer."""

    if not isinstance(value, str):
        return False
    if value == "":
        return True
    if not value.startswith("/"):
        return False
    index = value.find("~")
    while index != -1:
        if index + 1 >= len(value) or value[index + 1] not in "01":
            return False
        index = value.find("~", index + 2)
    return True


# ---------------------------------------------------------------------------
# Canonical writer
# ---------------------------------------------------------------------------


class CanonicalJsonError(ValueError):
    """A value cannot be represented as KAIT canonical JSON."""

    def __init__(self, message: str, *, pointer: str) -> None:
        self.pointer = pointer
        super().__init__(f"{message} at JSON pointer {pointer!r}")


class CanonicalJsonTypeError(CanonicalJsonError, TypeError):
    """A value (or object key) is not a JSON primitive."""


def _check_strict_utf8(text: str, pointer: str, *, what: str) -> None:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CanonicalJsonError(f"{what} is not encodable as strict UTF-8", pointer=pointer) from exc


def _validate_canonical_tree(value: object) -> None:
    """Walk the tree without recursion, in document order, rejecting non-JSON values.

    Shared (acyclic) references are allowed exactly as ``json.dumps`` allows them;
    a container that contains itself is rejected.
    """

    active: set[int] = set()
    # (value, pointer tokens, container id to release) -- a release entry has value None.
    stack: list[tuple[object, tuple[str | int, ...], int | None]] = [(value, (), None)]
    while stack:
        current, tokens, release_id = stack.pop()
        if release_id is not None:
            active.discard(release_id)
            continue
        if current is None or isinstance(current, bool):
            continue
        if isinstance(current, str):
            _check_strict_utf8(current, format_json_pointer(tokens), what="string")
            continue
        if isinstance(current, int):
            continue
        if isinstance(current, float):
            if not math.isfinite(current):
                raise CanonicalJsonError("non-finite float", pointer=format_json_pointer(tokens))
            continue
        if isinstance(current, (dict, list, tuple)):
            identity = id(current)
            if identity in active:
                raise CanonicalJsonError("circular reference", pointer=format_json_pointer(tokens))
            active.add(identity)
            stack.append((None, tokens, identity))
            children: list[tuple[object, tuple[str | int, ...], int | None]] = []
            if isinstance(current, dict):
                for key, item in current.items():
                    if not isinstance(key, str):
                        raise CanonicalJsonTypeError(
                            f"object key of type {type(key).__name__} is not a string",
                            pointer=format_json_pointer(tokens),
                        )
                    child_tokens = (*tokens, key)
                    _check_strict_utf8(key, format_json_pointer(child_tokens), what="object key")
                    children.append((item, child_tokens, None))
            else:
                children.extend((item, (*tokens, index), None) for index, item in enumerate(current))
            stack.extend(reversed(children))
            continue
        raise CanonicalJsonTypeError(
            f"value of type {type(current).__name__} is not a JSON primitive",
            pointer=format_json_pointer(tokens),
        )


_CONTAINER_TYPES = (dict, list, tuple)


def _dumps(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _keys_are_strings(value: object) -> bool:
    """Whether every object key is a ``str``; ``json.dumps`` silently turns int/float/bool/None keys into strings.

    Only called on a tree ``json.dumps`` has already serialized, so the tree is
    acyclic and the walk ends.
    """

    if not isinstance(value, _CONTAINER_TYPES):
        return True
    pending: list[object] = [value]
    pop = pending.pop
    push = pending.append
    while pending:
        node = pop()
        if isinstance(node, dict):
            for key, item in node.items():
                if not isinstance(key, str):
                    return False
                if isinstance(item, _CONTAINER_TYPES):
                    push(item)
        elif isinstance(node, (list, tuple)):
            for item in node:
                if isinstance(item, _CONTAINER_TYPES):
                    push(item)
    return True


def canonical_json_bytes(value: object) -> bytes:
    """Return the canonical UTF-8 JSON bytes of a JSON-primitive tree.

    Fast path: ``json.dumps`` (C encoder) already rejects non-JSON types, cycles
    and non-finite floats; what remains is checking that keys are strings and
    that the text encodes as strict UTF-8. Only when any of that fails does the
    pure-Python walk run, to name the offending value's JSON Pointer.
    """

    try:
        text: str | None = _dumps(value)
    except (TypeError, ValueError, RecursionError):
        text = None
    if text is not None and _keys_are_strings(value):
        try:
            return text.encode("utf-8")
        except UnicodeEncodeError:
            pass
    _validate_canonical_tree(value)
    try:
        text = _dumps(value)
    except RecursionError as exc:
        raise CanonicalJsonError("nesting exceeds the interpreter recursion limit", pointer="") from exc
    return text.encode("utf-8")


def canonical_digest(value: object) -> str:
    """Return ``sha256:<hex>`` over ``canonical_json_bytes(value)``."""

    return sha256_digest_of_bytes(canonical_json_bytes(value))


# ---------------------------------------------------------------------------
# Strict reader
# ---------------------------------------------------------------------------


class StrictJsonError(ValueError):
    """Untrusted JSON bytes were rejected; ``code`` is a registered machine code."""

    def __init__(self, code: str, message: str, *, pointer: str | None = None) -> None:
        if code not in STRICT_JSON_ERROR_CODES:
            raise ValueError(f"unregistered strict JSON error code: {code}")
        self.code = code
        self.message = message
        self.pointer = pointer
        location = f" at JSON pointer {pointer!r}" if pointer is not None else ""
        super().__init__(f"{code}: {message}{location}")

    @property
    def details(self) -> dict[str, str]:
        return {"pointer": self.pointer} if self.pointer is not None else {}


class _PairList(list):
    """Object members in document order, resolved into a dict after parsing."""


class _NonFiniteNumber:
    __slots__ = ("literal",)

    def __init__(self, literal: str) -> None:
        self.literal = literal


def _parse_constant(literal: str) -> _NonFiniteNumber:
    return _NonFiniteNumber(literal)


def _parse_float(literal: str) -> float | _NonFiniteNumber:
    value = float(literal)
    if not math.isfinite(value):
        return _NonFiniteNumber(literal)
    return value


def _has_lone_surrogate(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


def _resolve_tree(value: object, tokens: tuple[str | int, ...], depth: int, max_depth: int) -> object:
    if isinstance(value, _NonFiniteNumber):
        raise StrictJsonError(
            "json_non_finite_number",
            f"non-finite number {value.literal!r} is not allowed",
            pointer=format_json_pointer(tokens),
        )
    if isinstance(value, str):
        if _has_lone_surrogate(value):
            raise StrictJsonError(
                "json_invalid",
                "string contains a lone surrogate escape",
                pointer=format_json_pointer(tokens),
            )
        return value
    if isinstance(value, (_PairList, list)):
        if depth + 1 > max_depth:
            raise StrictJsonError(
                "json_too_deep",
                f"nesting exceeds {max_depth} levels",
                pointer=format_json_pointer(tokens),
            )
    if isinstance(value, _PairList):
        resolved: dict[str, object] = {}
        for key, item in value:
            child_tokens = (*tokens, key)
            if _has_lone_surrogate(key):
                raise StrictJsonError(
                    "json_invalid",
                    "object key contains a lone surrogate escape",
                    pointer=format_json_pointer(child_tokens),
                )
            if key in resolved:
                raise StrictJsonError(
                    "json_duplicate_key",
                    f"duplicate object key {key!r}",
                    pointer=format_json_pointer(child_tokens),
                )
            resolved[key] = _resolve_tree(item, child_tokens, depth + 1, max_depth)
        return resolved
    if isinstance(value, list):
        return [_resolve_tree(item, (*tokens, index), depth + 1, max_depth) for index, item in enumerate(value)]
    return value


def strict_json_loads(
    raw: bytes | bytearray | memoryview,
    *,
    max_bytes: int,
    max_depth: int = DEFAULT_MAX_JSON_DEPTH,
) -> object:
    """Parse untrusted JSON bytes under the strict reader rules (see module doc).

    The result is plain ``dict``/``list``/``str``/``int``/``float``/``bool``/``None``;
    narrow it by validating (``Model.model_validate``) rather than by indexing.
    """

    if not isinstance(raw, (bytes, bytearray, memoryview)):
        raise TypeError(f"strict_json_loads expects bytes, not {type(raw).__name__}")
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    if not 1 <= max_depth <= MAX_SUPPORTED_JSON_DEPTH:
        raise ValueError(f"max_depth must be between 1 and {MAX_SUPPORTED_JSON_DEPTH}")
    data = bytes(raw)
    if len(data) > max_bytes:
        raise StrictJsonError("json_too_large", f"document is {len(data)} bytes; limit is {max_bytes}")
    if data.startswith(_UTF8_BOM):
        raise StrictJsonError("json_bom_present", "document starts with a UTF-8 byte order mark")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise StrictJsonError(
            "json_invalid_utf8",
            f"document is not valid UTF-8 (byte offset {exc.start})",
        ) from exc
    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_PairList,
            parse_constant=_parse_constant,
            parse_float=_parse_float,
        )
    except RecursionError as exc:
        raise StrictJsonError("json_too_deep", f"nesting exceeds {max_depth} levels") from exc
    except json.JSONDecodeError as exc:
        raise StrictJsonError(
            "json_invalid",
            f"{exc.msg} (line {exc.lineno}, column {exc.colno})",
        ) from exc
    except ValueError as exc:
        # int() digit-count limits and similar number conversion failures.
        raise StrictJsonError("json_invalid", str(exc)) from exc
    return _resolve_tree(parsed, (), 0, max_depth)


__all__ = [
    "CanonicalJsonError",
    "CanonicalJsonTypeError",
    "DEFAULT_MAX_JSON_DEPTH",
    "MAX_SUPPORTED_JSON_DEPTH",
    "STRICT_JSON_ERROR_CODES",
    "StrictJsonError",
    "canonical_digest",
    "canonical_json_bytes",
    "escape_json_pointer_token",
    "format_json_pointer",
    "is_json_pointer",
    "strict_json_loads",
]
