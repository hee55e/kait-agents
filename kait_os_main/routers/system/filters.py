# 파일명: routers/filters.py

import fnmatch
import os
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.context.provider import get_context_builder
from kait_os_main.crud.ai import crud_context_filter
from kait_os_main.db_models.context_filter import ContextFilter as ContextFilterModel
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.user import User
from kait_os_main.routers.dependencies import get_or_404, verify_system_or_user_access
from kait_os_main.schemas.context_filter import ContextFilter, ContextFilterCreate, ContextFilterUpdate
from kait_os_main.services.system import app_paths
from kait_os_main.services.system.authn import get_current_active_user

router = APIRouter()


FILTER_GROUP_KEYS = (
    "system_prompt_parts",
    "history_parts",
    "pre_input_context_parts",
    "user_prompt_parts",
    "late_context_parts",
)

_PROCESSOR_CONFIG_KEY_OVERRIDES: dict[str, str] = {
    "pipeline": "pipeline_filter_config",
    "pipeline_history": "pipeline_history_config",
}
_USAGE_EXAMPLE_CONFIG_SKIP_KEYS = {
    "perception_pipeline_enabled",
    "perception_pipeline",
    "context_visibility",
}


def _normalize_config_key(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _extract_config_key_from_apply_signature(manifest: dict[str, Any]) -> str | None:
    apply_signature = manifest.get("apply_signature")
    if not isinstance(apply_signature, dict):
        return None
    config_source = _normalize_config_key(apply_signature.get("config_source"))
    if not config_source or not config_source.startswith("processor.config."):
        return None
    suffix = config_source.removeprefix("processor.config.")
    key = suffix.split(".", 1)[0].strip()
    return key or None


def _extract_config_keys_from_usage_example(manifest: dict[str, Any]) -> list[str]:
    usage_example = manifest.get("usage_example")
    if not isinstance(usage_example, dict):
        return []
    usage_config = usage_example.get("config")
    if not isinstance(usage_config, dict):
        return []

    keys: list[str] = []
    for key in usage_config:
        normalized = _normalize_config_key(key)
        if not normalized or normalized in _USAGE_EXAMPLE_CONFIG_SKIP_KEYS:
            continue
        keys.append(normalized)
    return keys


def _resolve_processor_config_key(filter_type: str, manifest: dict[str, Any]) -> str:
    explicit = _normalize_config_key(manifest.get("processor_config_key"))
    if explicit:
        return explicit

    override = _PROCESSOR_CONFIG_KEY_OVERRIDES.get(filter_type)
    if override:
        return override

    source_key = _extract_config_key_from_apply_signature(manifest)
    if source_key:
        return source_key

    usage_keys = _extract_config_keys_from_usage_example(manifest)
    if usage_keys:
        return usage_keys[0]

    if filter_type:
        return f"{filter_type}_filter"
    return "filter_config"


def _resolve_processor_config_key_aliases(
    manifest: dict[str, Any],
    *,
    primary_key: str,
) -> list[str]:
    declared_aliases = manifest.get("processor_config_key_aliases")
    if not isinstance(declared_aliases, list):
        return []

    aliases = [
        normalized
        for item in declared_aliases
        if (normalized := _normalize_config_key(item))
    ]

    deduped: list[str] = []
    seen: set[str] = set()
    for key in aliases:
        if not key or key == primary_key or key in seen:
            continue
        seen.add(key)
        deduped.append(key)
    return deduped


def _enrich_manifest_with_config_binding(filter_type: str, manifest: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(manifest, dict):
        manifest = {}
    enriched = dict(manifest)
    primary_key = _resolve_processor_config_key(filter_type, enriched)
    aliases = _resolve_processor_config_key_aliases(
        enriched,
        primary_key=primary_key,
    )

    enriched["processor_config_key"] = primary_key
    enriched["processor_config_key_aliases"] = aliases
    return enriched


def _load_manifests_from_filesystem() -> dict[str, dict[str, Any]]:
    """ContextBuilder가 초기화되지 않은 경우를 대비한 레지스트리 기반 로딩."""
    try:
        from kait_os_main.core.config import config
        from kait_os_main.core.context.filters.registry import FilterRegistry
    except Exception:
        return {}

    registry = FilterRegistry.get_instance()
    project_root = app_paths.get_package_root()

    custom_paths_value = getattr(config, "CUSTOM_FILTERS_PATHS", "")
    if custom_paths_value:
        for path_str in custom_paths_value.split(","):
            path_str = path_str.strip()
            if not path_str:
                continue
            candidate = Path(path_str).expanduser()
            if not candidate.is_absolute():
                candidate = (project_root / candidate).resolve()
            if candidate.exists():
                registry.add_plugin_path(candidate, discover=True)

    manifests: dict[str, dict[str, Any]] = {}
    for filter_type in registry.list_types():
        manifest = registry.get_manifest(filter_type) or {}
        if "filter_type" not in manifest:
            manifest = {**manifest, "filter_type": filter_type}
        manifests[filter_type] = _enrich_manifest_with_config_binding(filter_type, manifest)

    return manifests


def _normalize_manifest_path(path: str | None) -> str:
    if not path:
        return ""
    return path.replace("\\", "/").lower()


def _infer_filter_variant(filter_type: str, manifest: dict[str, Any] | None) -> str:
    """
    Resolve filter variant without requiring the frontend to parse file paths.
    Priority:
    1) explicit manifest.filter_variant
    2) runtime/db prefix (sandbox_ / custom_)
    3) manifest path hints (.../base/... , .../custom/... , .../sandbox/...)
    4) plugin flag
    """
    explicit = (manifest or {}).get("filter_variant")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip().lower()

    if filter_type.startswith("sandbox_"):
        return "sandbox"
    if filter_type.startswith("custom_"):
        return "custom"

    manifest_path = _normalize_manifest_path((manifest or {}).get("_manifest_path"))
    if "/sandbox/" in manifest_path:
        return "sandbox"
    if "/custom/" in manifest_path:
        return "custom"
    if "/base/" in manifest_path:
        return "base"

    if (manifest or {}).get("_is_plugin"):
        return "plugin"

    return "unknown"


def _infer_filter_scope(user_id: UUID | None) -> str:
    return "system" if user_id is None else "user"


@router.post("/", response_model=ContextFilter, status_code=status.HTTP_201_CREATED)
async def create_new_filter(
    filter_data: ContextFilterCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """사용자 정의 컨텍스트 필터를 생성합니다."""
    try:
        new_filter = await crud_context_filter.create_filter(
            db=db, user_id=current_user.user_id, filter_data=filter_data
        )
        await db.commit()
        return new_filter
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"필터 생성 실패: {str(e)}")


@router.get("/", response_model=list[ContextFilter])
async def get_available_filters(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """사용 가능한 모든 필터(내 필터 + 시스템 기본 필터) 목록을 조회합니다."""
    try:
        return await crud_context_filter.list_filters(db=db, user_id=current_user.user_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"필터 조회 실패: {str(e)}")


@router.get("/grouped")
async def get_grouped_filters(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    _context_builder: Any = Depends(get_context_builder),
):
    """매니페스트의 output_type에 따라 그룹화된 필터 목록을 반환합니다."""
    try:
        # 레지스트리 기반 매니페스트 로드 (개발 모드에서도 즉시 반영)
        available_manifests = _load_manifests_from_filesystem()

        filters = await crud_context_filter.list_filters(db=db, user_id=current_user.user_id)
        parsed_filters = [ContextFilter.model_validate(f, from_attributes=True) for f in filters]

        grouped: OrderedDict[str, list[dict]] = OrderedDict((key, []) for key in FILTER_GROUP_KEYS)
        grouped["other"] = []

        for filter_obj in parsed_filters:
            payload = filter_obj.model_dump()
            manifest = available_manifests.get(filter_obj.filter_type)
            output_type = (manifest.get("output_type") if manifest else None) or "other"
            filter_variant = _infer_filter_variant(filter_obj.filter_type, manifest)
            filter_scope = _infer_filter_scope(filter_obj.user_id)

            if output_type not in grouped:
                grouped[output_type] = []

            payload["output_type"] = output_type
            payload["filter_variant"] = filter_variant
            payload["filter_scope"] = filter_scope
            payload["is_system_filter"] = filter_scope == "system"
            payload["is_custom_filter"] = filter_variant in {"custom", "sandbox", "plugin"} or filter_scope == "user"

            merged_manifest = dict(manifest or {})
            merged_manifest = _enrich_manifest_with_config_binding(filter_obj.filter_type, merged_manifest)
            merged_manifest.setdefault("filter_variant", filter_variant)
            payload["manifest"] = merged_manifest
            grouped[output_type].append(payload)

        return grouped
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"필터 조회 실패: {str(e)}")


@router.get("/{filter_id}", response_model=ContextFilter)
async def get_filter_detail(
    filter_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """특정 필터의 상세 정보를 조회합니다."""
    db_filter = await get_or_404(
        crud_context_filter.get_filter, db=db, filter_id=filter_id, detail="필터를 찾을 수 없습니다."
    )
    verify_system_or_user_access(db_filter, current_user.user_id, "필터")
    return db_filter


@router.put("/{filter_id}", response_model=ContextFilter)
async def update_filter(
    filter_id: UUID,
    filter_update: ContextFilterUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """특정 필터를 업데이트합니다. (자신이 생성한 필터만 수정 가능)"""
    db_filter = await get_or_404(
        crud_context_filter.get_filter, db=db, filter_id=filter_id, detail="필터를 찾을 수 없습니다."
    )
    verify_system_or_user_access(db_filter, current_user.user_id, "필터", allow_modify=True)

    updated_filter = await crud_context_filter.update_filter(db=db, filter_id=filter_id, filter_data=filter_update)
    if not updated_filter:
        raise HTTPException(status_code=500, detail="필터 업데이트에 실패했습니다.")

    await db.commit()
    return updated_filter


@router.delete("/{filter_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_filter(
    filter_id: UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """특정 필터를 삭제합니다. (자신이 생성한 필터만 삭제 가능)"""
    db_filter = await get_or_404(
        crud_context_filter.get_filter, db=db, filter_id=filter_id, detail="필터를 찾을 수 없습니다."
    )
    verify_system_or_user_access(db_filter, current_user.user_id, "필터", allow_modify=True)

    success = await crud_context_filter.delete_filter(db=db, filter_id=filter_id)
    if not success:
        raise HTTPException(status_code=500, detail="필터 삭제에 실패했습니다.")

    await db.commit()
    return None


@router.post("/seed-defaults", status_code=status.HTTP_200_OK)
async def seed_default_filters(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """매니페스트 기반으로 시스템 기본 필터를 데이터베이스에 시딩합니다."""
    try:
        available_manifests = _load_manifests_from_filesystem()

        created_count = 0
        skipped_count = 0

        for manifest in available_manifests.values():
            filter_type = manifest.get("filter_type")
            name = manifest.get("name") or filter_type
            description = manifest.get("description") or ""

            existing = await crud_context_filter.get_filter_by_name(db, name=name)
            if existing:
                skipped_count += 1
                continue

            filter_payload = ContextFilterCreate(
                name=name, description=description, filter_type=filter_type, config=manifest.get("config", {})
            )
            record = ContextFilterModel(**filter_payload.model_dump(), user_id=None)
            db.add(record)
            created_count += 1

        await db.commit()

        return {
            "success": True,
            "message": f"시딩 완료: {created_count}개 생성, {skipped_count}개 스킵",
            "created_count": created_count,
            "skipped_count": skipped_count,
        }

    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail=f"필터 시딩 실패: {str(e)}")


# ==================== Workspace File Search ====================


class FileSearchRequest(BaseModel):
    """파일 검색 요청"""

    root_path: str = Field(..., description="검색 시작 디렉토리 (절대 경로)")
    filenames: list[str] | str = Field(
        ..., description="검색할 파일명 패턴 (예: ['handler.py', 'config.py'] 또는 'handler.py, config.py')"
    )
    max_depth: int = Field(default=10, ge=1, le=10, description="최대 탐색 깊이")
    case_sensitive: bool = Field(default=False, description="대소문자 구분 여부")
    exclude_patterns: list[str] | None = Field(default=None, description="제외할 패턴 목록")


class FileMatch(BaseModel):
    """검색된 파일 정보"""

    path: str
    absolute_path: str
    name: str
    size: int
    extension: str
    parent_dir: str


class FileSearchResponse(BaseModel):
    """파일 검색 응답"""

    success: bool
    root_path: str
    search_patterns: list[str]
    files: list[FileMatch]
    total_found: int
    truncated: bool
    message: str


class WorkspaceBrowserEntry(BaseModel):
    """워크스페이스 브라우저 항목"""

    name: str
    path: str
    is_dir: bool
    size: int | None = None


class WorkspaceDirectoryResponse(BaseModel):
    """워크스페이스 브라우저 디렉토리 응답"""

    current_path: str
    parent_path: str | None
    directories: list[WorkspaceBrowserEntry]
    files: list[WorkspaceBrowserEntry]


# 기본 제외 패턴
DEFAULT_EXCLUDE_PATTERNS = [
    "node_modules",
    "__pycache__",
    ".git",
    ".svn",
    ".hg",
    "dist",
    "build",
    ".venv",
    "venv",
    ".env",
    ".idea",
    ".vscode",
    ".vs",
    "*.pyc",
    "*.pyo",
    "*.egg-info",
    ".DS_Store",
    "Thumbs.db",
]

MAX_SCAN_FILES = 1000


def _resolve_workspace_browser_path(raw_path: str | None) -> Path:
    text = str(raw_path or "").strip()
    if not text:
        try:
            return Path.cwd().resolve(strict=False)
        except Exception:
            return Path.home().resolve(strict=False)

    decoded = unquote(text)
    if decoded.startswith("file://"):
        parsed = urlparse(decoded)
        decoded = parsed.path or ""
        if os.name == "nt" and decoded.startswith("/") and len(decoded) >= 3 and decoded[2] == ":":
            decoded = decoded[1:]

    return Path(decoded).expanduser().resolve(strict=False)


@router.get("/workspace/drives", response_model=list[WorkspaceBrowserEntry])
async def list_workspace_drives(current_user: User = Depends(get_current_active_user)):
    """
    workspace_filter 전용 드라이브/루트 목록.

    주의:
    - file-browser 정책(FILESYSTEM_CONFIG)과 독립적으로 동작한다.
    - workspace_filter 구성(루트/포커스 선택) UX 복원을 위한 경로 탐색 API다.
    """
    _ = current_user
    drives: list[dict[str, Any]] = []

    if os.name == "nt":
        import string
        from ctypes import windll

        bitmask = windll.kernel32.GetLogicalDrives()
        for letter in string.ascii_uppercase:
            if bitmask & 1:
                drive_path = Path(f"{letter}:\\")
                if drive_path.exists():
                    drives.append({"name": f"{letter}:", "path": str(drive_path), "is_dir": True})
            bitmask >>= 1
    else:
        drives.append({"name": "/", "path": "/", "is_dir": True})

    return drives


@router.get("/workspace/list", response_model=WorkspaceDirectoryResponse)
async def list_workspace_directory(path: str | None = None, current_user: User = Depends(get_current_active_user)):
    """
    workspace_filter 전용 디렉토리 브라우징 API.

    핵심 계약:
    - file-browser(커넥터 정책)와 분리된 탐색 경로
    - workspace_filter 루트 선택 UX를 위해 사용자 파일시스템을 직접 탐색
    """
    _ = current_user
    current_path = _resolve_workspace_browser_path(path)

    if not current_path.exists():
        raise HTTPException(status_code=404, detail=f"Path not found: {current_path}")
    if not current_path.is_dir():
        raise HTTPException(status_code=400, detail=f"Not a directory: {current_path}")

    directories: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []

    try:
        with os.scandir(current_path) as iterator:
            for entry in iterator:
                # 기존 브라우저와 동일하게 숨김 항목은 기본 제외
                if entry.name.startswith("."):
                    continue

                try:
                    resolved_entry_path = str(Path(entry.path).resolve(strict=False))
                    is_dir = entry.is_dir(follow_symlinks=False)
                except Exception:
                    continue

                if is_dir:
                    directories.append({"name": entry.name, "path": resolved_entry_path, "is_dir": True})
                else:
                    size: int | None = None
                    try:
                        size = int(entry.stat(follow_symlinks=False).st_size)
                    except Exception:
                        size = None
                    files.append({"name": entry.name, "path": resolved_entry_path, "is_dir": False, "size": size})
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=f"Access denied: {current_path}") from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Failed to scan directory: {exc}") from exc

    directories.sort(key=lambda item: item["name"].lower())
    files.sort(key=lambda item: item["name"].lower())

    parent_path: str | None = None
    try:
        if current_path.parent != current_path:
            parent_path = str(current_path.parent.resolve(strict=False))
    except Exception:
        if current_path.parent != current_path:
            parent_path = str(current_path.parent)

    return WorkspaceDirectoryResponse(
        current_path=str(current_path),
        parent_path=parent_path,
        directories=[WorkspaceBrowserEntry(**item) for item in directories],
        files=[WorkspaceBrowserEntry(**item) for item in files],
    )


@router.post("/workspace/search-files", response_model=FileSearchResponse)
async def search_workspace_files(request: FileSearchRequest, current_user: User = Depends(get_current_active_user)):
    """
    워크스페이스에서 파일명 패턴으로 파일 검색

    패턴 예시:
    - "handler.py" - 정확히 handler.py인 파일
    - "*.config.js" - .config.js로 끝나는 파일
    - "*handler*" - handler가 포함된 파일

    여러 패턴을 동시에 검색할 수 있습니다:
    - ["handler.py", "config.py"]
    - "handler.py, config.py"
    """
    root = Path(request.root_path)

    if not root.exists():
        raise HTTPException(status_code=400, detail=f"경로가 존재하지 않습니다: {request.root_path}")

    if not root.is_dir():
        raise HTTPException(status_code=400, detail=f"디렉토리가 아닙니다: {request.root_path}")

    # 파일명 패턴 파싱
    filenames = request.filenames
    if isinstance(filenames, str):
        filenames = [f.strip() for f in filenames.replace(",", " ").split() if f.strip()]

    if not filenames:
        raise HTTPException(status_code=400, detail="검색할 파일명 패턴이 필요합니다.")

    exclude_patterns = request.exclude_patterns or DEFAULT_EXCLUDE_PATTERNS
    case_sensitive = request.case_sensitive
    max_depth = request.max_depth

    matched_files: list[dict] = []
    file_count = 0

    def should_exclude(name: str) -> bool:
        for pat in exclude_patterns:
            if fnmatch.fnmatch(name, pat):
                return True
        return False

    def matches_any_pattern(filename: str) -> bool:
        for pattern in filenames:
            if case_sensitive:
                if fnmatch.fnmatch(filename, pattern):
                    return True
            else:
                if fnmatch.fnmatch(filename.lower(), pattern.lower()):
                    return True
        return False

    def search_directory(current_path: Path, depth: int):
        nonlocal file_count

        if depth > max_depth or file_count >= MAX_SCAN_FILES:
            return

        try:
            items = list(current_path.iterdir())
        except PermissionError:
            return

        for item in items:
            if should_exclude(item.name):
                continue

            if item.is_dir():
                search_directory(item, depth + 1)
            elif item.is_file():
                if matches_any_pattern(item.name):
                    file_count += 1
                    if file_count > MAX_SCAN_FILES:
                        return

                    rel_path = item.relative_to(root).as_posix()
                    try:
                        size = item.stat().st_size
                    except OSError:
                        size = 0

                    matched_files.append(
                        {
                            "path": rel_path,
                            "absolute_path": str(item),
                            "name": item.name,
                            "size": size,
                            "extension": item.suffix,
                            "parent_dir": str(item.parent.relative_to(root).as_posix()) if item.parent != root else "",
                        }
                    )

    search_directory(root, 0)

    # 결과를 경로 기준으로 정렬
    matched_files.sort(key=lambda x: x["path"])

    return FileSearchResponse(
        success=True,
        root_path=str(root),
        search_patterns=filenames,
        files=[FileMatch(**f) for f in matched_files],
        total_found=len(matched_files),
        truncated=file_count >= MAX_SCAN_FILES,
        message=f"{len(filenames)}개 패턴으로 {len(matched_files)}개 파일 발견",
    )
