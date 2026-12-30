"""JSON utility helpers with protobuf compatibility and no blind stringification."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Iterable
from datetime import date, datetime, time
from enum import Enum
from pathlib import Path
from typing import Any, NotRequired, TypedDict, Unpack, cast
from uuid import UUID

from kait_os_main.utils.text_truncation import truncate_text_middle

JSONScalar = str | int | float | bool | None
JSONValue = JSONScalar | list["JSONValue"] | dict[str, "JSONValue"]


class JSONDumpsKwargs(TypedDict):
    """Supported keyword contract for :func:`safe_json_dumps`.

    ``safe_json_dumps`` owns the encoder class so callers cannot replace the
    protobuf/structured sanitizer with a second serialization owner.
    """

    skipkeys: NotRequired[bool]
    ensure_ascii: NotRequired[bool]
    check_circular: NotRequired[bool]
    allow_nan: NotRequired[bool]
    indent: NotRequired[int | str | None]
    separators: NotRequired[tuple[str, str] | None]
    default: NotRequired[Callable[[Any], Any] | None]
    sort_keys: NotRequired[bool]


class JSONLoadsKwargs(TypedDict):
    """Supported keyword contract for :func:`safe_json_loads`."""

    cls: NotRequired[type[json.JSONDecoder] | None]
    object_hook: NotRequired[Callable[[dict[Any, Any]], Any] | None]
    parse_float: NotRequired[Callable[[str], Any] | None]
    parse_int: NotRequired[Callable[[str], Any] | None]
    parse_constant: NotRequired[Callable[[str], Any] | None]
    object_pairs_hook: NotRequired[Callable[[list[tuple[Any, Any]]], Any] | None]
    strict: NotRequired[bool]


def _to_json_key(key: object) -> str:
    if isinstance(key, str):
        return key
    if isinstance(key, (int, float, bool)) or key is None:
        return json.dumps(key, ensure_ascii=False)
    if isinstance(key, tuple):
        return json.dumps([_to_json_key(item) for item in key], ensure_ascii=False)
    return f"[non_string_key:{type(key).__name__}]"


def _sanitize_for_json(
    obj: object,
    seen: set[int] | None = None,
    *,
    circular_value: JSONValue = None,
) -> JSONValue:
    """Normalize any object into JSON-compatible data without `str(obj)` fallback."""
    if seen is None:
        seen = set()

    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj

    if isinstance(obj, (bytes, bytearray, memoryview)):
        return bytes(obj).decode("utf-8", errors="replace")

    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()

    if isinstance(obj, UUID):
        return str(obj)

    if isinstance(obj, Path):
        return str(obj)

    if isinstance(obj, Enum):
        enum_value = obj.value
        if isinstance(enum_value, (str, int, float, bool)) or enum_value is None:
            return enum_value
        return obj.name

    obj_id = id(obj)
    if obj_id in seen:
        return circular_value
    seen = {*seen, obj_id}

    if isinstance(obj, dict):
        return {_to_json_key(key): _sanitize_for_json(value, seen, circular_value=circular_value) for key, value in obj.items()}

    if isinstance(obj, (list, tuple, set, frozenset)):
        return [_sanitize_for_json(item, seen, circular_value=circular_value) for item in obj]

    if type(obj).__name__ == "RepeatedComposite":
        repeated_items = cast(Iterable[object], obj)
        return [_sanitize_for_json(item, seen, circular_value=circular_value) for item in repeated_items]

    if type(obj).__name__ == "MapComposite":
        try:
            raw_dict = dict(cast(Iterable[tuple[object, object]], obj))
        except Exception:
            raw_dict = {}
        return {_to_json_key(key): _sanitize_for_json(value, seen, circular_value=circular_value) for key, value in raw_dict.items()}

    if hasattr(obj, "DESCRIPTOR") and hasattr(obj, "ListFields"):
        normalized: dict[str, JSONValue] = {}
        try:
            for field, value in obj.ListFields():
                field_name = getattr(field, "name", None) or _to_json_key(field)
                normalized[str(field_name)] = _sanitize_for_json(value, seen, circular_value=circular_value)
            return normalized
        except Exception:
            return {"_non_serializable_type": type(obj).__name__}

    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        try:
            return _sanitize_for_json(dataclasses.asdict(cast(Any, obj)), seen, circular_value=circular_value)
        except Exception:
            return {"_non_serializable_type": type(obj).__name__}

    model_dump = getattr(obj, "model_dump", None)
    if callable(model_dump):
        try:
            dumped = model_dump()
            return _sanitize_for_json(dumped, seen, circular_value=circular_value)
        except Exception:
            return {"_non_serializable_type": type(obj).__name__}

    legacy_dict = getattr(obj, "dict", None)
    if callable(legacy_dict):
        try:
            dumped = legacy_dict()
            return _sanitize_for_json(dumped, seen, circular_value=circular_value)
        except Exception:
            return {"_non_serializable_type": type(obj).__name__}

    if hasattr(obj, "__dict__"):
        try:
            source = {k: v for k, v in vars(obj).items() if not str(k).startswith("_")}
        except Exception:
            source = {}
        if source:
            return {_to_json_key(key): _sanitize_for_json(value, seen, circular_value=circular_value) for key, value in source.items()}

    return {"_non_serializable_type": type(obj).__name__}


class ProtobufJSONEncoder(json.JSONEncoder):
    """Backwards-compatible encoder entrypoint using the same sanitizer."""

    def default(self, obj: object) -> JSONValue:  # noqa: D401
        return _sanitize_for_json(obj)


def to_json_compatible(obj: object, *, circular_value: JSONValue = None) -> JSONValue:
    """Public SSOT helper for JSON-compatible normalization."""
    return _sanitize_for_json(obj, circular_value=circular_value)


def clone_json_value(obj: object) -> object:
    """Clone JSON-like payloads without generic `copy.deepcopy`.

    This helper is intentionally limited to container payloads used by runtime
    metadata/transcript/content structures. Non-container values are returned
    as-is.
    """
    if isinstance(obj, dict):
        return {key: clone_json_value(value) for key, value in obj.items()}
    if isinstance(obj, list):
        return [clone_json_value(item) for item in obj]
    if isinstance(obj, tuple):
        return tuple(clone_json_value(item) for item in obj)
    if isinstance(obj, set):
        return {clone_json_value(item) for item in obj}
    if isinstance(obj, frozenset):
        return frozenset(clone_json_value(item) for item in obj)
    return obj


class OwnedSnapshotCloneError(ValueError):
    """Raised when an owned snapshot cannot guarantee mutation isolation."""


def clone_owned_snapshot(
    obj: object,
    *,
    memo: dict[int, object] | None = None,
    path: str = "$",
    _active_paths: dict[int, str] | None = None,
) -> object:
    """Clone an owned runtime snapshot without silently aliasing unknown leaves.

    Known immutable scalar values are safe to share. Mutable built-in containers
    preserve alias topology through ``memo``; byte buffers receive independent
    storage. Cycles and unsupported object types fail closed because returning the
    original object would violate rollback and caller/result isolation contracts.
    """

    if obj is None or isinstance(
        obj,
        (str, int, float, bool, bytes, datetime, date, time, UUID, Path, Enum),
    ):
        return obj

    if memo is None:
        memo = {}
    if _active_paths is None:
        _active_paths = {}

    obj_id = id(obj)
    active_path = _active_paths.get(obj_id)
    if active_path is not None:
        raise OwnedSnapshotCloneError(
            f"owned snapshot cycle at {path}; object is already active at {active_path}"
        )
    if obj_id in memo:
        return memo[obj_id]

    if isinstance(obj, bytearray):
        cloned_bytearray = bytearray(obj)
        memo[obj_id] = cloned_bytearray
        return cloned_bytearray
    if isinstance(obj, memoryview):
        cloned_memoryview = (
            memoryview(obj.tobytes())
            if obj.readonly
            else memoryview(bytearray(obj.tobytes()))
        )
        memo[obj_id] = cloned_memoryview
        return cloned_memoryview

    _active_paths[obj_id] = path
    try:
        if isinstance(obj, dict):
            cloned_dict: dict[object, object] = {}
            memo[obj_id] = cloned_dict
            for index, (key, value) in enumerate(obj.items()):
                key_path = f"{path}.<key:{index}>"
                cloned_key = clone_owned_snapshot(
                    key,
                    memo=memo,
                    path=key_path,
                    _active_paths=_active_paths,
                )
                value_path = f"{path}.{key}" if isinstance(key, str) else f"{path}[{index}]"
                cloned_dict[cloned_key] = clone_owned_snapshot(
                    value,
                    memo=memo,
                    path=value_path,
                    _active_paths=_active_paths,
                )
            return cloned_dict
        if isinstance(obj, list):
            cloned_list: list[object] = []
            memo[obj_id] = cloned_list
            cloned_list.extend(
                clone_owned_snapshot(
                    item,
                    memo=memo,
                    path=f"{path}[{index}]",
                    _active_paths=_active_paths,
                )
                for index, item in enumerate(obj)
            )
            return cloned_list
        if isinstance(obj, tuple):
            cloned_tuple = tuple(
                clone_owned_snapshot(
                    item,
                    memo=memo,
                    path=f"{path}[{index}]",
                    _active_paths=_active_paths,
                )
                for index, item in enumerate(obj)
            )
            memo[obj_id] = cloned_tuple
            return cloned_tuple
        if isinstance(obj, set):
            cloned_set = {
                clone_owned_snapshot(
                    item,
                    memo=memo,
                    path=f"{path}[{index}]",
                    _active_paths=_active_paths,
                )
                for index, item in enumerate(obj)
            }
            memo[obj_id] = cloned_set
            return cloned_set
        if isinstance(obj, frozenset):
            cloned_frozenset = frozenset(
                clone_owned_snapshot(
                    item,
                    memo=memo,
                    path=f"{path}[{index}]",
                    _active_paths=_active_paths,
                )
                for index, item in enumerate(obj)
            )
            memo[obj_id] = cloned_frozenset
            return cloned_frozenset
    except Exception:
        memo.pop(obj_id, None)
        raise
    finally:
        _active_paths.pop(obj_id, None)

    raise OwnedSnapshotCloneError(
        f"owned snapshot does not support {type(obj).__name__} at {path}"
    )


def to_bounded_json_compatible(
    obj: object,
    *,
    max_depth: int = 16,
    max_items: int = 256,
    max_string_length: int = 20000,
    circular_value: JSONValue = None,
) -> JSONValue:
    """Return a bounded JSON-compatible diagnostic snapshot.

    Runtime diagnostics may include provider SDK exceptions whose response/error
    objects point back into deeply nested exception graphs. Those payloads are
    useful as evidence, but they must never be allowed to trip Python's
    recursion limit while logging, cloning, or persisting turn metadata. This
    helper preserves shallow JSON-compatible evidence while marking bounded
    depth/item/string truncation explicitly.
    """

    active: set[int] = set()

    def _truncate_text(value: str) -> str:
        if max_string_length < 0 or len(value) <= max_string_length:
            return value
        return truncate_text_middle(value, max_chars=max_string_length)

    def _bounded(value: object, depth: int) -> JSONValue:
        if value is None or isinstance(value, (int, float, bool)):
            return value
        if isinstance(value, str):
            return _truncate_text(value)
        if isinstance(value, (bytes, bytearray, memoryview)):
            return _truncate_text(bytes(value).decode("utf-8", errors="replace"))
        if isinstance(value, (datetime, date, time)):
            return value.isoformat()
        if isinstance(value, UUID):
            return str(value)
        if isinstance(value, Path):
            return str(value)
        if isinstance(value, Enum):
            enum_value = value.value
            if isinstance(enum_value, (str, int, float, bool)) or enum_value is None:
                return _bounded(enum_value, depth)
            return value.name

        if depth <= 0:
            return {"_truncated_type": type(value).__name__, "_truncated_reason": "max_depth"}

        value_id = id(value)
        if value_id in active:
            return circular_value
        active.add(value_id)
        try:
            if isinstance(value, dict):
                mapping_items = list(value.items())
                projected_mapping: dict[str, JSONValue] = {}
                for index, (key, item) in enumerate(mapping_items):
                    if index >= max_items:
                        projected_mapping["_truncated_items"] = len(mapping_items) - max_items
                        break
                    projected_mapping[_to_json_key(key)] = _bounded(item, depth - 1)
                return projected_mapping

            if isinstance(value, (list, tuple, set, frozenset)):
                sequence_items = list(value)
                projected_list = [_bounded(item, depth - 1) for item in sequence_items[:max_items]]
                if len(sequence_items) > max_items:
                    projected_list.append({"_truncated_items": len(sequence_items) - max_items})
                return projected_list

            if type(value).__name__ == "RepeatedComposite":
                repeated_items = list(cast(Iterable[object], value))
                projected_list = [_bounded(item, depth - 1) for item in repeated_items[:max_items]]
                if len(repeated_items) > max_items:
                    projected_list.append({"_truncated_items": len(repeated_items) - max_items})
                return projected_list

            if type(value).__name__ == "MapComposite":
                try:
                    raw_dict = dict(cast(Iterable[tuple[object, object]], value))
                except Exception:
                    raw_dict = {}
                return _bounded(raw_dict, depth - 1)

            if hasattr(value, "DESCRIPTOR") and hasattr(value, "ListFields"):
                normalized: dict[str, JSONValue] = {}
                try:
                    fields = list(value.ListFields())
                    for index, (field, field_value) in enumerate(fields):
                        if index >= max_items:
                            normalized["_truncated_items"] = len(fields) - max_items
                            break
                        field_name = getattr(field, "name", None) or _to_json_key(field)
                        normalized[str(field_name)] = _bounded(field_value, depth - 1)
                    return normalized
                except Exception:
                    return {"_non_serializable_type": type(value).__name__}

            if dataclasses.is_dataclass(value) and not isinstance(value, type):
                try:
                    dataclass_fields = dataclasses.fields(cast(Any, value))
                    projected_dataclass: dict[str, JSONValue] = {}
                    for index, field in enumerate(dataclass_fields):
                        if index >= max_items:
                            projected_dataclass["_truncated_items"] = len(dataclass_fields) - max_items
                            break
                        projected_dataclass[str(field.name)] = _bounded(getattr(value, field.name), depth - 1)
                    return projected_dataclass
                except Exception:
                    return {"_non_serializable_type": type(value).__name__}

            model_dump = getattr(value, "model_dump", None)
            if callable(model_dump):
                try:
                    return _bounded(model_dump(), depth - 1)
                except Exception:
                    return {"_non_serializable_type": type(value).__name__}

            legacy_dict = getattr(value, "dict", None)
            if callable(legacy_dict):
                try:
                    return _bounded(legacy_dict(), depth - 1)
                except Exception:
                    return {"_non_serializable_type": type(value).__name__}

            if hasattr(value, "__dict__"):
                try:
                    source = {
                        key: item
                        for key, item in vars(value).items()
                        if not str(key).startswith("_")
                    }
                except Exception:
                    source = {}
                if source:
                    return _bounded(source, depth - 1)

            return {"_non_serializable_type": type(value).__name__}
        finally:
            active.discard(value_id)

    return _bounded(obj, max_depth)


def safe_json_dumps(obj: object, **kwargs: Unpack[JSONDumpsKwargs]) -> str:
    """Serialize payload as JSON after structured compatibility sanitization."""
    sanitized_obj = to_json_compatible(obj)
    return json.dumps(sanitized_obj, cls=ProtobufJSONEncoder, **kwargs)


def safe_json_loads(s: str, **kwargs: Unpack[JSONLoadsKwargs]) -> JSONValue:
    """Safely deserialize JSON text."""
    return cast(JSONValue, json.loads(s, **kwargs))
