"""
Video Manager Configuration
비디오 관리 모듈 설정
"""

from kait_os_main.core.config import Config as CoreConfig


class VideoManagerConfig:
    """비디오 관리 모듈 설정 클래스"""

    def __init__(self):
        # 경로 설정 (core/config.py에서 가져옴)
        self.ASSETS_DIR = CoreConfig.VIDEO_ASSETS_DIR

        # 디렉토리 생성
        self.ASSETS_DIR.mkdir(parents=True, exist_ok=True)

        # 메타데이터 파일
        self.METADATA_FILE = self.ASSETS_DIR / "metadata.json"

        # 비디오 관련 설정
        self.ALLOWED_EXTENSIONS = {".mp4", ".webm", ".mov", ".avi", ".mkv"}
        self.MAX_FILE_SIZE = 500 * 1024 * 1024  # 500MB


# 싱글톤 인스턴스
config = VideoManagerConfig()
