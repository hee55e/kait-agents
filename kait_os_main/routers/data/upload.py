# 파일명: routers/upload.py
"""
파일 업로드 API
- 커넥터 아이콘 이미지 업로드
"""

import uuid
import io
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel

from kait_os_main.core.config import Config as CoreConfig
from kait_os_main.db_models.models import User
from kait_os_main.core.common.public_profile_images import (
    CANONICAL_ASSETS_PREFIX,
    IDENTITY_UPLOAD_FAMILY,
    PROFILE_UPLOAD_FAMILY,
    PUBLIC_IMAGE_UPLOAD_MIME_TYPES,
)
from kait_os_main.services.system.authn import get_current_user
from kait_os_main.utils.logger import get_logger

logger = get_logger(__name__)

router = APIRouter()


def _get_upload_dir() -> Path:
    """
    Writable upload directory for public image assets.
    """
    return CoreConfig.ASSETS_DIR


# 허용 확장자
ALLOWED_EXTENSIONS = frozenset(PUBLIC_IMAGE_UPLOAD_MIME_TYPES)
MAX_ICON_FILE_SIZE = 5 * 1024 * 1024  # 5MB
MAX_IDENTITY_FILE_SIZE = 10 * 1024 * 1024  # 10MB
MAX_GIF_FILE_SIZE = 4 * 1024 * 1024  # 4MB
MAX_IMAGE_DIMENSION = 4096
MAX_GIF_FRAMES = 240
MAX_GIF_TOTAL_PIXELS = 120_000_000
PUBLIC_ASSETS_URL_PREFIX = CANONICAL_ASSETS_PREFIX.rstrip("/")


class UploadResponse(BaseModel):
    url: str
    filename: str


def _validate_image_payload(contents: bytes, file_ext: str) -> None:
    if file_ext == ".gif" and len(contents) > MAX_GIF_FILE_SIZE:
        raise HTTPException(
            status_code=400,
            detail=f"GIF 파일 크기가 너무 큽니다. 최대 {MAX_GIF_FILE_SIZE // (1024 * 1024)}MB",
        )

    # SVG는 텍스트 포맷으로 Pillow 검증 대상에서 제외
    if file_ext == ".svg":
        return

    try:
        with Image.open(io.BytesIO(contents)) as img:
            width, height = img.size
            if width <= 0 or height <= 0:
                raise HTTPException(status_code=400, detail="이미지 크기가 올바르지 않습니다.")
            if width > MAX_IMAGE_DIMENSION or height > MAX_IMAGE_DIMENSION:
                raise HTTPException(
                    status_code=400,
                    detail=f"이미지 해상도가 너무 큽니다. 최대 {MAX_IMAGE_DIMENSION}x{MAX_IMAGE_DIMENSION}px",
                )

            is_gif = file_ext == ".gif" or (img.format or "").upper() == "GIF"
            if is_gif:
                n_frames = int(getattr(img, "n_frames", 1))
                if n_frames > MAX_GIF_FRAMES:
                    raise HTTPException(
                        status_code=400,
                        detail=f"GIF 프레임 수가 너무 많습니다. 최대 {MAX_GIF_FRAMES} 프레임",
                    )
                total_pixels = width * height * n_frames
                if total_pixels > MAX_GIF_TOTAL_PIXELS:
                    raise HTTPException(
                        status_code=400,
                        detail="GIF 처리 비용이 너무 큽니다. 해상도 또는 프레임 수를 줄여주세요.",
                    )
    except HTTPException:
        raise
    except UnidentifiedImageError:
        raise HTTPException(status_code=400, detail="손상되었거나 지원하지 않는 이미지 파일입니다.")
    except Exception:
        raise HTTPException(status_code=400, detail="이미지 검증에 실패했습니다.")


async def _save_uploaded_image(
    *,
    file: UploadFile,
    max_file_size: int,
    subdir: str | None,
    purpose: str,
    current_user: User,
) -> UploadResponse:
    file_ext = Path(file.filename or "").suffix.lower()
    if file_ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400, detail=f"지원하지 않는 파일 형식입니다. 허용: {', '.join(ALLOWED_EXTENSIONS)}"
        )

    contents = await file.read()
    if len(contents) > max_file_size:
        raise HTTPException(status_code=400, detail=f"파일 크기가 너무 큽니다. 최대 {max_file_size // (1024 * 1024)}MB")
    _validate_image_payload(contents, file_ext)

    upload_dir = _get_upload_dir()
    if subdir:
        upload_dir = upload_dir / subdir
    upload_dir.mkdir(parents=True, exist_ok=True)

    unique_filename = f"{uuid.uuid4()}{file_ext}"
    file_path = upload_dir / unique_filename

    try:
        with open(file_path, "wb") as f:
            f.write(contents)

        relative_url = f"{subdir}/{unique_filename}" if subdir else unique_filename
        url = f"{PUBLIC_ASSETS_URL_PREFIX}/{relative_url}"
        logger.info("[%s] Uploaded %s for user %s", purpose, relative_url, current_user.user_id)
        return UploadResponse(url=url, filename=relative_url)
    except Exception as e:
        logger.error("Failed to save uploaded file: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="파일 저장 중 오류가 발생했습니다.")


@router.post("/upload/connector-icon", response_model=UploadResponse, tags=["Upload"])
async def upload_connector_icon(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
):
    """
    커넥터 아이콘 이미지 업로드

    - 최대 5MB
    - 허용 형식: PNG, JPG, JPEG, SVG, GIF, WEBP
    """

    return await _save_uploaded_image(
        file=file,
        max_file_size=MAX_ICON_FILE_SIZE,
        subdir=None,
        purpose="upload_connector_icon",
        current_user=current_user,
    )


@router.post("/upload/profile-image", response_model=UploadResponse, tags=["Upload"])
async def upload_profile_image(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
):
    """사용자/AI 프로필용 이미지 업로드 (갤러리 비연동)."""
    return await _save_uploaded_image(
        file=file,
        max_file_size=MAX_IDENTITY_FILE_SIZE,
        subdir=PROFILE_UPLOAD_FAMILY,
        purpose="upload_profile_image",
        current_user=current_user,
    )


@router.post("/upload/identity-image", response_model=UploadResponse, tags=["Upload"])
async def upload_identity_image(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
):
    """
    Identity UI 이미지 업로드
    - 사용자 프로필, AI 프로필, MCP 커넥터 아이콘 등
    - 갤러리 metadata에는 저장하지 않음
    """
    return await _save_uploaded_image(
        file=file,
        max_file_size=MAX_IDENTITY_FILE_SIZE,
        subdir=IDENTITY_UPLOAD_FAMILY,
        purpose="upload_identity_image",
        current_user=current_user,
    )


def _is_safe_filename(filename: str) -> bool:
    r"""
    파일명이 안전한지 검증

    보안 체크:
    1. 경로 탐색 문자 (../, ..\) 차단
    2. 절대 경로 차단
    3. 특수 문자 제한
    """
    # 경로 탐색 문자 차단
    if ".." in filename or "/" in filename or "\\" in filename:
        return False

    # 절대 경로 차단 (Windows 드라이브 문자 등)
    if len(filename) > 1 and filename[1] == ":":
        return False

    # 빈 파일명 차단
    if not filename or filename.strip() == "":
        return False

    # 숨김 파일 차단 (Unix 스타일)
    if filename.startswith("."):
        return False

    return True


@router.delete("/upload/connector-icon/{filename}", tags=["Upload"])
async def delete_connector_icon(
    filename: str,
    current_user: User = Depends(get_current_user),
):
    """
    업로드된 커넥터 아이콘 삭제

    보안:
        - 경로 탐색 공격 방지
        - UPLOAD_DIR 내의 파일만 삭제 가능
    """
    # 보안: 파일명 검증
    if not _is_safe_filename(filename):
        logger.warning(f"[Security] Path traversal attempt in delete: {filename} (user: {current_user.user_id})")
        raise HTTPException(status_code=400, detail="잘못된 파일명입니다.")

    upload_dir = _get_upload_dir()
    file_path = upload_dir / filename

    # 보안: 실제 경로가 UPLOAD_DIR 내에 있는지 확인
    try:
        resolved_path = file_path.resolve()
        resolved_upload_dir = upload_dir.resolve()

        if not str(resolved_path).startswith(str(resolved_upload_dir)):
            logger.warning(
                f"[Security] Path escape attempt in delete: {filename} -> {resolved_path} "
                f"(user: {current_user.user_id})"
            )
            raise HTTPException(status_code=403, detail="접근이 거부되었습니다.")
    except (OSError, ValueError) as e:
        logger.error(f"Path resolution error: {e}")
        raise HTTPException(status_code=400, detail="잘못된 파일 경로입니다.")

    if not file_path.exists():
        raise HTTPException(status_code=404, detail="파일을 찾을 수 없습니다.")

    try:
        file_path.unlink()
        logger.info(f"[delete_connector_icon] Deleted {filename} for user {current_user.user_id}")
        return {"message": "삭제되었습니다."}

    except Exception as e:
        logger.error(f"Failed to delete file: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="파일 삭제 중 오류가 발생했습니다.")
