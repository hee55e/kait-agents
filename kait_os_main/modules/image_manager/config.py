"""
Image Manager Configuration
이미지 관리 모듈 설정

Note: 경로 설정은 core/config.py의 Config 클래스를 사용합니다.
      이 모듈은 이미지 관련 특수 설정만 관리합니다.
"""

import os

# 중앙 설정에서 경로 가져오기 (플랫폼/환경 인식)
from kait_os_main.core.common.env_flags import is_truthy_env_var
from kait_os_main.core.config import Config as CoreConfig

IMAGE_SEARCH_MOCK_ENABLED_ENV = "KAIT_IMAGE_SEARCH_MOCK_ENABLED"
_IMAGE_SEARCH_MOCK_ENVIRONMENTS = frozenset({"dev", "development", "test", "testing"})


class ImageManagerConfig:
    """이미지 관리 모듈 설정 클래스"""

    def __init__(self):
        # =====================================================================
        # 경로 설정 (core/config.py에서 가져옴 - 중복 제거)
        # - 개발 환경: kait_os_main/assets/images
        # - PyInstaller: %LOCALAPPDATA%/KAIT/assets/images 등
        # - Docker/Cloud: KAIT_STORAGE_DIR 환경변수 기준
        # =====================================================================
        self.ASSETS_DIR = CoreConfig.ASSETS_DIR
        self.AI_CONTENT_DIR = CoreConfig.AI_CONTENT_DIR

        # 디렉토리 생성 (core/config에서 ensure_directories 호출하지만 안전을 위해)
        self.ASSETS_DIR.mkdir(parents=True, exist_ok=True)
        self.AI_CONTENT_DIR.mkdir(parents=True, exist_ok=True)

        # 메타데이터 파일
        self.METADATA_FILE = self.ASSETS_DIR / "metadata.json"
        self.AI_CONTENT_METADATA_FILE = self.AI_CONTENT_DIR / "metadata.json"

        # =====================================================================
        # API 키 설정 (core/config과 동일 - 호환성 유지)
        # =====================================================================
        self.UNSPLASH_ACCESS_KEY = CoreConfig.UNSPLASH_ACCESS_KEY or ""
        self.PIXABAY_API_KEY = CoreConfig.PIXABAY_API_KEY or ""
        self.PIXABAY_API_URL = CoreConfig.PIXABAY_API_URL
        self.PEXELS_API_KEY = CoreConfig.PEXELS_API_KEY or ""

        # =====================================================================
        # 이미지 관련 특수 설정
        # =====================================================================
        self.ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
        self.MAX_FILE_SIZE = CoreConfig.MAX_FILE_SIZE  # 10MB

        # API 설정
        self.DEFAULT_SEARCH_COUNT = 30
        self.DEFAULT_PAGE = 1

    def has_unsplash_key(self) -> bool:
        """Unsplash API 키 존재 여부"""
        return bool(self.UNSPLASH_ACCESS_KEY)

    def has_pixabay_key(self) -> bool:
        """Pixabay API 키 존재 여부"""
        return bool(self.PIXABAY_API_KEY)

    def has_pexels_key(self) -> bool:
        """Pexels API 키 존재 여부"""
        return bool(self.PEXELS_API_KEY)

    def is_mock_search_enabled(self) -> bool:
        """Return whether explicit non-production image-search mocks are enabled."""

        environment = str(os.getenv("ENVIRONMENT") or CoreConfig.ENVIRONMENT or "").strip().lower()
        if environment not in _IMAGE_SEARCH_MOCK_ENVIRONMENTS:
            return False
        return is_truthy_env_var(IMAGE_SEARCH_MOCK_ENABLED_ENV, default="false")

    def get_api_status(self) -> dict:
        """API 키 상태 반환"""
        return {
            "unsplash": {
                "configured": self.has_unsplash_key(),
                "key_length": len(self.UNSPLASH_ACCESS_KEY) if self.UNSPLASH_ACCESS_KEY else 0,
            },
            "pixabay": {
                "configured": self.has_pixabay_key(),
                "key_length": len(self.PIXABAY_API_KEY) if self.PIXABAY_API_KEY else 0,
            },
            "pexels": {
                "configured": self.has_pexels_key(),
                "key_length": len(self.PEXELS_API_KEY) if self.PEXELS_API_KEY else 0,
            },
        }


# 싱글톤 인스턴스
config = ImageManagerConfig()
