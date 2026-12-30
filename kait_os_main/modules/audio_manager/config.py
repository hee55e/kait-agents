"""
Audio Manager Configuration
오디오 관리 모듈 설정
"""

from kait_os_main.core.config import Config as CoreConfig


class AudioManagerConfig:
    """오디오 관리 모듈 설정 클래스"""

    def __init__(self):
        self.ASSETS_DIR = CoreConfig.AUDIO_ASSETS_DIR
        self.ASSETS_DIR.mkdir(parents=True, exist_ok=True)
        self.METADATA_FILE = self.ASSETS_DIR / "metadata.json"
        self.ALLOWED_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
        self.MAX_FILE_SIZE = 50 * 1024 * 1024  # 50MB


config = AudioManagerConfig()
