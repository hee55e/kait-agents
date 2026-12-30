"""
PreviewViewportSession - Media File Preview Session

미디어 파일 프리뷰 세션입니다.
이미지, 비디오, 오디오, PDF 등을 프리뷰합니다.

핵심 원칙:
- 백엔드는 메타데이터와 URL을 제공
- 이미지/미디어 렌더링은 프론트엔드에서 수행, Office 문서는 file-browser PDF artifact 계약 사용
- AI는 메타데이터를 활용하여 미디어 분석 가능
"""

import base64
import logging
import mimetypes
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ...base import BaseViewportSession, ViewportSessionStatus

logger = logging.getLogger(__name__)

# 미디어 타입 매핑
MEDIA_TYPE_EXTENSIONS = {
    "image": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".ico", ".tiff"},
    "video": {".mp4", ".webm", ".ogg", ".mov", ".avi", ".mkv", ".wmv", ".flv"},
    "audio": {".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac", ".wma"},
    "pdf": {".pdf"},
    "document": {".doc", ".docx", ".docm", ".dot", ".dotx", ".dotm", ".xls", ".xlsx", ".xlsm", ".xlsb", ".xlt", ".xltx", ".xltm", ".ppt", ".pptx", ".pptm", ".pps", ".ppsx", ".ppsm", ".pot", ".potx", ".potm", ".rtf", ".odt", ".ott", ".ods", ".ots", ".odp", ".otp", ".hwp", ".hwpx"},
    "markdown": {".md", ".markdown"},
}

# MIME 타입 보완
mimetypes.add_type("video/webm", ".webm")
mimetypes.add_type("audio/flac", ".flac")
mimetypes.add_type("image/webp", ".webp")


class PreviewViewportSession(BaseViewportSession):
    """
    미디어 파일 프리뷰 세션.

    주요 기능:
    1. 파일/URL 로드
    2. 미디어 메타데이터 추출
    3. 재생 상태 관리 (비디오/오디오)
    4. 확대/회전 상태 관리 (이미지)

    설계 원칙:
    - 백엔드는 상태와 메타데이터만 관리
    - 실제 미디어 렌더링은 프론트엔드
    - 파일은 /files 또는 /assets 경로로 서빙
    """

    slot_type = "preview"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        # 미디어 상태
        self._file_path: str | None = None
        self._url: str | None = None
        self._media_type: str = "unknown"
        self._mime_type: str | None = None

        # 메타데이터
        self._file_size: int = 0
        self._file_name: str | None = None
        self._dimensions: dict[str, int] | None = None  # width, height
        self._duration: float | None = None  # 비디오/오디오 길이 (초)

        # 재생 상태 (비디오/오디오)
        self._is_playing: bool = False
        self._current_position: float = 0.0
        self._volume: float = 1.0
        self._playback_rate: float = 1.0
        self._loop: bool = self.config.get("loop", False)

        # 이미지 상태
        self._zoom: float = self.config.get("zoom", 1.0)
        self._rotation: int = 0  # 0, 90, 180, 270

        # 로드 상태
        self._is_loaded: bool = False
        self._error: str | None = None

    async def start(self) -> None:
        """세션 시작 - 초기 미디어 로드"""
        file_path = self.config.get("file_path")
        url = self.config.get("url")

        if file_path:
            await self._load_file(file_path)
        elif url:
            await self._load_url(url)

        self._running = True
        self.status = ViewportSessionStatus.RUNNING

        self.update_state(
            media_type=self._media_type,
            is_loaded=self._is_loaded,
            file_name=self._file_name,
        )

        logger.info(f"Preview session started: {self.session_id}")

    async def stop(self) -> None:
        """세션 종료"""
        self._running = False
        self._is_playing = False
        self.status = ViewportSessionStatus.STOPPED
        logger.info(f"Preview session stopped: {self.session_id}")

    async def stream_updates(self) -> AsyncIterator[dict[str, Any]]:
        """프리뷰 상태 스트리밍"""
        import asyncio

        # 초기 상태 전송
        yield await self._get_state_event()

        # 재생 중일 때 위치 업데이트 (비디오/오디오)
        while self._running:
            await asyncio.sleep(1.0)

            if self._running and self._is_playing and self._media_type in ("video", "audio"):
                yield {
                    "type": "playback_update",
                    "timestamp": datetime.now(UTC).isoformat(),
                    "position": self._current_position,
                    "is_playing": self._is_playing,
                }

    async def _get_state_event(self) -> dict[str, Any]:
        """현재 상태 이벤트 생성"""
        return {
            "type": "preview_state",
            "timestamp": datetime.now(UTC).isoformat(),
            "file_path": self._file_path,
            "url": self._url,
            "media_type": self._media_type,
            "mime_type": self._mime_type,
            "file_name": self._file_name,
            "file_size": self._file_size,
            "dimensions": self._dimensions,
            "duration": self._duration,
            "is_loaded": self._is_loaded,
            "is_playing": self._is_playing,
            "position": self._current_position,
            "volume": self._volume,
            "zoom": self._zoom,
            "rotation": self._rotation,
            "loop": self._loop,
            "error": self._error,
        }

    async def handle_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """프리뷰 액션 처리"""
        try:
            if action == "load":
                return await self._action_load(params)

            elif action == "play":
                return await self._action_play()

            elif action == "pause":
                return await self._action_pause()

            elif action == "seek":
                return await self._action_seek(params)

            elif action == "set_volume":
                return await self._action_set_volume(params)

            elif action == "zoom":
                return await self._action_zoom(params)

            elif action == "rotate":
                return await self._action_rotate(params)

            elif action == "get_info":
                return await self._action_get_info()

            elif action == "get_base64":
                return await self._action_get_base64()

            else:
                return {"success": False, "error": f"Unknown action: {action}"}

        except Exception as e:
            logger.error(f"Preview action '{action}' failed: {e}")
            return {"success": False, "error": str(e)}

    # ==================== Internal Methods ====================

    async def _load_file(self, file_path: str) -> None:
        """파일 로드"""
        path = Path(file_path)

        if not path.exists():
            self._error = f"File not found: {file_path}"
            self._is_loaded = False
            return

        if not path.is_file():
            self._error = f"Not a file: {file_path}"
            self._is_loaded = False
            return

        self._file_path = str(path.absolute())
        self._file_name = path.name
        self._file_size = path.stat().st_size
        self._media_type = self._detect_media_type(path)
        self._mime_type = mimetypes.guess_type(str(path))[0]

        # 이미지 크기 추출 시도
        if self._media_type == "image":
            self._dimensions = await self._get_image_dimensions(path)

        self._is_loaded = True
        self._error = None

        # 서빙 URL 생성 (프론트엔드에서 접근 가능한 경로)
        self._url = self._generate_serving_url(path)

    async def _load_url(self, url: str) -> None:
        """URL 로드"""
        self._url = url
        self._file_path = None
        self._file_name = url.split("/")[-1].split("?")[0]

        # URL에서 미디어 타입 추측
        self._media_type = self._detect_media_type_from_url(url)
        self._mime_type = mimetypes.guess_type(url)[0]

        self._is_loaded = True
        self._error = None

    def _detect_media_type(self, path: Path) -> str:
        """파일 확장자로 미디어 타입 감지"""
        forced_type = self.config.get("media_type", "auto")
        if forced_type != "auto":
            return forced_type

        suffix = path.suffix.lower()

        for media_type, extensions in MEDIA_TYPE_EXTENSIONS.items():
            if suffix in extensions:
                return media_type

        return "unknown"

    def _detect_media_type_from_url(self, url: str) -> str:
        """URL에서 미디어 타입 추측"""
        forced_type = self.config.get("media_type", "auto")
        if forced_type != "auto":
            return forced_type

        # URL 경로에서 확장자 추출
        path_part = url.split("?")[0]
        suffix = Path(path_part).suffix.lower()

        for media_type, extensions in MEDIA_TYPE_EXTENSIONS.items():
            if suffix in extensions:
                return media_type

        # MIME 타입으로 추측
        mime = mimetypes.guess_type(url)[0]
        if mime:
            if mime.startswith("image/"):
                return "image"
            elif mime.startswith("video/"):
                return "video"
            elif mime.startswith("audio/"):
                return "audio"
            elif mime == "application/pdf":
                return "pdf"

        return "unknown"

    def _generate_serving_url(self, path: Path) -> str:
        """프론트엔드 접근 가능한 URL 생성"""
        # TODO: 실제 환경에 맞게 구현 필요
        # 현재는 절대 경로를 그대로 반환 (프론트엔드에서 처리)
        return f"file://{path.absolute()}"

    async def _get_image_dimensions(self, path: Path) -> dict[str, int] | None:
        """이미지 크기 추출 (Pillow 없이 기본 방식)"""
        try:
            # PNG
            if path.suffix.lower() == ".png":
                with open(path, "rb") as f:
                    f.read(8)  # Skip signature
                    chunk = f.read(8)
                    if len(chunk) == 8:
                        width = int.from_bytes(chunk[0:4], "big")
                        height = int.from_bytes(chunk[4:8], "big")
                        return {"width": width, "height": height}

            # JPEG
            elif path.suffix.lower() in (".jpg", ".jpeg"):
                with open(path, "rb") as f:
                    f.read(2)  # Skip SOI marker
                    while True:
                        marker = f.read(2)
                        if len(marker) < 2:
                            break
                        if marker[0] != 0xFF:
                            break
                        if marker[1] in (0xC0, 0xC1, 0xC2):  # SOF markers
                            f.read(3)  # Skip length and precision
                            height = int.from_bytes(f.read(2), "big")
                            width = int.from_bytes(f.read(2), "big")
                            return {"width": width, "height": height}
                        else:
                            length = int.from_bytes(f.read(2), "big")
                            f.read(length - 2)

        except Exception as e:
            logger.debug(f"Failed to get image dimensions: {e}")

        return None

    # ==================== Action Handlers ====================

    async def _action_load(self, params: dict[str, Any]) -> dict[str, Any]:
        """미디어 로드"""
        file_path = params.get("file_path")
        url = params.get("url")

        if file_path:
            await self._load_file(file_path)
        elif url:
            await self._load_url(url)
        else:
            return {"success": False, "error": "file_path or url required"}

        if self._error:
            return {"success": False, "error": self._error}

        self.update_state(
            media_type=self._media_type,
            is_loaded=self._is_loaded,
            file_name=self._file_name,
        )

        return {
            "success": True,
            "media_type": self._media_type,
            "file_name": self._file_name,
            "url": self._url,
        }

    async def _action_play(self) -> dict[str, Any]:
        """재생"""
        if self._media_type not in ("video", "audio"):
            return {"success": False, "error": "Not a playable media"}

        self._is_playing = True
        return {"success": True, "is_playing": True}

    async def _action_pause(self) -> dict[str, Any]:
        """일시정지"""
        self._is_playing = False
        return {"success": True, "is_playing": False}

    async def _action_seek(self, params: dict[str, Any]) -> dict[str, Any]:
        """위치 이동"""
        position = params.get("position", 0.0)

        if self._duration:
            position = max(0.0, min(position, self._duration))

        self._current_position = position
        return {"success": True, "position": self._current_position}

    async def _action_set_volume(self, params: dict[str, Any]) -> dict[str, Any]:
        """볼륨 설정"""
        volume = params.get("volume", 1.0)
        self._volume = max(0.0, min(1.0, volume))
        return {"success": True, "volume": self._volume}

    async def _action_zoom(self, params: dict[str, Any]) -> dict[str, Any]:
        """확대/축소"""
        level = params.get("level", 1.0)
        self._zoom = max(0.1, min(10.0, level))

        self.update_state(zoom=self._zoom)
        return {"success": True, "zoom": self._zoom}

    async def _action_rotate(self, params: dict[str, Any]) -> dict[str, Any]:
        """회전"""
        degrees = params.get("degrees", 90)
        self._rotation = (self._rotation + degrees) % 360

        self.update_state(rotation=self._rotation)
        return {"success": True, "rotation": self._rotation}

    async def _action_get_info(self) -> dict[str, Any]:
        """미디어 정보 조회"""
        return {
            "success": True,
            "info": {
                "file_path": self._file_path,
                "url": self._url,
                "file_name": self._file_name,
                "media_type": self._media_type,
                "mime_type": self._mime_type,
                "file_size": self._file_size,
                "dimensions": self._dimensions,
                "duration": self._duration,
            },
        }

    async def _action_get_base64(self) -> dict[str, Any]:
        """이미지를 Base64로 반환 (AI 분석용)"""
        if self._media_type != "image":
            return {"success": False, "error": "Not an image"}

        if not self._file_path:
            return {"success": False, "error": "No local file"}

        try:
            path = Path(self._file_path)
            if path.stat().st_size > 5 * 1024 * 1024:  # 5MB 제한
                return {"success": False, "error": "Image too large for base64"}

            with open(path, "rb") as f:
                data = base64.b64encode(f.read()).decode("utf-8")

            return {
                "success": True,
                "base64": data,
                "mime_type": self._mime_type,
                "data_url": f"data:{self._mime_type};base64,{data}",
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def get_state_snapshot(self) -> dict[str, Any]:
        """현재 상태 스냅샷"""
        snapshot = super().get_state_snapshot()
        snapshot["preview_info"] = {
            "file_path": self._file_path,
            "url": self._url,
            "media_type": self._media_type,
            "mime_type": self._mime_type,
            "file_name": self._file_name,
            "file_size": self._file_size,
            "dimensions": self._dimensions,
            "duration": self._duration,
            "is_loaded": self._is_loaded,
            "is_playing": self._is_playing,
            "position": self._current_position,
            "zoom": self._zoom,
            "rotation": self._rotation,
        }
        return snapshot
