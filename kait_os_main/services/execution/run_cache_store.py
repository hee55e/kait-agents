"""
Execution run_cache external store.

DB에는 run_cache 메타데이터만 남기고, 대용량 payload는 파일로 외부화한다.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from kait_os_main.services.system.app_paths import get_app_data_root

_RUN_CACHE_MODE_KEY = "_run_cache_mode"
_RUN_CACHE_BACKEND_KEY = "_run_cache_backend"
_RUN_CACHE_REF_KEY = "_run_cache_ref"
_RUN_CACHE_BYTES_KEY = "_run_cache_bytes"
_RUN_CACHE_SHA256_KEY = "_run_cache_sha256"
_RUN_CACHE_SUMMARY_KEY = "_run_cache_summary"
_RUN_CACHE_OFFLOADED_AT_KEY = "_run_cache_offloaded_at"
_RUN_CACHE_STORAGE_VERSION_KEY = "_run_cache_storage_version"
_RUN_CACHE_LOAD_ERROR_KEY = "_run_cache_load_error"

_RUN_CACHE_MODE_EXTERNAL = "external"
_RUN_CACHE_BACKEND_FILESYSTEM = "filesystem"
_RUN_CACHE_STORAGE_VERSION = 1

PENDING_INPUT_PROJECTION_VERSION_KEY = "_pending_input_projection_version"
PENDING_INPUT_INJECTIONS_RUN_CACHE_KEY = "pending_input_injections"
PENDING_INPUT_INJECTION_REVISION_RUN_CACHE_KEY = "pending_input_revision"
PENDING_INPUT_PROJECTION_KEYS = (
    PENDING_INPUT_PROJECTION_VERSION_KEY,
    PENDING_INPUT_INJECTIONS_RUN_CACHE_KEY,
    PENDING_INPUT_INJECTION_REVISION_RUN_CACHE_KEY,
)


def pending_input_projection(run_cache: Mapping[str, object]) -> dict[str, object] | None:
    """Read the DB-owned overlay; an unknown or malformed version is never legacy."""
    if PENDING_INPUT_PROJECTION_VERSION_KEY not in run_cache:
        return None
    version = run_cache[PENDING_INPUT_PROJECTION_VERSION_KEY]
    revision = run_cache.get(PENDING_INPUT_INJECTION_REVISION_RUN_CACHE_KEY)
    if (type(version) is not int or version != 1 or type(revision) is not int or revision < 0
            or not isinstance(run_cache.get(PENDING_INPUT_INJECTIONS_RUN_CACHE_KEY), list)):
        raise ValueError("invalid pending input projection")
    return {key: run_cache[key] for key in PENDING_INPUT_PROJECTION_KEYS}


def _resolve_run_cache_store_root() -> Path:
    override = os.getenv("KAIT_EXECUTION_RUN_CACHE_STORE_DIR", "").strip()
    if override:
        root = Path(override).expanduser().resolve()
    else:
        root = (get_app_data_root() / "runtime" / "execution_run_cache").resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _resolve_db_inline_budget_bytes() -> int:
    raw = os.getenv("KAIT_EXECUTION_RUN_CACHE_DB_MAX_BYTES", "").strip()
    if not raw:
        return 64 * 1024
    try:
        parsed = int(raw)
    except ValueError:
        return 64 * 1024
    return max(1024, parsed)


def _serialize_payload(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _summarize_payload(payload: dict[str, Any]) -> dict[str, Any]:
    keys = list(payload.keys())
    return {
        "top_level_keys_count": len(keys),
        "top_level_keys_sample": keys[:20],
    }


def is_external_run_cache_metadata(run_cache: Any) -> bool:
    return (
        isinstance(run_cache, dict)
        and run_cache.get(_RUN_CACHE_MODE_KEY) == _RUN_CACHE_MODE_EXTERNAL
        and run_cache.get(_RUN_CACHE_BACKEND_KEY) == _RUN_CACHE_BACKEND_FILESYSTEM
        and isinstance(run_cache.get(_RUN_CACHE_REF_KEY), str)
    )


def get_external_run_cache_ref(run_cache: dict[str, Any] | None) -> str | None:
    if not is_external_run_cache_metadata(run_cache):
        return None
    ref = str(run_cache.get(_RUN_CACHE_REF_KEY) or "").strip()
    if not ref:
        return None
    return ref


def prepare_run_cache_for_storage(
    *,
    execution_id: UUID,
    run_cache: dict[str, Any],
) -> dict[str, Any]:
    """
    DB 저장용 run_cache 변환.

    - budget 이하: 원본 run_cache 그대로 저장
    - budget 초과: 파일로 외부화하고 DB에는 메타데이터만 저장
    """
    if is_external_run_cache_metadata(run_cache):
        return dict(run_cache)

    projection = pending_input_projection(run_cache)
    bulk_cache = {key: value for key, value in run_cache.items() if not projection or key not in PENDING_INPUT_PROJECTION_KEYS}
    serialized = _serialize_payload(bulk_cache)
    payload_bytes = len(serialized)
    inline_budget_bytes = _resolve_db_inline_budget_bytes()
    if payload_bytes <= inline_budget_bytes:
        return run_cache

    run_cache_root = _resolve_run_cache_store_root()
    # A prepared write must never replace bytes referenced by a committed row.
    ref_name = f"{execution_id}-{uuid4().hex}.json"
    target = (run_cache_root / ref_name).resolve()
    if target.parent != run_cache_root:
        raise ValueError("run_cache target path escaped storage root")

    tmp_target = target.with_name(f"{target.name}.tmp-{uuid4().hex}")
    tmp_target.write_bytes(serialized)
    tmp_target.replace(target)

    sha256 = hashlib.sha256(serialized).hexdigest()
    return {
        _RUN_CACHE_MODE_KEY: _RUN_CACHE_MODE_EXTERNAL,
        _RUN_CACHE_BACKEND_KEY: _RUN_CACHE_BACKEND_FILESYSTEM,
        _RUN_CACHE_REF_KEY: ref_name,
        _RUN_CACHE_BYTES_KEY: payload_bytes,
        _RUN_CACHE_SHA256_KEY: sha256,
        _RUN_CACHE_SUMMARY_KEY: _summarize_payload(bulk_cache),
        _RUN_CACHE_OFFLOADED_AT_KEY: datetime.now(UTC).isoformat(),
        _RUN_CACHE_STORAGE_VERSION_KEY: _RUN_CACHE_STORAGE_VERSION,
        **(projection or {}),
    }


def resolve_run_cache_for_response(
    run_cache: dict[str, Any] | None,
    *,
    expand_external: bool = False,
) -> dict[str, Any] | None:
    """
    API 응답용 run_cache 반환.

    - expand_external=False: DB 메타데이터 그대로 반환
    - expand_external=True: 외부화 payload를 로드해 반환
    """
    if run_cache is None:
        return None
    if not is_external_run_cache_metadata(run_cache):
        return run_cache
    if not expand_external:
        return run_cache

    projection = pending_input_projection(run_cache)
    loaded, error = load_external_run_cache_payload(run_cache)
    if error:
        merged = dict(run_cache)
        merged[_RUN_CACHE_LOAD_ERROR_KEY] = error
        return merged
    return {**loaded, **projection} if projection is not None else loaded


def load_external_run_cache_payload(run_cache: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    if not is_external_run_cache_metadata(run_cache):
        return None, "run_cache is not external metadata"

    ref_name = str(run_cache.get(_RUN_CACHE_REF_KEY) or "").strip()
    if not ref_name:
        return None, "missing run_cache reference"

    run_cache_root = _resolve_run_cache_store_root()
    target = (run_cache_root / ref_name).resolve()
    if target.parent != run_cache_root:
        return None, "invalid run_cache reference path"
    if not target.exists():
        return None, f"run_cache payload not found: {ref_name}"

    try:
        raw = target.read_bytes()
    except OSError as exc:
        return None, f"run_cache payload read failed: {exc}"

    expected_sha256 = run_cache.get(_RUN_CACHE_SHA256_KEY)
    if isinstance(expected_sha256, str) and expected_sha256:
        actual_sha256 = hashlib.sha256(raw).hexdigest()
        if actual_sha256 != expected_sha256:
            return None, "run_cache payload checksum mismatch"

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"run_cache payload decode failed: {exc}"

    if not isinstance(payload, dict):
        return None, "run_cache payload shape is not a dict"
    return payload, None


def delete_external_run_cache_payload(run_cache: dict[str, Any] | None) -> bool:
    if not is_external_run_cache_metadata(run_cache):
        return False

    ref_name = str(run_cache.get(_RUN_CACHE_REF_KEY) or "").strip()
    if not ref_name:
        return False

    run_cache_root = _resolve_run_cache_store_root()
    target = (run_cache_root / ref_name).resolve()
    if target.parent != run_cache_root:
        return False
    if not target.exists():
        return False

    try:
        target.unlink()
        return True
    except OSError:
        return False
