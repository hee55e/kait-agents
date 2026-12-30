# 파일명: services/conversation/attachment_handler.py
# 첨부파일 처리 모듈 - UniversalContentHandler 기반

import asyncio
import base64
import logging
import os
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from kait_os_main.core.common.attachment_parsing_policy import (
    apply_attachment_text_limit,
    extract_url_hint_from_base64,
    extract_url_hint_from_text,
    is_url_hint_candidate,
    should_parse_attachment,
)
from kait_os_main.core.common.media_probe import probe_and_record_media_duration
from kait_os_main.core.config import Config
from kait_os_main.core.runtime.service_ports import get_universal_content_handler_class

from ..utils import get_attachment_content, get_attachment_mime_type

# UniversalFileParser import for parsing
try:
    from kait_os_main.modules.content_processing.parsers import UniversalFileParser

    PARSER_AVAILABLE = True
except ImportError:
    PARSER_AVAILABLE = False
    logger = logging.getLogger(__name__)
    logger.warning("UniversalFileParser not available - document parsing disabled")

logger = logging.getLogger(__name__)

_FILES_URL_PREFIX = "/files/"
_PREUPLOAD_DIR_NAME = "_preupload"
_SESSION_PREUPLOAD_TTL_SECONDS = 6 * 60 * 60
_USER_PREUPLOAD_TTL_SECONDS = 24 * 60 * 60


def _resolve_files_root() -> Path:
    return Path(Config.FILES_DIR).resolve()


def _file_path_to_runtime_url(file_path: Path) -> str | None:
    files_root = _resolve_files_root()
    try:
        relative_path = file_path.resolve().relative_to(files_root)
    except ValueError:
        return None
    runtime_relative_path = str(relative_path).replace("\\", "/")
    return f"{_FILES_URL_PREFIX}{runtime_relative_path}"


def _runtime_url_to_file_path(url: str) -> Path | None:
    normalized = str(url or "").strip()
    if not normalized.startswith(_FILES_URL_PREFIX):
        return None

    relative = normalized[len(_FILES_URL_PREFIX) :].lstrip("/").replace("\\", "/")
    parts = [part for part in relative.split("/") if part]
    if not parts or "." in parts or ".." in parts:
        return None

    files_root = _resolve_files_root()
    candidate = (files_root / Path(*parts)).resolve()
    try:
        candidate.relative_to(files_root)
    except ValueError:
        return None
    return candidate


class OwnedAttachmentTooLargeError(Exception):
    """An authorized, readable attachment exceeded the caller's byte budget."""

    def __init__(self, byte_size: int) -> None:
        super().__init__("Attachment exceeds the read limit.")
        self.byte_size = byte_size


def read_owned_attachment(
    url: str, *, user_id: object, max_bytes: int, report_oversize: bool = False
) -> bytes | None:
    """Read one managed user upload, including the short-lived preupload shape.

    The caller selects the media type and byte budget. No network, shared
    directory, arbitrary file path or link outside the admitted upload slot.
    Only opt-in callers receive OwnedAttachmentTooLargeError instead of None.
    """
    try:
        owner = str(uuid.UUID(str(user_id)))
    except ValueError:
        return None
    prefix = f"/files/attachments/{owner}/"
    if not url.startswith(prefix) or max_bytes <= 0 or any(c in url for c in "\\:?#%\x00"):
        return None
    parts = url[len(prefix):].split("/")
    if len(parts) != 1 and not (len(parts) == 2 and parts[0] == _PREUPLOAD_DIR_NAME):
        return None
    if parts[-1] in ("", ".", "..") or parts[-1].endswith((".", " ")):
        return None
    try:
        root = Path(Config.ATTACHMENTS_DIR).resolve()
        path = root.joinpath(owner, *parts)
        if path.resolve(strict=True) != path or not path.is_file():
            return None
        with path.open("rb") as stream:
            # Never report the size of a file we could not open for reading.
            opened = os.fstat(stream.fileno())
            if not os.path.samestat(opened, path.stat()) or opened.st_size <= 0:
                return None
            size = opened.st_size
            if size > max_bytes:
                if report_oversize:
                    raise OwnedAttachmentTooLargeError(size)
                return None
            data = stream.read(size + 1)
        return data if len(data) == size else None
    except (OSError, RuntimeError, ValueError):
        return None


class AttachmentHandler:
    """
    첨부파일 처리를 담당하는 핸들러
    - base64 디코딩 및 로컬 저장
    - URL 다운로드 처리
    - 파일 정규화
    """

    def __init__(self, base_path: str | Path | None = None, user_config=None):
        """
        Args:
            base_path: 첨부파일 저장 기본 경로
            user_config: UserExecutorConfig (파싱 설정 포함)
        """
        resolved_base_path = Path(base_path) if base_path is not None else Path(Config.ATTACHMENTS_DIR)
        self.base_path = resolved_base_path
        self.base_path.mkdir(parents=True, exist_ok=True)
        self.user_config = user_config

        # UniversalContentHandler 초기화 (가능한 경우)
        handler_cls = get_universal_content_handler_class()
        if handler_cls is not None:
            self.content_handler = handler_cls()
            logger.info("[AttachmentHandler] Using UniversalContentHandler")
        else:
            self.content_handler = None

    def _resolve_temporary_upload_root(self) -> Path:
        temp_root = self.base_path / _PREUPLOAD_DIR_NAME
        temp_root.mkdir(parents=True, exist_ok=True)
        return temp_root

    def _resolve_temporary_upload_ttl_seconds(self) -> int:
        normalized_parts = {part.lower() for part in self.base_path.parts}
        if "world_sessions" in normalized_parts:
            return _SESSION_PREUPLOAD_TTL_SECONDS
        return _USER_PREUPLOAD_TTL_SECONDS

    def cleanup_expired_temporary_uploads(self) -> int:
        temp_root = self._resolve_temporary_upload_root()
        ttl_seconds = self._resolve_temporary_upload_ttl_seconds()
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=ttl_seconds)
        removed = 0

        for candidate in temp_root.iterdir():
            if not candidate.is_file():
                continue
            try:
                modified_at = datetime.fromtimestamp(candidate.stat().st_mtime, tz=timezone.utc)
            except Exception:
                continue
            if modified_at >= cutoff:
                continue
            try:
                candidate.unlink(missing_ok=True)
                removed += 1
            except Exception as exc:
                logger.debug(f"[AttachmentHandler] Failed to delete expired temporary upload {candidate}: {exc}")

        if removed:
            logger.info(f"[AttachmentHandler] Cleaned up {removed} expired temporary uploads")
        return removed

    def _record_media_duration(self, persisted: dict[str, Any]) -> dict[str, Any]:
        """Measure audio/video duration once, at ingest, and record it by URL.

        Duration is what the provider bills and budgets audio by (600 context
        tokens per minute on GPT-6.3 Astra). Without it the token counter falls
        back to a flat per-part cost, which understates a long clip by an order
        of magnitude. Probing here means one ffprobe run per upload instead of
        one per turn, and the result is keyed by the runtime URL because that is
        the only attachment identity that survives to prompt-building time.
        """
        url = str(persisted.get("url") or "").strip()
        mime = str(persisted.get("mime") or "").strip().lower()
        if not url or not (mime.startswith("audio/") or mime.startswith("video/")):
            return persisted

        file_path = _runtime_url_to_file_path(url)
        if file_path is None:
            return persisted

        try:
            probe_and_record_media_duration(url=url, file_path=file_path, mime=mime)
        except Exception as exc:  # noqa: BLE001 - probing must not fail an upload
            logger.warning(f"[AttachmentHandler] Duration probe failed for {url}: {exc}")
        return persisted

    def _persist_decoded_bytes(
        self,
        *,
        raw_data: bytes,
        filename: str,
        mime: str,
        target_dir: Path | None = None,
    ) -> dict[str, Any]:
        safe_name = Path(filename or f"asset-{uuid.uuid4().hex}").name
        unique_name = f"{uuid.uuid4().hex}-{safe_name}"
        root_dir = target_dir or self.base_path
        root_dir.mkdir(parents=True, exist_ok=True)
        file_path = root_dir / unique_name
        file_path.write_bytes(raw_data)

        url = _file_path_to_runtime_url(file_path)
        if url is None:
            url = "/" + str(file_path).replace("\\", "/")
        logger.info(f"[AttachmentHandler] Saved file: {unique_name}")
        return {"filename": safe_name, "mime": mime, "url": url}

    def persist_temporary_local(self, attachment: dict[str, Any]) -> dict[str, Any]:
        fname = attachment.get("filename") or f"asset-{uuid.uuid4().hex}"
        mime = get_attachment_mime_type(attachment, default="application/octet-stream")
        b64_content = get_attachment_content(attachment)
        if not b64_content:
            return {"filename": fname, "mime": mime}

        raw_data = base64.b64decode(b64_content)
        persisted = self._persist_decoded_bytes(
            raw_data=raw_data,
            filename=fname,
            mime=mime,
            target_dir=self._resolve_temporary_upload_root(),
        )
        self._record_media_duration(persisted)
        ttl_seconds = self._resolve_temporary_upload_ttl_seconds()
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)
        persisted["temporary"] = True
        persisted["ttl_seconds"] = ttl_seconds
        persisted["expires_at"] = expires_at.isoformat()
        return persisted

    def promote_temporary_runtime_url(self, url: str) -> str:
        file_path = _runtime_url_to_file_path(url)
        if file_path is None or not file_path.exists():
            return url
        if _PREUPLOAD_DIR_NAME not in file_path.parts:
            return url

        target_dir = self.base_path
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path = target_dir / file_path.name
        if target_path.exists():
            promoted_url = _file_path_to_runtime_url(target_path)
            return promoted_url or url

        try:
            # Keep the original _preupload file alive until TTL cleanup so any
            # already-rendered optimistic frontend URL does not break mid-turn.
            # Promotion should mint the durable canonical URL, not invalidate the
            # temporary runtime URL immediately.
            shutil.copy2(str(file_path), str(target_path))
        except Exception as exc:
            logger.warning(f"[AttachmentHandler] Failed to promote temporary upload {file_path}: {exc}")
            return url

        promoted_url = _file_path_to_runtime_url(target_path)
        return promoted_url or url

    def _should_parse_attachment(self, filename: str, mime: str, url_hint: str | None = None) -> bool:
        """
        첨부파일을 파싱해야 하는지 판단

        Args:
            filename: 파일명
            mime: MIME 타입

        Returns:
            파싱 여부
        """
        # 1. 파서가 없으면 파싱 불가
        if not PARSER_AVAILABLE:
            return False

        if not self.user_config:
            return False

        persist_attachments = bool(getattr(self.user_config, "persist_attachments", True))
        custom_settings = getattr(self.user_config, "custom_settings", None)
        return should_parse_attachment(
            filename=filename,
            mime=mime,
            persist_attachments=persist_attachments,
            custom_settings=custom_settings,
            url_hint=url_hint,
        )

    async def _parse_attachment(self, file_path: Path, filename: str) -> str | None:
        """
        첨부파일을 파싱하여 텍스트 추출

        Args:
            file_path: 저장된 파일 경로
            filename: 원본 파일명

        Returns:
            파싱된 텍스트 또는 None
        """
        if not PARSER_AVAILABLE:
            return None

        try:
            # 파싱 타임아웃 설정
            parsed_text, mime_hint = await asyncio.wait_for(
                asyncio.to_thread(UniversalFileParser.parse, filename, file_path.read_bytes()),
                timeout=Config.ATTACHMENT_PARSING_TIMEOUT,
            )

            custom_settings = getattr(self.user_config, "custom_settings", None) if self.user_config else None
            if parsed_text:
                parsed_text, _ = apply_attachment_text_limit(parsed_text, custom_settings=custom_settings)

            logger.info(f"[AttachmentHandler] Parsed {filename}: {len(parsed_text or '')} chars")
            return parsed_text

        except TimeoutError:
            logger.warning(f"[AttachmentHandler] Parsing timeout for {filename}")
            return "[Parsing timeout - file too large or complex]"
        except Exception as e:
            logger.error(f"[AttachmentHandler] Failed to parse {filename}: {e}")
            return None

    async def persist_local_async(self, attachment: dict[str, Any]) -> dict[str, Any]:
        """
        비동기 버전: base64 페이로드를 로컬에 저장하고 URL 참조 반환 (파싱 포함)

        Args:
            attachment: 첨부파일 데이터 (filename, mime, content_base64)

        Returns:
            저장된 파일 정보 (filename, mime, url, parsed_text)
        """
        # 기본 저장 (동기)
        result = self.persist_local(attachment)

        # 파싱 필요 여부 확인
        filename = result.get("filename", "")
        mime = result.get("mime", "")
        url = result.get("url", "")
        url_hint = extract_url_hint_from_text(attachment.get("url")) if isinstance(attachment, dict) else None
        if not url_hint and is_url_hint_candidate(filename, mime):
            url_hint = extract_url_hint_from_base64(get_attachment_content(attachment))

        if not url or not self._should_parse_attachment(filename, mime, url_hint=url_hint):
            return result

        # 파일 경로 복원
        file_path = _runtime_url_to_file_path(url) or Path(url.lstrip("/"))

        if not file_path.exists():
            logger.warning(f"[AttachmentHandler] File not found for parsing: {file_path}")
            return result

        # 파싱 실행
        parsed_text = await self._parse_attachment(file_path, filename)

        if parsed_text:
            result["parsed_text"] = parsed_text
            result["parser_used"] = self._detect_parser_name(filename)

        return result

    def _detect_parser_name(self, filename: str) -> str:
        """파일 확장자로 사용된 파서 이름 추정"""
        ext = Path(filename).suffix.lower().lstrip(".")
        parser_map = {
            "pdf": "PyMuPDF",
            "docx": "python-docx",
            "pptx": "python-pptx",
            "xlsx": "openpyxl",
            "txt": "PlainText",
            "md": "Markdown",
            "json": "JSON",
            "html": "HtmlToText",
            "htm": "HtmlToText",
            "xhtml": "HtmlToText",
            "csv": "CSV/TSV",
            "tsv": "CSV/TSV",
            "yaml": "YAML",
            "yml": "YAML",
            "epub": "EPUB",
            "zip": "ArchiveLister",
            "tar": "ArchiveLister",
            "gz": "ArchiveLister",
            "tgz": "ArchiveLister",
            "png": "ImageOCR",
            "jpg": "ImageOCR",
            "jpeg": "ImageOCR",
            "gif": "ImageOCR",
            "webp": "ImageOCR",
            "bmp": "ImageOCR",
            "tiff": "ImageOCR",
            "tif": "ImageOCR",
            "svg": "ImageOCR",
        }
        return parser_map.get(ext, "UniversalFileParser")

    def persist_local(self, attachment: dict[str, Any]) -> dict[str, Any]:
        """
        base64 페이로드를 로컬에 저장하고 URL 참조 반환

        Args:
            attachment: 첨부파일 데이터 (filename, mime, content_base64)

        Returns:
            저장된 파일 정보 (filename, mime, url)
        """
        # UniversalContentHandler 사용 (가능한 경우)
        if self.content_handler:
            try:
                result = self.content_handler.process_content(content=attachment, persist=True)
                return self._record_media_duration(
                    {
                        "filename": result.get("filename") or attachment.get("filename"),
                        "mime": result.get("mime") or attachment.get("mime"),
                        "url": result.get("url"),
                    }
                )
            except Exception as e:
                logger.error(f"UniversalContentHandler failed: {e}")
                # 레거시 모드로 폴백

        # 레거시 방식 (UniversalContentHandler 없거나 실패 시)
        try:
            fname = attachment.get("filename") or f"asset-{uuid.uuid4().hex}"
            mime = get_attachment_mime_type(attachment, default="application/octet-stream")
            b64_content = get_attachment_content(attachment)

            if not b64_content:
                return {"filename": fname, "mime": mime}

            raw_data = base64.b64decode(b64_content)
            return self._record_media_duration(
                self._persist_decoded_bytes(raw_data=raw_data, filename=fname, mime=mime)
            )

        except Exception as e:
            logger.error(f"[AttachmentHandler] Failed to persist: {e}")
            return {"filename": attachment.get("filename"), "mime": attachment.get("mime")}

    async def normalize_attachments_async(
        self, attachments: list[dict[str, Any]] | None, persist: bool = False
    ) -> list[dict[str, Any]] | None:
        """
        비동기 첨부파일 리스트 정규화 (파싱 포함)

        Args:
            attachments: 원본 첨부파일 리스트
            persist: 로컬에 영구 저장할지 여부

        Returns:
            정규화된 첨부파일 리스트 (parsed_text 포함 가능)
        """
        if not attachments:
            return None

        normalized = []

        for item in attachments:
            if not isinstance(item, dict):
                normalized.append(item)
                continue

            # base64 콘텐츠가 있으면 저장 + 파싱
            if persist and item.get("content_base64"):
                persisted_info = await self.persist_local_async(item)
                # 원본 item을 복사하고, persist_local_async 결과를 업데이트
                new_item = item.copy()
                new_item.update(persisted_info)
                normalized.append(new_item)

            # 이미 URL이 있으면 그대로 유지
            elif item.get("url"):
                normalized.append(
                    {
                        "filename": item.get("filename"),
                        "mime": item.get("mime"),
                        "url": item.get("url"),
                        # 기존 parsed_text도 보존
                        **({"parsed_text": item["parsed_text"]} if "parsed_text" in item else {}),
                    }
                )

            else:
                # content_base64도 url도 없으면 그대로 추가
                normalized.append(item)

        return normalized if normalized else None

    def normalize_attachments(
        self, attachments: list[dict[str, Any]] | None, persist: bool = False
    ) -> list[dict[str, Any]] | None:
        """
        동기 첨부파일 리스트 정규화 (파싱 없음 - 하위 호환성)

        Args:
            attachments: 원본 첨부파일 리스트
            persist: 로컬에 영구 저장할지 여부

        Returns:
            정규화된 첨부파일 리스트
        """
        if not attachments:
            return None

        normalized = []

        for item in attachments:
            if not isinstance(item, dict):
                normalized.append(item)
                continue

            # base64 콘텐츠가 있으면 저장 (파싱 없음)
            if persist and item.get("content_base64"):
                persisted_info = self.persist_local(item)
                # 원본 item을 복사하고, persist_local 결과를 업데이트하여
                # content_base64를 포함한 모든 원본 정보를 보존합니다.
                new_item = item.copy()
                new_item.update(persisted_info)
                normalized.append(new_item)

            # 이미 URL이 있으면 그대로 유지
            elif item.get("url"):
                normalized.append({"filename": item.get("filename"), "mime": item.get("mime"), "url": item.get("url")})

            else:
                normalized.append(item)

        return normalized
