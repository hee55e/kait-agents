# 파일명: routers/file_browser.py
"""
파일 브라우저 API - 로컬 파일 시스템 탐색용
브라우저 보안 제한을 우회하여 로컬 파일 경로 선택 가능

보안:
- 인증 필수 (get_current_user)
- 경로 탐색 공격 방지 (허용된 기본 경로 내에서만 접근)
- 심볼릭 링크 접근 제한
"""

import hashlib
import mimetypes
import os
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.env_flags import is_truthy_env_var
from kait_os_main.core.common.events import EventType
from kait_os_main.core.common.state_emitter import emit_to_global_channel
from kait_os_main.db_models.database import get_db
from kait_os_main.db_models.models import User
from kait_os_main.modules.content_processing.parsers import UniversalFileParser
from kait_os_main.services.system.config_provider import load_filesystem_config
from kait_os_main.services.system.authn import get_current_user
from kait_os_main.utils.logger import get_logger
from .file_browser_policy import (
    _build_path_candidates,
    _expand_raw_path_candidates,
    _get_allowed_base_paths,
    _is_path_allowed,
    _is_protected_delete_root,
    _normalize_config_allowed_paths,
    _pick_default_start_path,
    _resolve_allowed_candidate,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/file-browser")

_TEXT_ENCODINGS = ("utf-8", "utf-8-sig", "cp949", "euc-kr")
_LATIN1_FALLBACK_EXTENSIONS = {
    "",
    ".txt",
    ".log",
    ".md",
    ".markdown",
    ".json",
    ".jsonl",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".env",
    ".xml",
    ".svg",
    ".csv",
    ".tsv",
    ".html",
    ".htm",
    ".css",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".py",
    ".java",
    ".c",
    ".cpp",
    ".h",
    ".hpp",
    ".go",
    ".rs",
    ".sh",
    ".bash",
    ".ps1",
    ".sql",
}


def _read_best_effort_text_content(file_path: Path) -> tuple[str, str]:
    """
    Read text content safely.

    Strategy:
    1. For non-text-like files, prefer parser-based extraction first.
    2. Fall back to common text encodings.
    3. Allow latin-1 only for text-like extensions to avoid binary garbage.
    """
    raw_bytes = file_path.read_bytes()
    suffix = file_path.suffix.lower()

    if suffix not in _LATIN1_FALLBACK_EXTENSIONS:
        parsed_text, mime_hint = UniversalFileParser.parse(file_path.name, raw_bytes)
        if mime_hint != "application/octet-stream":
            return parsed_text, "parsed"

    if b"\x00" in raw_bytes:
        raise HTTPException(status_code=400, detail="Unable to read file: Binary file or unsupported encoding")

    for encoding in _TEXT_ENCODINGS:
        try:
            return raw_bytes.decode(encoding), encoding
        except UnicodeDecodeError:
            continue

    if suffix in _LATIN1_FALLBACK_EXTENSIONS:
        return raw_bytes.decode("latin-1"), "latin-1"

    raise HTTPException(status_code=400, detail="Unable to read file: Binary file or unsupported encoding")


def _detect_existing_newline_style(raw_bytes: bytes) -> str | None:
    if b"\r\n" in raw_bytes:
        return "\r\n"
    if b"\n" in raw_bytes:
        return "\n"
    if b"\r" in raw_bytes:
        return "\r"
    return None


def _normalize_content_for_newline_style(content: str, newline: str | None) -> str:
    if newline is None:
        return content
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    return normalized.replace("\n", newline)


def _encode_text_for_write(file_path: Path, content: str) -> tuple[bytes, str]:
    if not file_path.exists() or not file_path.is_file():
        return content.encode("utf-8"), "utf-8"

    raw_bytes = file_path.read_bytes()
    if not raw_bytes:
        return content.encode("utf-8"), "utf-8"

    if b"\x00" in raw_bytes:
        raise HTTPException(status_code=400, detail="Unable to write file: Binary file or unsupported encoding")

    newline = _detect_existing_newline_style(raw_bytes)
    normalized_content = _normalize_content_for_newline_style(content, newline)

    detected_encoding: str | None = None
    for encoding in _TEXT_ENCODINGS:
        try:
            raw_bytes.decode(encoding)
            detected_encoding = encoding
            break
        except UnicodeDecodeError:
            continue

    if detected_encoding is None and file_path.suffix.lower() in _LATIN1_FALLBACK_EXTENSIONS:
        detected_encoding = "latin-1"

    if detected_encoding is None:
        raise HTTPException(status_code=400, detail="Unable to write file: Binary file or unsupported encoding")

    try:
        return normalized_content.encode(detected_encoding), detected_encoding
    except UnicodeEncodeError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Unable to write file using existing encoding '{detected_encoding}'",
        ) from exc


def _allow_legacy_file_browser_policy_fallback() -> bool:
    """Explicit opt-in gate for legacy policy fallback."""
    return is_truthy_env_var("KAIT_ALLOW_LEGACY_FILE_BROWSER_POLICY_FALLBACK", default="false")


def _enforce_file_browser_allowed_paths() -> bool:
    """
    Explicit opt-in gate for file-browser allowlist enforcement.

    Default behavior keeps file-browser aligned with OS-native filesystem permission scope.
    """
    return is_truthy_env_var("KAIT_FILE_BROWSER_ENFORCE_ALLOWED_PATHS", default="false")


async def _get_effective_allowed_base_paths(*, current_user: User, db: AsyncSession) -> tuple[set[Path], bool]:
    """
    Resolve effective file-browser policy from SSOT filesystem config.

    Priority:
    1) OS-native file-browser scope (default, unrestricted)
    2) legacy file-browser defaults/environment (enforcement opt-in)
    3) optional FILESYSTEM_CONFIG coupling (enforcement opt-in)
    """
    if not _enforce_file_browser_allowed_paths():
        return set(), True

    if not is_truthy_env_var("KAIT_FILE_BROWSER_USE_FILESYSTEM_POLICY", default="false"):
        return _get_allowed_base_paths(), False

    user_id = getattr(current_user, "user_id", None) or getattr(current_user, "id", None)
    try:
        fs_config = await load_filesystem_config({"db": db, "user_id": user_id})
        unrestricted = bool(getattr(fs_config, "unrestricted", False))
        if unrestricted:
            return set(), True

        configured_paths = _normalize_config_allowed_paths(list(getattr(fs_config, "allowed_paths", []) or []))
        if configured_paths:
            return configured_paths, False

        if _allow_legacy_file_browser_policy_fallback():
            logger.warning(
                "Filesystem policy enabled but no allowed_paths configured; "
                "legacy fallback enabled by KAIT_ALLOW_LEGACY_FILE_BROWSER_POLICY_FALLBACK",
            )
            return _get_allowed_base_paths(), False
        return set(), False
    except Exception as exc:
        if _allow_legacy_file_browser_policy_fallback():
            logger.warning(
                "Failed to resolve filesystem config for file-browser policy; "
                "legacy fallback enabled by KAIT_ALLOW_LEGACY_FILE_BROWSER_POLICY_FALLBACK: %s",
                exc,
            )
            return _get_allowed_base_paths(), False
        logger.error(
            "Failed to resolve filesystem config for file-browser policy; fail-closed without legacy fallback: %s",
            exc,
        )
        return set(), False


@router.get("/list")
async def list_directory(
    path: str | None = None,
    limit: int | None = None,
    offset: int = 0,
    page: int | None = None,
    page_size: int = 200,
    include_hidden: bool = False,
    sort_by: str = "name",
    sort_order: str = "asc",
    group_directories: bool = True,
    include_size: bool = True,
    include_mtime: bool = False,
    current_user: User = Depends(get_current_user),  # 인증 필수
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    디렉토리 내용 리스트

    Args:
        path: 탐색할 디렉토리 경로 (없으면 홈 디렉토리)
        limit: 페이지네이션 제한 수 (None이면 전체 반환)
        offset: 페이지네이션 시작 오프셋
        page: 페이지 번호 (1-based)
        page_size: 페이지 크기 (page 지정 시 사용)
        include_hidden: 숨김 파일 포함 여부
        sort_by: 정렬 기준 (name|size|modified|none)
        sort_order: 정렬 순서 (asc|desc)
        group_directories: 디렉토리 우선 정렬 여부
        include_size: 파일 크기 포함 여부
        include_mtime: 수정 시간 포함 여부

    Returns:
        현재 경로, 상위 경로, 디렉토리 목록, 파일 목록

    보안:
        - 인증된 사용자만 접근 가능
        - 허용된 기본 경로 내에서만 탐색 가능
        - 경로 탐색 공격 (../) 차단
    """
    try:
        # 허용된 경로 목록 로드
        allowed_bases, unrestricted = await _get_effective_allowed_base_paths(current_user=current_user, db=db)

        requested_path = str(path or "").strip()

        # 기본 경로는 정책(allowed_bases/unrestricted)과 정합된 경로를 사용한다.
        if not requested_path:
            default_start_path = _pick_default_start_path(allowed_bases, unrestricted=unrestricted)
            if default_start_path is None:
                raise HTTPException(status_code=403, detail="Access denied: No allowed directories configured")
            requested_path = str(default_start_path)

        current_path, exists = _resolve_allowed_candidate(
            requested_path,
            allowed_bases,
            require_existing=True,
            unrestricted=unrestricted,
        )

        # 보안: 경로 탐색 공격 방지
        if current_path is None:
            logger.warning(f"[Security] Path traversal attempt blocked: {requested_path} (user: {current_user.email})")
            raise HTTPException(status_code=403, detail="Access denied: Path is outside allowed directories")

        # 경로 존재 확인
        if not exists:
            raise HTTPException(status_code=404, detail=f"Path not found: {requested_path}")

        # 디렉토리가 아닌 경우
        if not current_path.is_dir():
            raise HTTPException(status_code=400, detail=f"Not a directory: {requested_path}")

        # 파라미터 정규화
        try:
            offset = int(offset)
        except Exception:
            offset = 0
        offset = max(0, offset)

        try:
            if limit is not None:
                limit = int(limit)
        except Exception:
            limit = None
        if limit is not None and limit < 0:
            limit = None

        try:
            page_size = int(page_size)
        except Exception:
            page_size = 200
        MAX_PAGE_SIZE = 2000
        page_size = max(1, min(page_size, MAX_PAGE_SIZE))

        if page is not None:
            try:
                page = int(page)
            except Exception:
                page = 1
            page = max(1, page)
            limit = page_size
            offset = (page - 1) * page_size

        sort_by = (sort_by or "name").lower()
        if sort_by not in {"name", "size", "modified", "none"}:
            sort_by = "name"

        sort_order = (sort_order or "asc").lower()
        if sort_order not in {"asc", "desc"}:
            sort_order = "asc"

        # 정렬에 필요한 메타데이터는 자동 포함
        if sort_by == "size":
            include_size = True
        if sort_by == "modified":
            include_mtime = True

        # 디렉토리 내용 읽기
        entries: list[dict] = []

        try:
            with os.scandir(current_path) as it:
                for entry in it:
                    if not include_hidden and entry.name.startswith("."):
                        continue
                    try:
                        is_dir = entry.is_dir()
                        is_file = entry.is_file()
                        item_info: dict[str, object] = {
                            "name": entry.name,
                            "path": entry.path,
                            "is_dir": is_dir,
                            "is_file": is_file,
                        }

                        stat_result = None
                        if include_size or include_mtime:
                            try:
                                stat_result = entry.stat()
                            except (OSError, PermissionError) as e:
                                logger.debug(f"Cannot stat {entry.path}: {e}")

                        if include_size and is_file:
                            item_info["size"] = stat_result.st_size if stat_result else 0
                        if include_mtime:
                            if stat_result:
                                item_info["modified"] = datetime.fromtimestamp(stat_result.st_mtime).isoformat()
                                item_info["_mtime"] = stat_result.st_mtime
                            else:
                                item_info["_mtime"] = 0

                        entries.append(item_info)
                    except Exception as e:
                        # 접근 권한 없는 항목 무시
                        logger.debug(f"Cannot access {entry.path}: {e}")
                        continue
        except PermissionError:
            logger.warning(f"Permission denied for directory: {current_path}")

        # 정렬
        reverse = sort_order == "desc"

        def sort_value(entry: dict[str, object]) -> object:
            if sort_by == "size":
                return entry.get("size", 0)
            if sort_by == "modified":
                return entry.get("_mtime", 0)
            return str(entry.get("name", "")).lower()

        if sort_by != "none":
            if group_directories:
                dirs = [e for e in entries if e.get("is_dir")]
                files = [e for e in entries if not e.get("is_dir")]
                entries_sorted = sorted(dirs, key=sort_value, reverse=reverse) + sorted(
                    files, key=sort_value, reverse=reverse
                )
            else:
                entries_sorted = sorted(entries, key=sort_value, reverse=reverse)
        else:
            if group_directories:
                dirs = [e for e in entries if e.get("is_dir")]
                files = [e for e in entries if not e.get("is_dir")]
                entries_sorted = dirs + files
            else:
                entries_sorted = entries

        # 내부 정렬용 필드 제거
        for entry in entries_sorted:
            entry.pop("_mtime", None)

        # 상위 디렉토리
        parent_path = None
        if current_path.parent != current_path:
            parent_path = str(current_path.parent)

        total_items = len(entries_sorted)
        if limit is not None:
            items_page = entries_sorted[offset : offset + limit]
            has_more = (offset + limit) < total_items
        else:
            items_page = entries_sorted
            has_more = False

        directories = [e for e in items_page if e.get("is_dir")]
        files = [e for e in items_page if not e.get("is_dir")]

        response = {
            "current_path": str(current_path),
            "parent_path": parent_path,
            "directories": directories,
            "files": files,
            "items": items_page,
            "total_items": total_items,
            "returned_count": len(items_page),
        }

        if limit is not None:
            response["pagination"] = {
                "offset": offset,
                "limit": limit,
                "has_more": has_more,
                "page": (offset // limit) + 1 if limit else 1,
                "total_pages": (total_items + limit - 1) // limit if limit else 1,
            }

        return response

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error listing directory: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/drives")
async def list_drives(
    current_user: User = Depends(get_current_user),  # 인증 필수
) -> list[dict]:
    """
    Windows 드라이브 목록 반환 (Windows only)

    보안: 인증된 사용자만 접근 가능
    """
    logger.info(f"[/drives] Request from user: {current_user.email}")
    drives = []

    try:
        if os.name == "nt":
            import string
            from ctypes import windll

            bitmask = windll.kernel32.GetLogicalDrives()
            for letter in string.ascii_uppercase:
                if bitmask & 1:
                    drive_path = f"{letter}:\\"
                    if Path(drive_path).exists():
                        drives.append({"name": f"{letter}:", "path": drive_path, "is_dir": True})
                bitmask >>= 1
        else:
            # Unix/Linux - 루트 반환
            drives.append({"name": "/", "path": "/", "is_dir": True})

        logger.info(f"[/drives] Returning {len(drives)} drives: {[d['name'] for d in drives]}")
    except Exception as e:
        logger.error(f"[/drives] Error listing drives: {e}")
        raise HTTPException(status_code=500, detail=str(e))

    return drives


@router.get("/recent")
async def get_recent_paths(
    current_user: User = Depends(get_current_user),  # 인증 필수
) -> list[str]:
    """
    Get recently accessed paths (placeholder - requires user session storage)

    Future implementation: Store in user_executor_config.custom_settings['recent_paths']
    """
    # Not implemented - requires persistent user session state
    return []


@router.post("/validate")
async def validate_path(
    path: str,
    current_user: User = Depends(get_current_user),  # 인증 필수
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    경로 유효성 검사

    보안:
        - 인증된 사용자만 접근 가능
        - 허용된 경로 내에서만 검증
    """
    try:
        allowed_bases, unrestricted = await _get_effective_allowed_base_paths(current_user=current_user, db=db)
        p = Path(path).resolve()

        # 보안: 허용된 경로 내에 있는지 확인
        is_allowed = _is_path_allowed(p, allowed_bases, unrestricted=unrestricted)

        if not is_allowed:
            return {
                "valid": False,
                "is_dir": False,
                "is_file": False,
                "absolute_path": str(p),
                "error": "Path is outside allowed directories",
            }

        return {
            "valid": p.exists(),
            "is_dir": p.is_dir() if p.exists() else False,
            "is_file": p.is_file() if p.exists() else False,
            "absolute_path": str(p),
            "is_allowed": True,
        }
    except Exception as e:
        return {"valid": False, "error": str(e)}


_OFFICE_PREVIEW_EXTENSIONS = {
    ".doc",
    ".docx",
    ".docm",
    ".dot",
    ".dotx",
    ".dotm",
    ".xls",
    ".xlsx",
    ".xlsm",
    ".xlsb",
    ".xlt",
    ".xltx",
    ".xltm",
    ".ppt",
    ".pptx",
    ".pptm",
    ".pps",
    ".ppsx",
    ".ppsm",
    ".pot",
    ".potx",
    ".potm",
    ".rtf",
    ".odt",
    ".ott",
    ".ods",
    ".ots",
    ".odp",
    ".otp",
    ".hwp",
    ".hwpx",
}
_OFFICE_MIME_TYPES = {
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".docm": "application/vnd.ms-word.document.macroEnabled.12",
    ".dot": "application/msword",
    ".dotx": "application/vnd.openxmlformats-officedocument.wordprocessingml.template",
    ".dotm": "application/vnd.ms-word.template.macroEnabled.12",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xlsm": "application/vnd.ms-excel.sheet.macroEnabled.12",
    ".xlsb": "application/vnd.ms-excel.sheet.binary.macroEnabled.12",
    ".xlt": "application/vnd.ms-excel",
    ".xltx": "application/vnd.openxmlformats-officedocument.spreadsheetml.template",
    ".xltm": "application/vnd.ms-excel.template.macroEnabled.12",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".pptm": "application/vnd.ms-powerpoint.presentation.macroEnabled.12",
    ".pps": "application/vnd.ms-powerpoint",
    ".ppsx": "application/vnd.openxmlformats-officedocument.presentationml.slideshow",
    ".ppsm": "application/vnd.ms-powerpoint.slideshow.macroEnabled.12",
    ".pot": "application/vnd.ms-powerpoint",
    ".potx": "application/vnd.openxmlformats-officedocument.presentationml.template",
    ".potm": "application/vnd.ms-powerpoint.template.macroEnabled.12",
    ".rtf": "application/rtf",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".ott": "application/vnd.oasis.opendocument.text-template",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".ots": "application/vnd.oasis.opendocument.spreadsheet-template",
    ".odp": "application/vnd.oasis.opendocument.presentation",
    ".otp": "application/vnd.oasis.opendocument.presentation-template",
    ".hwp": "application/x-hwp",
    ".hwpx": "application/vnd.hancom.hwpx",
}
_PREVIEW_PDF_CACHE_VERSION = "office-pdf-v2"


def _is_office_preview_file(file_path: Path) -> bool:
    return file_path.suffix.lower() in _OFFICE_PREVIEW_EXTENSIONS


def _file_browser_preview_cache_dir() -> Path:
    configured = os.getenv("KAIT_FILE_BROWSER_PREVIEW_CACHE_DIR")
    cache_dir = Path(configured).expanduser() if configured else Path(tempfile.gettempdir()) / "kait_file_browser_previews"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def _preview_cache_key(file_path: Path) -> str:
    stat_result = file_path.stat()
    normalized_path = str(file_path.resolve())
    if os.name == "nt":
        normalized_path = normalized_path.lower()
    payload = f"{_PREVIEW_PDF_CACHE_VERSION}|{normalized_path}|{stat_result.st_mtime_ns}|{stat_result.st_size}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _find_soffice_executable() -> str | None:
    configured = os.getenv("KAIT_SOFFICE_PATH") or os.getenv("LIBREOFFICE_PATH")
    if configured:
        configured_path = Path(configured).expanduser()
        if configured_path.exists():
            return str(configured_path)
        found_configured = shutil.which(configured)
        if found_configured:
            return found_configured

    for candidate in ("soffice", "libreoffice"):
        found = shutil.which(candidate)
        if found:
            return found

    if os.name == "nt":
        for candidate_path in (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "LibreOffice" / "program" / "soffice.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "LibreOffice" / "program" / "soffice.exe",
        ):
            if candidate_path.exists():
                return str(candidate_path)

    return None


def _convert_office_document_to_pdf_with_soffice(file_path: Path, soffice_executable: str, output_path: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="kait_soffice_profile_") as profile_dir, tempfile.TemporaryDirectory(
        prefix="kait_office_preview_"
    ) as convert_dir:
        profile_uri = Path(profile_dir).resolve().as_uri()
        cmd = [
            soffice_executable,
            f"-env:UserInstallation={profile_uri}",
            "--headless",
            "--nologo",
            "--nofirststartwizard",
            "--nodefault",
            "--nolockcheck",
            "--convert-to",
            "pdf",
            "--outdir",
            convert_dir,
            str(file_path),
        ]
        completed = subprocess.run(cmd, capture_output=True, text=True, timeout=90, check=False)
        if completed.returncode != 0:
            stderr = (completed.stderr or completed.stdout or "LibreOffice conversion failed").strip()
            raise HTTPException(status_code=422, detail=f"Office document preview conversion failed: {stderr[:500]}")

        converted_dir = Path(convert_dir)
        expected_pdf = converted_dir / f"{file_path.stem}.pdf"
        converted_pdf = expected_pdf if expected_pdf.exists() else next(converted_dir.glob("*.pdf"), None)
        if converted_pdf is None or not converted_pdf.exists():
            stdout = (completed.stdout or completed.stderr or "No PDF output was produced").strip()
            raise HTTPException(status_code=422, detail=f"Office document preview conversion produced no PDF: {stdout[:500]}")

        temp_output = output_path.with_suffix(output_path.suffix + ".tmp")
        shutil.copyfile(converted_pdf, temp_output)
        temp_output.replace(output_path)


def _convert_office_document_to_pdf(file_path: Path) -> Path:
    if not _is_office_preview_file(file_path):
        raise HTTPException(status_code=415, detail="Only Office document preview conversion is supported")

    cache_dir = _file_browser_preview_cache_dir()
    cache_path = cache_dir / f"{_preview_cache_key(file_path)}.pdf"
    if cache_path.exists() and cache_path.stat().st_size > 0:
        return cache_path

    soffice_executable = _find_soffice_executable()
    if not soffice_executable:
        raise HTTPException(
            status_code=501,
            detail=(
                "Office document preview conversion requires LibreOffice/soffice on the backend host. "
                "Install LibreOffice or set KAIT_SOFFICE_PATH, then refresh the preview. "
                "HWP/HWPX support is converter-dependent; unsupported filters fail honestly instead of showing a fake preview."
            ),
        )

    _convert_office_document_to_pdf_with_soffice(file_path, soffice_executable, cache_path)
    return cache_path



@router.get("/raw")
async def read_file_raw(
    path: str,
    current_user: User = Depends(get_current_user),  # 인증 필수
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    """
    Serve raw file bytes for authenticated local preview surfaces.

    This intentionally reuses the file-browser path policy instead of creating
    a separate chat-link file access path. Text extraction remains owned by
    /content; binary viewport preview uses this route.
    """
    MAX_FILE_SIZE = 100 * 1024 * 1024  # 100MB

    try:
        allowed_bases, unrestricted = await _get_effective_allowed_base_paths(current_user=current_user, db=db)
        file_path, exists = _resolve_allowed_candidate(
            path,
            allowed_bases,
            require_existing=True,
            unrestricted=unrestricted,
        )
        if file_path is None:
            logger.warning(f"[Security] Raw file access attempt blocked: {path} (user: {current_user.email})")
            raise HTTPException(status_code=403, detail="Access denied: Path is outside allowed directories")

        if not exists:
            raise HTTPException(status_code=404, detail=f"File not found: {path}")

        if not file_path.is_file():
            raise HTTPException(status_code=400, detail=f"Not a file: {path}")

        file_size = file_path.stat().st_size
        if file_size > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=413, detail=f"File too large: {file_size} bytes (max: {MAX_FILE_SIZE} bytes)"
            )

        media_type, _ = mimetypes.guess_type(str(file_path))
        suffix = file_path.suffix.lower()
        if suffix in _OFFICE_MIME_TYPES:
            media_type = _OFFICE_MIME_TYPES[suffix]

        return FileResponse(
            path=file_path,
            filename=file_path.name,
            media_type=media_type or "application/octet-stream",
            content_disposition_type="inline",
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error serving raw file: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/preview/pdf")
async def read_file_preview_pdf(
    path: str,
    current_user: User = Depends(get_current_user),  # 인증 필수
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    """
    Convert a local office document to a PDF preview artifact.

    The preview route deliberately keeps file access under the file-browser
    policy and uses a real office renderer when available. It must not fall
    back to pretending that partial XML parsing is equivalent to a real
    document render. DOC/DOCX, XLS/XLSX, PPT/PPTX, templates, macro-enabled office files, ODF, RTF, HWP, and HWPX
    enter the same contract; actual fidelity remains converter/filter-dependent.
    """
    MAX_FILE_SIZE = 100 * 1024 * 1024  # 100MB

    try:
        allowed_bases, unrestricted = await _get_effective_allowed_base_paths(current_user=current_user, db=db)
        file_path, exists = _resolve_allowed_candidate(
            path,
            allowed_bases,
            require_existing=True,
            unrestricted=unrestricted,
        )
        if file_path is None:
            logger.warning(f"[Security] Preview PDF access attempt blocked: {path} (user: {current_user.email})")
            raise HTTPException(status_code=403, detail="Access denied: Path is outside allowed directories")

        if not exists:
            raise HTTPException(status_code=404, detail=f"File not found: {path}")

        if not file_path.is_file():
            raise HTTPException(status_code=400, detail=f"Not a file: {path}")

        if not _is_office_preview_file(file_path):
            raise HTTPException(status_code=415, detail="Only Office document preview conversion is supported")

        file_size = file_path.stat().st_size
        if file_size > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=413, detail=f"File too large: {file_size} bytes (max: {MAX_FILE_SIZE} bytes)"
            )

        pdf_path = _convert_office_document_to_pdf(file_path)
        return FileResponse(
            path=pdf_path,
            filename=f"{file_path.stem}.pdf",
            media_type="application/pdf",
            content_disposition_type="inline",
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error serving office document preview PDF: {e}")
        raise HTTPException(status_code=500, detail=str(e))



@router.get("/content")
async def read_file_content(
    path: str,
    current_user: User = Depends(get_current_user),  # 인증 필수
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    파일 내용 읽기

    Args:
        path: 읽을 파일 경로

    Returns:
        content: 파일 내용 (텍스트)
        path: 파일 경로
        size: 파일 크기
        encoding: 사용된 인코딩

    보안:
        - 인증된 사용자만 접근 가능
        - 허용된 경로 내에서만 접근 가능
        - 최대 파일 크기 제한 (10MB)
    """
    MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB

    try:
        allowed_bases, unrestricted = await _get_effective_allowed_base_paths(current_user=current_user, db=db)
        file_path, exists = _resolve_allowed_candidate(
            path,
            allowed_bases,
            require_existing=True,
            unrestricted=unrestricted,
        )
        if file_path is None:
            logger.warning(f"[Security] File access attempt blocked: {path} (user: {current_user.email})")
            raise HTTPException(status_code=403, detail="Access denied: Path is outside allowed directories")

        if not exists:
            raise HTTPException(status_code=404, detail=f"File not found: {path}")

        # 디렉토리가 아닌 파일인지 확인
        if not file_path.is_file():
            raise HTTPException(status_code=400, detail=f"Not a file: {path}")

        # 파일 크기 확인
        file_size = file_path.stat().st_size
        if file_size > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=413, detail=f"File too large: {file_size} bytes (max: {MAX_FILE_SIZE} bytes)"
            )

        content, encoding_used = _read_best_effort_text_content(file_path)

        return {"content": content, "path": str(file_path), "size": file_size, "encoding": encoding_used}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error reading file: {e}")
        raise HTTPException(status_code=500, detail=str(e))


class WriteFileRequest(BaseModel):
    path: str
    content: str


@router.post("/write")
async def write_file_content(
    request: WriteFileRequest,
    current_user: User = Depends(get_current_user),  # 인증 필수
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    파일 내용 쓰기

    Args:
        request: path와 content를 포함하는 요청 본문

    Returns:
        success: 성공 여부
        path: 파일 경로
        size: 저장된 파일 크기

    보안:
        - 인증된 사용자만 접근 가능
        - 허용된 경로 내에서만 쓰기 가능
        - 최대 파일 크기 제한 (10MB)
    """
    MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB
    path = request.path
    content = request.content

    try:
        allowed_bases, unrestricted = await _get_effective_allowed_base_paths(current_user=current_user, db=db)
        file_path, _ = _resolve_allowed_candidate(
            path,
            allowed_bases,
            require_existing=False,
            unrestricted=unrestricted,
        )
        if file_path is None:
            logger.warning(f"[Security] File write attempt blocked: {path} (user: {current_user.email})")
            raise HTTPException(status_code=403, detail="Access denied: Path is outside allowed directories")

        # 내용 크기 확인
        content_size = len(content.encode("utf-8"))
        if content_size > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=413, detail=f"Content too large: {content_size} bytes (max: {MAX_FILE_SIZE} bytes)"
            )

        # 부모 디렉토리 존재 확인
        parent_dir = file_path.parent
        if not parent_dir.exists():
            raise HTTPException(status_code=400, detail=f"Parent directory does not exist: {parent_dir}")

        is_new_file = not file_path.exists()

        encoded_content, encoding_used = _encode_text_for_write(file_path, content)

        # 파일 쓰기
        file_path.write_bytes(encoded_content)

        file_size = file_path.stat().st_size
        logger.info(
            f"File written: {file_path} ({file_size} bytes, encoding={encoding_used}) by {current_user.email}"
        )

        # Organic Sync: 파일 이벤트 발송
        try:
            await emit_to_global_channel(
                user_id=str(current_user.user_id),
                event_type=EventType.FILE_CREATED if is_new_file else EventType.FILE_UPDATED,
                data={"path": str(file_path), "size": file_size, "name": file_path.name},
            )
        except Exception as e:
            logger.warning(f"[OrganicSync] Failed to emit file event: {e}")

        return {"success": True, "path": str(file_path), "size": file_size}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error writing file: {e}")
        raise HTTPException(status_code=500, detail=str(e))


class CreateItemRequest(BaseModel):
    path: str
    name: str


@router.post("/create-file")
async def create_file(
    request: CreateItemRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    새 파일 생성

    Args:
        request: path (부모 디렉토리)와 name (파일명)

    Returns:
        success: 성공 여부
        path: 생성된 파일 경로
    """
    try:
        allowed_bases, unrestricted = await _get_effective_allowed_base_paths(current_user=current_user, db=db)
        parent_path = Path(request.path).resolve()
        file_path = parent_path / request.name

        # 보안: 허용된 경로 내에 있는지 확인
        if not _is_path_allowed(file_path, allowed_bases, unrestricted=unrestricted):
            raise HTTPException(status_code=403, detail="Access denied: Path is outside allowed directories")

        # 부모 디렉토리 존재 확인
        if not parent_path.exists() or not parent_path.is_dir():
            raise HTTPException(status_code=400, detail=f"Parent directory does not exist: {parent_path}")

        # 파일 이미 존재하는지 확인
        if file_path.exists():
            raise HTTPException(status_code=409, detail=f"File already exists: {file_path}")

        # 빈 파일 생성
        file_path.touch()
        logger.info(f"File created: {file_path} by {current_user.email}")

        # Organic Sync: 파일 생성 이벤트 발송
        try:
            await emit_to_global_channel(
                user_id=str(current_user.user_id),
                event_type=EventType.FILE_CREATED,
                data={"path": str(file_path), "size": 0, "name": file_path.name},
            )
        except Exception as e:
            logger.warning(f"[OrganicSync] Failed to emit file created event: {e}")

        return {"success": True, "path": str(file_path), "name": request.name}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating file: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/create-folder")
async def create_folder(
    request: CreateItemRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    새 폴더 생성

    Args:
        request: path (부모 디렉토리)와 name (폴더명)

    Returns:
        success: 성공 여부
        path: 생성된 폴더 경로
    """
    try:
        allowed_bases, unrestricted = await _get_effective_allowed_base_paths(current_user=current_user, db=db)
        parent_path = Path(request.path).resolve()
        folder_path = parent_path / request.name

        # 보안: 허용된 경로 내에 있는지 확인
        if not _is_path_allowed(folder_path, allowed_bases, unrestricted=unrestricted):
            raise HTTPException(status_code=403, detail="Access denied: Path is outside allowed directories")

        # 부모 디렉토리 존재 확인
        if not parent_path.exists() or not parent_path.is_dir():
            raise HTTPException(status_code=400, detail=f"Parent directory does not exist: {parent_path}")

        # 폴더 이미 존재하는지 확인
        if folder_path.exists():
            raise HTTPException(status_code=409, detail=f"Folder already exists: {folder_path}")

        # 폴더 생성
        folder_path.mkdir()
        logger.info(f"Folder created: {folder_path} by {current_user.email}")

        # Organic Sync: 폴더 생성 이벤트 발송
        try:
            await emit_to_global_channel(
                user_id=str(current_user.user_id),
                event_type=EventType.DIRECTORY_CREATED,
                data={"path": str(folder_path), "name": folder_path.name},
            )
        except Exception as e:
            logger.warning(f"[OrganicSync] Failed to emit folder created event: {e}")

        return {"success": True, "path": str(folder_path), "name": request.name}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating folder: {e}")
        raise HTTPException(status_code=500, detail=str(e))


class DeleteItemRequest(BaseModel):
    path: str


@router.post("/delete")
async def delete_item(
    request: DeleteItemRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    파일 또는 폴더 삭제

    Args:
        request: path (삭제할 파일/폴더 경로)

    Returns:
        success: 성공 여부
    """

    try:
        allowed_bases, unrestricted = await _get_effective_allowed_base_paths(current_user=current_user, db=db)
        item_path = Path(request.path).resolve()

        # 보안: 허용된 경로 내에 있는지 확인
        if not _is_path_allowed(item_path, allowed_bases, unrestricted=unrestricted):
            raise HTTPException(status_code=403, detail="Access denied: Path is outside allowed directories")

        # 드라이브 루트 삭제 방지
        if _is_protected_delete_root(item_path, allowed_bases, unrestricted=unrestricted):
            raise HTTPException(status_code=403, detail="Cannot delete root directory")

        # 존재 확인
        if not item_path.exists():
            raise HTTPException(status_code=404, detail=f"Item not found: {item_path}")

        # 삭제
        if item_path.is_dir():
            shutil.rmtree(item_path)
            logger.info(f"Folder deleted: {item_path} by {current_user.email}")

            # Organic Sync: 폴더 삭제 이벤트
            try:
                await emit_to_global_channel(
                    user_id=str(current_user.user_id),
                    event_type=EventType.DIRECTORY_DELETED,
                    data={"path": str(item_path)},
                )
            except Exception as e:
                logger.warning(f"[OrganicSync] Failed to emit folder deleted event: {e}")
        else:
            item_path.unlink()
            logger.info(f"File deleted: {item_path} by {current_user.email}")

            # Organic Sync: 파일 삭제 이벤트
            try:
                await emit_to_global_channel(
                    user_id=str(current_user.user_id), event_type=EventType.FILE_DELETED, data={"path": str(item_path)}
                )
            except Exception as e:
                logger.warning(f"[OrganicSync] Failed to emit file deleted event: {e}")

        return {"success": True, "path": str(item_path)}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting item: {e}")
        raise HTTPException(status_code=500, detail=str(e))


class RenameItemRequest(BaseModel):
    path: str
    new_name: str


@router.post("/rename")
async def rename_item(
    request: RenameItemRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    파일 또는 폴더 이름 변경

    Args:
        request: path (원본 경로)와 new_name (새 이름)

    Returns:
        success: 성공 여부
        new_path: 변경된 경로
    """
    try:
        allowed_bases, unrestricted = await _get_effective_allowed_base_paths(current_user=current_user, db=db)
        old_path = Path(request.path).resolve()
        new_path = old_path.parent / request.new_name

        # 보안: 허용된 경로 내에 있는지 확인
        if not _is_path_allowed(old_path, allowed_bases, unrestricted=unrestricted):
            raise HTTPException(status_code=403, detail="Access denied: Path is outside allowed directories")

        if not _is_path_allowed(new_path, allowed_bases, unrestricted=unrestricted):
            raise HTTPException(status_code=403, detail="Access denied: New path is outside allowed directories")

        # 원본 존재 확인
        if not old_path.exists():
            raise HTTPException(status_code=404, detail=f"Item not found: {old_path}")

        # 대상 이미 존재하는지 확인
        if new_path.exists():
            raise HTTPException(status_code=409, detail=f"Item already exists: {new_path}")

        # 이름 변경
        is_dir = old_path.is_dir()
        old_path.rename(new_path)
        logger.info(f"Renamed: {old_path} -> {new_path} by {current_user.email}")

        # Organic Sync: 삭제 후 생성 이벤트 (이동)
        try:
            # 1. 삭제 이벤트
            await emit_to_global_channel(
                user_id=str(current_user.user_id),
                event_type=EventType.DIRECTORY_DELETED if is_dir else EventType.FILE_DELETED,
                data={"path": str(old_path), "moved_to": str(new_path)},
            )
            # 2. 생성 이벤트
            await emit_to_global_channel(
                user_id=str(current_user.user_id),
                event_type=EventType.DIRECTORY_CREATED if is_dir else EventType.FILE_CREATED,
                data={"path": str(new_path), "moved_from": str(old_path)},
            )
        except Exception as e:
            logger.warning(f"[OrganicSync] Failed to emit rename events: {e}")

        return {"success": True, "old_path": str(old_path), "new_path": str(new_path), "new_name": request.new_name}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error renaming item: {e}")
        raise HTTPException(status_code=500, detail=str(e))


class CopyMoveRequest(BaseModel):
    source_path: str
    dest_path: str
    is_move: bool = False


@router.post("/copy-move")
async def copy_or_move_item(
    request: CopyMoveRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    파일 또는 폴더 복사/이동

    Args:
        request: source_path, dest_path (대상 디렉토리), is_move (이동 여부)

    Returns:
        success: 성공 여부
        new_path: 새 경로
    """

    try:
        allowed_bases, unrestricted = await _get_effective_allowed_base_paths(current_user=current_user, db=db)
        source_path = Path(request.source_path).resolve()
        dest_dir = Path(request.dest_path).resolve()
        new_path = dest_dir / source_path.name

        # 보안: 허용된 경로 내에 있는지 확인
        if not _is_path_allowed(source_path, allowed_bases, unrestricted=unrestricted):
            raise HTTPException(status_code=403, detail="Access denied: Source path is outside allowed directories")

        if not _is_path_allowed(new_path, allowed_bases, unrestricted=unrestricted):
            raise HTTPException(
                status_code=403, detail="Access denied: Destination path is outside allowed directories"
            )

        # 원본 존재 확인
        if not source_path.exists():
            raise HTTPException(status_code=404, detail=f"Source not found: {source_path}")

        # 대상 디렉토리 존재 확인
        if not dest_dir.exists() or not dest_dir.is_dir():
            raise HTTPException(status_code=400, detail=f"Destination directory does not exist: {dest_dir}")

        # 이미 존재하는 경우 이름에 숫자 추가
        counter = 1
        original_name = source_path.stem
        suffix = source_path.suffix
        while new_path.exists():
            new_name = f"{original_name} ({counter}){suffix}"
            new_path = dest_dir / new_name
            counter += 1

        # 복사 또는 이동
        is_dir = source_path.is_dir()

        if request.is_move:
            shutil.move(str(source_path), str(new_path))
            action = "Moved"

            # Organic Sync: 이동 (삭제 + 생성)
            try:
                await emit_to_global_channel(
                    user_id=str(current_user.user_id),
                    event_type=EventType.DIRECTORY_DELETED if is_dir else EventType.FILE_DELETED,
                    data={"path": str(source_path), "moved_to": str(new_path)},
                )
                await emit_to_global_channel(
                    user_id=str(current_user.user_id),
                    event_type=EventType.DIRECTORY_CREATED if is_dir else EventType.FILE_CREATED,
                    data={"path": str(new_path), "moved_from": str(source_path)},
                )
            except Exception as e:
                logger.warning(f"[OrganicSync] Failed to emit move events: {e}")

        else:
            if is_dir:
                shutil.copytree(source_path, new_path)
            else:
                shutil.copy2(source_path, new_path)
            action = "Copied"

            # Organic Sync: 복사 (생성)
            try:
                await emit_to_global_channel(
                    user_id=str(current_user.user_id),
                    event_type=EventType.DIRECTORY_CREATED if is_dir else EventType.FILE_CREATED,
                    data={"path": str(new_path), "copied_from": str(source_path)},
                )
            except Exception as e:
                logger.warning(f"[OrganicSync] Failed to emit copy events: {e}")

        logger.info(f"{action}: {source_path} -> {new_path} by {current_user.email}")

        return {
            "success": True,
            "source_path": str(source_path),
            "new_path": str(new_path),
            "action": "move" if request.is_move else "copy",
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error copying/moving item: {e}")
        raise HTTPException(status_code=500, detail=str(e))
