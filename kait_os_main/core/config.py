"""
Configuration Compatibility Layer

This module maintains backward compatibility with the old Config class.
New code should use services.config or config.manager directly.
"""

import os
from pathlib import Path
from urllib.parse import quote

from kait_os_main.config.bootstrap import load_env
from kait_os_main.config.runtime.executor import ExecutorConfig as RuntimeExecutorConfig
from kait_os_main.core.common.env_flags import is_truthy_env_var
from kait_os_main.core.security.secret_key import resolve_secret_key
from kait_os_main.core.system.path_provider import (
    get_app_data_root,
    get_package_root,
    get_runtime_data_root,
    is_packaged_runtime,
    get_temp_root,
)

# .env 파일 로드 (단일 진입점)
load_env()


def _resolve_default_data_root() -> Path:
    """
    Runtime data root for persisted assets/files.

    Source and packaged runs share the PathProvider-owned app-data root, which
    defaults outside the importable package source. Custom relative env
    overrides are applied on top of it; existing legacy defaults are selected
    separately by _resolve_data_path().
    """
    return get_runtime_data_root()


def _resolve_existing_legacy_source_path(default_subpath: str) -> Path | None:
    """Retain a concrete package-relative data path only while it exists.

    This is a no-copy compatibility gate for source checkouts that already keep
    live assets/files under ``kait_os_main``. Explicit data-root overrides and
    packaged runtimes never consult the source tree.
    """
    if os.getenv("KAIT_DATA_DIR") or is_packaged_runtime():
        return None

    relative_path = Path(default_subpath)
    if relative_path.is_absolute():
        return None
    legacy_path = get_package_root() / relative_path
    return legacy_path if legacy_path.exists() else None


def _resolve_data_path(env_var: str, default_subpath: str) -> Path:
    """Resolve an override or a default path without copying or moving data.

    A relative env value equal to the default is still a legacy-default request.
    Split stores require explicit root selection and reference-aware recovery;
    this resolver never merges source and app-data content.
    """
    data_root = _resolve_default_data_root()
    env_value = os.getenv(env_var)
    if env_value:
        path = Path(env_value).expanduser()
        if path.is_absolute() or path != Path(default_subpath):
            return data_root / path if not path.is_absolute() else path

    default_path = Path(default_subpath)
    if default_path.is_absolute():
        return default_path
    legacy_path = _resolve_existing_legacy_source_path(default_subpath)
    if legacy_path is not None:
        return legacy_path
    return data_root / default_path


# 개발 환경에서 일관되게 사용할 오리진 목록을 별도로 정의해서 관리가 쉽도록 한다.
LOCAL_DEV_ORIGINS: list[str] = [
    "http://localhost:3000",
    "http://localhost:3001",
    "http://localhost:5173",
    "https://localhost:3000",
    "https://localhost:3001",
    "https://localhost:5173",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:3001",
    "http://127.0.0.1:5173",
    "https://127.0.0.1:3000",
    "https://127.0.0.1:3001",
    "https://127.0.0.1:5173",
    "http://localhost:8000",
    "http://localhost:8001",
    "http://localhost:17801",
    "http://127.0.0.1:8000",
    "http://127.0.0.1:8001",
    "http://127.0.0.1:17801",
]

# The desktop app's own webview origin. This is product identity, not environment configuration, so
# it is not left to a machine-local `.env` to remember: `get_allowed_origins()` always includes it.
#
# Measured 2026-12-09: the kait-ui asset bridge reads `/files/` bytes with `fetch()` from the HOST
# page, so CORS applies to it. A card's avatar failed on `http://tauri.localhost` (ACAO empty) while
# the same URL loaded in Studio on `http://localhost:3001` (ACAO present). Sidebar avatars use
# `<img src>`, which is not a CORS read, so they kept working and hid the asymmetry. Tauri v2 uses
# `http://tauri.localhost` on Windows, `https://tauri.localhost` with `useHttpsScheme`, and
# `tauri://localhost` elsewhere.
FIRST_PARTY_APP_ORIGINS: list[str] = [
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
]

class Config:
    """애플리케이션 전체 설정"""

    # =============================================================================
    # 서버 설정
    # =============================================================================
    HOST: str = os.getenv("HOST", "0.0.0.0")
    PORT: int = int(os.getenv("PORT", "8000"))
    RELOAD: bool = is_truthy_env_var("RELOAD", default="false")
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "development")
    DEBUG: bool = is_truthy_env_var("DEBUG", default="false")

    # Public HTTPS origins. Assets owns a dedicated namespace and only falls
    # back to the legacy generic origin when the dedicated value is absent.
    ASSETS_EXTERNAL_URL: str = os.getenv("ASSETS_EXTERNAL_URL", "").strip()
    EXTERNAL_URL: str = os.getenv("EXTERNAL_URL", "").strip()
    # Origin that Twilio must reach for voice webhooks and media streams.
    # A phone carrier needs a URL that resolves to this process, which is not
    # necessarily the canonical app origin (that one may front another host).
    # Empty falls back to EXTERNAL_URL so existing single-origin setups keep
    # working without new configuration.
    TWILIO_PUBLIC_BASE_URL: str = os.getenv("TWILIO_PUBLIC_BASE_URL", "").strip()

    # =============================================================================
    # 데이터베이스 설정
    # =============================================================================
    DB_HOST: str = os.getenv("DB_HOST", "localhost")
    DB_PORT: str = os.getenv("DB_PORT", "5432")
    DB_NAME: str = os.getenv("DB_NAME", "kait_os_main_db")
    DB_USER: str = os.getenv("DB_USER", "postgres")
    DB_PASSWORD: str = os.getenv("DB_PASSWORD", "")
    DB_POOL_SIZE: int = int(os.getenv("DB_POOL_SIZE", "50"))
    DB_MAX_OVERFLOW: int = int(os.getenv("DB_MAX_OVERFLOW", "50"))
    DB_POOL_TIMEOUT: int = int(os.getenv("DB_POOL_TIMEOUT", "60"))
    DB_POOL_RECYCLE: int = int(os.getenv("DB_POOL_RECYCLE", "1800"))

    @classmethod
    def get_database_url(cls, async_mode: bool = True) -> str:
        """데이터베이스 URL 생성"""
        override = os.getenv("DATABASE_URL")
        if override:
            override = override.strip()
            if not override:
                override = None

        if override:
            if async_mode:
                if override.startswith("postgresql://"):
                    return "postgresql+asyncpg://" + override[len("postgresql://") :]
                if override.startswith("sqlite:///") and "+aiosqlite" not in override:
                    return "sqlite+aiosqlite:///" + override[len("sqlite:///") :]
                return override

            # sync_mode
            # SQLAlchemy 2.1 resolves a bare postgresql:// URL to the psycopg (v3) dialect,
            # while KAIT ships psycopg2-binary. Pin the sync driver explicitly.
            if override.startswith("postgresql+asyncpg://"):
                return "postgresql+psycopg2://" + override[len("postgresql+asyncpg://") :]
            if override.startswith("postgresql://"):
                return "postgresql+psycopg2://" + override[len("postgresql://") :]
            if override.startswith("sqlite+aiosqlite:///"):
                return "sqlite:///" + override[len("sqlite+aiosqlite:///") :]
            return override

        if async_mode:
            return (
                f"postgresql+asyncpg://{quote(cls.DB_USER, safe='')}:"
                f"{quote(cls.DB_PASSWORD, safe='')}@{cls.DB_HOST}:{cls.DB_PORT}/"
                f"{quote(cls.DB_NAME, safe='')}"
            )
        return (
            f"postgresql+psycopg2://{quote(cls.DB_USER, safe='')}:"
            f"{quote(cls.DB_PASSWORD, safe='')}@{cls.DB_HOST}:{cls.DB_PORT}/"
            f"{quote(cls.DB_NAME, safe='')}"
        )

    # =============================================================================
    # 보안 설정
    # =============================================================================
    SECRET_KEY: str = resolve_secret_key()
    ALGORITHM: str = os.getenv("ALGORITHM", "HS256")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "10080"))  # 7일

    # =============================================================================
    # CORS 설정
    # =============================================================================
    @classmethod
    def get_allowed_origins(cls) -> list[str]:
        """CORS 허용 오리진 목록 가져오기"""
        origins_str = os.getenv("ALLOWED_ORIGINS", "")
        if not origins_str:
            # 개발 환경 기본값
            if cls.ENVIRONMENT == "development":
                origins = list(LOCAL_DEV_ORIGINS)
            else:
                origins = []
        else:
            # 쉼표로 구분된 오리진 파싱
            origins = [origin.strip() for origin in origins_str.split(",") if origin.strip()]

        # First-party app origins are unioned in AFTER the environment is read, so an `ALLOWED_ORIGINS`
        # value in a machine-local `.env` cannot silently drop the app's own origin. That is exactly
        # how the desktop app lost the asset bridge while Studio kept working: the env list was the
        # live source and it only ever named dev-server ports.
        for origin in FIRST_PARTY_APP_ORIGINS:
            if origin not in origins:
                origins.append(origin)
        return origins

    CORS_ALLOW_CREDENTIALS: bool = True
    CORS_ALLOW_METHODS: list[str] = ["*"]
    CORS_ALLOW_HEADERS: list[str] = ["*"]

    # =============================================================================
    # Redis 설정
    # =============================================================================
    REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    EPHEMERAL_LOG_SERVICE: str = os.getenv("EPHEMERAL_LOG_SERVICE", "auto")
    EPHEMERAL_LOG_TTL_HOURS: int = int(os.getenv("EPHEMERAL_LOG_TTL_HOURS", "1"))
    EPHEMERAL_LOG_MAX_PER_SESSION: int = int(os.getenv("EPHEMERAL_LOG_MAX_PER_SESSION", "1000"))
    # =============================================================================
    # Checkpoint Store 설정
    # =============================================================================
    CHECKPOINT_STORE: str = os.getenv("CHECKPOINT_STORE", "auto")
    CHECKPOINT_TTL_HOURS: int = int(os.getenv("CHECKPOINT_TTL_HOURS", "24"))

    # =============================================================================
    # MCP 설정
    # =============================================================================
    MCP_TRANSPORT: str = os.getenv("MCP_TRANSPORT", "http")
    MCP_HOST: str = os.getenv("MCP_HOST", "127.0.0.1")
    MCP_PORT: int = int(os.getenv("MCP_PORT", "8003"))
    MCP_PATH: str = os.getenv("MCP_PATH", "/mcp")
    MCP_BASE_URL: str = os.getenv("MCP_BASE_URL", "http://localhost:8001")
    MCP_USER_ID: str = os.getenv("MCP_USER_ID", "")
    # 외부 /api/v1/utcp/execute 표면의 configured caller AI principal.
    # KAIT-as-MCP의 MCP_USER_ID와 같은 서버 측 배포 설정이며 client request
    # data가 아니다. 인증된 유저가 소유한 AI instance UUID여야 하고, 비어 있으면
    # 외부 표면은 caller AI provenance 없이 동작한다(위임은 fail-closed 거부 유지).
    # principal은 소유자 계정에만 바인딩된다. 소유하지 않은 다른 인증 유저에게는
    # 미설정과 동일하게 caller identity 없이 동작한다(단일 소유자 설정이 다른
    # 계정의 direct tool 표면 전체를 막지 않는다). malformed 값이나 소유권을
    # 검증할 db 세션이 없는 경우에만 admission 전체가 fail-closed된다.
    UTCP_BRIDGE_CALLER_AI_ID: str = os.getenv("UTCP_BRIDGE_CALLER_AI_ID", "")

    # =============================================================================
    # 파일 시스템 경로
    # =============================================================================
    # BASE_DIR: 소스 코드 루트 (kait_os_main/) - 코드 참조용
    BASE_DIR: Path = get_package_root()

    # STORAGE_ROOT: Config가 관리하는 런타임 파일 루트
    STORAGE_ROOT: Path = _resolve_default_data_root()

    # 데이터 디렉토리
    # - 기본값: PathProvider의 외부 app-data root
    # - source compatibility: 구체적인 기존 package-relative 경로가 실제로 있을 때만 유지
    ASSETS_DIR: Path = _resolve_data_path("ASSETS_DIR", "assets/images")
    VIDEO_ASSETS_DIR: Path = _resolve_data_path("VIDEO_ASSETS_DIR", "assets/videos")
    AUDIO_ASSETS_DIR: Path = _resolve_data_path("AUDIO_ASSETS_DIR", "assets/audios")
    AI_CONTENT_DIR: Path = _resolve_data_path("AI_CONTENT_DIR", "assets/ai_generated")
    FILES_DIR: Path = _resolve_data_path("FILES_DIR", "files")
    ATTACHMENTS_DIR: Path = _resolve_data_path("ATTACHMENTS_DIR", "files/attachments")
    TEMP_DIR: Path = _resolve_data_path("TEMP_DIR", str(get_temp_root()))
    CUSTOM_FILTERS_PATHS: str = os.getenv("CUSTOM_FILTERS_PATHS", "custom_components/filters")

    # 디렉토리 생성
    @classmethod
    def ensure_directories(cls):
        """필요한 디렉토리들을 생성"""
        # 기본 에셋/파일 디렉토리
        base_dirs: list[Path] = [
            cls.ASSETS_DIR,
            cls.VIDEO_ASSETS_DIR,
            cls.AUDIO_ASSETS_DIR,
            cls.AI_CONTENT_DIR,
            cls.FILES_DIR,
            cls.ATTACHMENTS_DIR,
        ]

        # 프로세서 플러그인 디렉토리 (custom_processors 등)
        for plugin_dir in cls.PROCESSOR_PLUGIN_DIRS:
            plugin_path = Path(plugin_dir)
            if not plugin_path.is_absolute():
                plugin_path = cls.BASE_DIR / plugin_path
            base_dirs.append(plugin_path)

        # 커스텀 필터 디렉토리 (custom_components/filters)
        custom_filters_path = Path(cls.CUSTOM_FILTERS_PATHS)
        if not custom_filters_path.is_absolute():
            custom_filters_path = cls.BASE_DIR / custom_filters_path
        base_dirs.append(custom_filters_path)

        # 모든 디렉토리 생성
        for dir_path in base_dirs:
            dir_path.mkdir(parents=True, exist_ok=True)


    # =============================================================================
    # API 키 설정
    # =============================================================================
    # LLM API 키
    OPENAI_API_KEY: str | None = os.getenv("OPENAI_API_KEY")
    GOOGLE_API_KEY: str | None = os.getenv("GOOGLE_API_KEY")
    ANTHROPIC_API_KEY: str | None = os.getenv("ANTHROPIC_API_KEY")
    VOYAGE_API_KEY: str | None = os.getenv("VOYAGE_API_KEY")
    DOUBLEZERO_API_KEY: str | None = os.getenv("DOUBLEZERO_API_KEY")
    DOUBLEZERO_BASE_URL: str = os.getenv("DOUBLEZERO_BASE_URL", "https://billing-ai.doublezero.kr")

    # 이미지 검색 API 키
    UNSPLASH_ACCESS_KEY: str | None = os.getenv("UNSPLASH_ACCESS_KEY")
    PIXABAY_API_KEY: str | None = os.getenv("PIXABAY_API_KEY")
    PEXELS_API_KEY: str | None = os.getenv("PEXELS_API_KEY")

    # =============================================================================
    # 외부 API URL
    # =============================================================================
    WEATHER_API_URL_TEMPLATE: str = os.getenv("WEATHER_API_URL_TEMPLATE", "https://wttr.in/{location}?format=j1")
    PIXABAY_API_URL: str = os.getenv("PIXABAY_API_URL", "https://pixabay.com/api/")

    # =============================================================================
    # 제한 설정
    # =============================================================================
    MAX_FILE_SIZE: int = int(os.getenv("MAX_FILE_SIZE", "10485760"))  # 10MB
    MAX_RESULT_LENGTH: int = int(os.getenv("MAX_RESULT_LENGTH", "8000"))  # ~2000 tokens
    RATE_LIMIT_PER_MINUTE: int = int(os.getenv("RATE_LIMIT_PER_MINUTE", "60"))
    RATE_LIMIT_PER_HOUR: int = int(os.getenv("RATE_LIMIT_PER_HOUR", "1000"))
    RATE_LIMIT_BURST_SIZE: int = int(os.getenv("RATE_LIMIT_BURST_SIZE", "10"))
    MAX_CONTENT_LENGTH: int = int(os.getenv("MAX_CONTENT_LENGTH", "104857600"))  # 100MB HTTP request body

    # 첨부파일 처리 설정
    ATTACHMENT_PARSING_TIMEOUT: float = float(os.getenv("ATTACHMENT_PARSING_TIMEOUT", "30.0"))
    MAX_PARSED_TEXT_LENGTH: int = int(os.getenv("MAX_PARSED_TEXT_LENGTH", "100000"))

    # Sandbox 설정
    SANDBOX_TIMEOUT_SECONDS: int = int(os.getenv("SANDBOX_TIMEOUT_SECONDS", "30"))
    SANDBOX_NODE_CHECK_TIMEOUT: int = int(os.getenv("SANDBOX_NODE_CHECK_TIMEOUT", "5"))

    # =============================================================================
    # API Node 설정
    # =============================================================================
    API_NODE_DEFAULT_TIMEOUT: int = int(os.getenv("API_NODE_DEFAULT_TIMEOUT", "30"))
    API_NODE_DEFAULT_METHOD: str = os.getenv("API_NODE_DEFAULT_METHOD", "GET")

    # =============================================================================
    # 파이프라인 설정
    # =============================================================================
    # 실행 제한
    PIPELINE_MAX_STEPS: int = RuntimeExecutorConfig.MAX_PIPELINE_STEPS
    PIPELINE_CYCLE_DETECTION_LIMIT: int = int(os.getenv("PIPELINE_CYCLE_DETECTION_LIMIT", "2000"))  # 순환 감지 제한

    # =============================================================================
    # 히스토리 및 컨텍스트 관리
    # =============================================================================
    # 메시지 히스토리 제한 (None = 제한 없음, 토큰 한계까지 전부 사용)
    CHAT_HISTORY_MESSAGE_LIMIT: int | None = (
        None
        if os.getenv("CHAT_HISTORY_MESSAGE_LIMIT", "none").lower() == "none"
        else int(os.getenv("CHAT_HISTORY_MESSAGE_LIMIT", "0"))
    )
    # 토큰 기반 히스토리 관리 활성화
    USE_TOKEN_BASED_HISTORY: bool = is_truthy_env_var("USE_TOKEN_BASED_HISTORY", default="true")
    # 최대 컨텍스트 토큰 수 (모델별로 오버라이드 가능)
    MAX_CONTEXT_TOKENS: int = int(os.getenv("MAX_CONTEXT_TOKENS", "1000000"))  # 기본 100만 토큰
    # 히스토리 압축 전략 (none, summary, truncate)
    HISTORY_COMPRESSION_STRATEGY: str = os.getenv("HISTORY_COMPRESSION_STRATEGY", "none")

    # 필터 기본 순서 (사용자가 설정하지 않은 경우의 초기값)
    DEFAULT_FILTER_ORDER: list[str] = os.getenv(
        "DEFAULT_FILTER_ORDER", "ai_profile,user_profile,processor_unit,role,user_prompt,pipeline_history,corpus,chat_history"
    ).split(",")

    # 로그 및 출력 제한
    PIPELINE_LOG_PREVIEW_LENGTH: int = int(os.getenv("PIPELINE_LOG_PREVIEW_LENGTH", "200"))  # 로그 미리보기 길이
    PIPELINE_OUTPUT_PREVIEW_LENGTH: int = int(os.getenv("PIPELINE_OUTPUT_PREVIEW_LENGTH", "2000"))  # 출력 미리보기 길이
    PIPELINE_DEBUG_PREVIEW_LENGTH: int = int(os.getenv("PIPELINE_DEBUG_PREVIEW_LENGTH", "50"))  # 디버그 미리보기 길이
    PIPELINE_MAX_OUTPUT_STORAGE: int = int(
        os.getenv("PIPELINE_MAX_OUTPUT_STORAGE", "100000")
    )  # 저장할 최대 출력 길이 (100K)
    PIPELINE_MAX_INPUT_STORAGE: int = int(
        os.getenv("PIPELINE_MAX_INPUT_STORAGE", "100000")
    )  # 저장할 최대 입력 길이 (100K)
    PIPELINE_RECENT_LOGS_COUNT: int = int(os.getenv("PIPELINE_RECENT_LOGS_COUNT", "3"))  # 최근 로그 저장 개수

    # =============================================================================
    # 로깅 설정
    # =============================================================================
    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "DEBUG")
    LOG_FILE_ENABLED: bool = is_truthy_env_var("LOG_FILE_ENABLED", default="true")

    # =============================================================================
    # 미들웨어 설정
    # =============================================================================
    ENABLE_SECURITY_MIDDLEWARE: bool = is_truthy_env_var("ENABLE_SECURITY_MIDDLEWARE", default="false")
    ENABLE_VALIDATION_MIDDLEWARE: bool = is_truthy_env_var("ENABLE_VALIDATION_MIDDLEWARE", default="false")
    CHECK_DATABASE_ON_STARTUP: bool = is_truthy_env_var("CHECK_DATABASE_ON_STARTUP", default="false")

    # =============================================================================
    # SSL/HTTPS 설정
    # =============================================================================
    SSL_CERT_FILE: str | None = os.getenv("SSL_CERT_FILE")
    SSL_KEY_FILE: str | None = os.getenv("SSL_KEY_FILE")
    ENABLE_HTTPS: bool = is_truthy_env_var("ENABLE_HTTPS", default="false")

    # =============================================================================
    # 네트워크 설정
    # =============================================================================
    ENABLE_NETWORK_ACCESS: bool = is_truthy_env_var("ENABLE_NETWORK_ACCESS", default="true")

    # =============================================================================
    # 서버 프로세스 설정
    # =============================================================================
    # ASGI/Uvicorn server process count. This is not graph execution concurrency.
    # On Windows native launches, startup.server_launch forces this to 1 and
    # execution throughput scales through ARQ worker processes/max_jobs.
    WORKERS: int = int(os.getenv("WORKERS", "1"))

    # =============================================================================
    # Runtime artifact cleanup
    # =============================================================================
    RUNTIME_ARTIFACT_CLEANUP_ENABLED: bool = is_truthy_env_var("RUNTIME_ARTIFACT_CLEANUP_ENABLED", default="true")
    RUNTIME_ARTIFACT_ENGINE_TRACE_RETENTION_DAYS: int = int(
        os.getenv("RUNTIME_ARTIFACT_ENGINE_TRACE_RETENTION_DAYS", "14")
    )
    RUNTIME_ARTIFACT_ENGINE_TRACE_MAX_MB: int = int(os.getenv("RUNTIME_ARTIFACT_ENGINE_TRACE_MAX_MB", "2048"))
    RUNTIME_ARTIFACT_SHELL_TOOL_RESULTS_RETENTION_DAYS: int = int(
        os.getenv("RUNTIME_ARTIFACT_SHELL_TOOL_RESULTS_RETENTION_DAYS", "14")
    )
    RUNTIME_ARTIFACT_SHELL_TOOL_RESULTS_MAX_MB: int = int(
        os.getenv("RUNTIME_ARTIFACT_SHELL_TOOL_RESULTS_MAX_MB", "1024")
    )
    RUNTIME_ARTIFACT_BROWSER_RETENTION_DAYS: int = int(os.getenv("RUNTIME_ARTIFACT_BROWSER_RETENTION_DAYS", "14"))
    RUNTIME_ARTIFACT_BROWSER_MAX_MB: int = int(os.getenv("RUNTIME_ARTIFACT_BROWSER_MAX_MB", "512"))
    RUNTIME_ARTIFACT_STAGED_VALIDATE_RETENTION_DAYS: int = int(
        os.getenv("RUNTIME_ARTIFACT_STAGED_VALIDATE_RETENTION_DAYS", "7")
    )
    RUNTIME_ARTIFACT_BROWSER_USE_RETENTION_DAYS: int = int(
        os.getenv("RUNTIME_ARTIFACT_BROWSER_USE_RETENTION_DAYS", "30")
    )
    RUNTIME_ARTIFACT_PYTHON_BYTECODE_RETENTION_DAYS: int = int(
        os.getenv("RUNTIME_ARTIFACT_PYTHON_BYTECODE_RETENTION_DAYS", "14")
    )
    # Age-based expiry never touches a bytecode branch whose source still exists,
    # so a live repository accumulates this cache without bound. Bytecode is a
    # regenerable cache, so a byte budget is the only thing that bounds it.
    RUNTIME_ARTIFACT_PYTHON_BYTECODE_MAX_MB: int = int(
        os.getenv("RUNTIME_ARTIFACT_PYTHON_BYTECODE_MAX_MB", "1024")
    )
    RUNTIME_ARTIFACT_LOCKED_QUARANTINE_RETENTION_DAYS: int = int(
        os.getenv("RUNTIME_ARTIFACT_LOCKED_QUARANTINE_RETENTION_DAYS", "0")
    )
    RUNTIME_ARTIFACT_WSL_LOG_RETENTION_DAYS: int = int(os.getenv("RUNTIME_ARTIFACT_WSL_LOG_RETENTION_DAYS", "14"))
    RUNTIME_ARTIFACT_WSL_LOG_MAX_MB: int = int(os.getenv("RUNTIME_ARTIFACT_WSL_LOG_MAX_MB", "512"))

    # =============================================================================
    # Dashboard projection self-heal (services/system/projection_self_heal.py)
    # =============================================================================
    PROJECTION_SELF_HEAL_ENABLED: bool = is_truthy_env_var("PROJECTION_SELF_HEAL_ENABLED", default="true")
    # Any stale row forces the dashboard reader onto the metadata-derivation
    # fallback for the affected user, so the default heals on the first one.
    PROJECTION_SELF_HEAL_STALE_THRESHOLD: int = int(os.getenv("PROJECTION_SELF_HEAL_STALE_THRESHOLD", "1"))
    # 0 = run each pass to completion (batches commit incrementally either way).
    PROJECTION_SELF_HEAL_MAX_ROWS_PER_PASS: int = int(os.getenv("PROJECTION_SELF_HEAL_MAX_ROWS_PER_PASS", "0"))
    # Rewrites at or above this size get VACUUM (ANALYZE) so index-only scans survive.
    PROJECTION_SELF_HEAL_VACUUM_MIN_ROWS: int = int(os.getenv("PROJECTION_SELF_HEAL_VACUUM_MIN_ROWS", "10000"))
    # A stale-version row newer than this window means a live writer still stamps
    # other rules; backfill holds instead of starting a rewrite fight.
    PROJECTION_SELF_HEAL_WRITER_CONFLICT_WINDOW_MINUTES: int = int(
        os.getenv("PROJECTION_SELF_HEAL_WRITER_CONFLICT_WINDOW_MINUTES", "30")
    )
    PROJECTION_SELF_HEAL_MESSAGE_BATCH_SIZE: int = int(os.getenv("PROJECTION_SELF_HEAL_MESSAGE_BATCH_SIZE", "5000"))
    PROJECTION_SELF_HEAL_LEDGER_BATCH_SIZE: int = int(os.getenv("PROJECTION_SELF_HEAL_LEDGER_BATCH_SIZE", "2000"))

    # =============================================================================
    # Retry 설정
    # =============================================================================
    YOUTUBE_RETRY_ATTEMPTS: int = int(os.getenv("YOUTUBE_RETRY_ATTEMPTS", "3"))
    YOUTUBE_RETRY_DELAY: float = float(os.getenv("YOUTUBE_RETRY_DELAY", "1.0"))
    YOUTUBE_RETRY_BACKOFF: float = float(os.getenv("YOUTUBE_RETRY_BACKOFF", "1.5"))
    YOUTUBE_TRANSCRIPT_LANGS: str = os.getenv("YOUTUBE_TRANSCRIPT_LANGS", "ko,en")
    YOUTUBE_PRESERVE_FORMATTING: bool = is_truthy_env_var("YOUTUBE_PRESERVE_FORMATTING", default="false")
    YOUTUBE_ENABLE_TRANSLATION_FALLBACK: bool = is_truthy_env_var(
        "YOUTUBE_ENABLE_TRANSLATION_FALLBACK", default="false"
    )
    YOUTUBE_EMPTY_CACHE_TTL_SECONDS: float = float(os.getenv("YOUTUBE_EMPTY_CACHE_TTL_SECONDS", "300"))
    YOUTUBE_OEMBED_EMPTY_CACHE_TTL_SECONDS: float = float(
        os.getenv("YOUTUBE_OEMBED_EMPTY_CACHE_TTL_SECONDS", "300")
    )
    LINK_PREVIEW_ALLOW_URLS: str = os.getenv("LINK_PREVIEW_ALLOW_URLS", "")
    CLEANUP_ERROR_RETRY_DELAY: int = int(os.getenv("CLEANUP_ERROR_RETRY_DELAY", "60"))
    WEB_CRAWLER_RETRY_DELAY: int = int(os.getenv("WEB_CRAWLER_RETRY_DELAY", "2"))

    # =============================================================================
    # Temperature 설정
    # =============================================================================
    DEFAULT_LLM_TEMPERATURE: float = float(os.getenv("DEFAULT_LLM_TEMPERATURE", "0.7"))

    # =============================================================================
    # Memory System 설정 (선택적 기능 - 비활성화해도 기존 기능 정상 작동)
    # =============================================================================
    # Memory 시스템 활성화 여부
    MEMORY_ENABLED: bool = is_truthy_env_var("MEMORY_ENABLED", default="false")

    # ChromaDB 설정
    CHROMA_HOST: str = os.getenv("CHROMA_HOST", "localhost")
    CHROMA_PORT: int = int(os.getenv("CHROMA_PORT", "8000"))
    CHROMA_PERSIST_DIR: str = str(_resolve_data_path("CHROMA_PERSIST_DIR", "chroma_data"))
    CHROMA_MODE: str = os.getenv("CHROMA_MODE", "persistent")  # "persistent" | "http" | "ephemeral"

    # 임베딩 설정
    EMBEDDING_MODEL: str = os.getenv("EMBEDDING_MODEL", "text-embedding-3-small")
    EMBEDDING_PROVIDER: str = os.getenv("EMBEDDING_PROVIDER", "openai")  # openai | voyage | doublezero
    # vector_service/indexing이 getattr(Config, "EMBEDDING_DIMENSION")로 읽는다.
    # 선언이 없으면 항상 None이 되어 .env의 값이 조용히 무시된다.
    EMBEDDING_DIMENSION: int | None = (
        int(os.getenv("EMBEDDING_DIMENSION"))
        if str(os.getenv("EMBEDDING_DIMENSION", "")).strip().isdigit()
        else None
    )
    EMBEDDING_BATCH_SIZE: int = int(os.getenv("EMBEDDING_BATCH_SIZE", "100"))

    GRAPH_WORKER_MAX_JOBS: int = int(os.getenv("GRAPH_WORKER_MAX_JOBS", "24"))
    GRAPH_WORKER_POLL_DELAY_SECONDS: float = float(os.getenv("GRAPH_WORKER_POLL_DELAY_SECONDS", "0.05"))

    # Memory Worker 설정
    MEMORY_QUEUE_NAME: str = os.getenv("MEMORY_QUEUE_NAME", "kait:memory")
    MEMORY_WORKER_MAX_JOBS: int = int(os.getenv("MEMORY_WORKER_MAX_JOBS", "4"))
    MEMORY_INDEXING_DELAY: int = int(os.getenv("MEMORY_INDEXING_DELAY", "5"))  # 인덱싱 딜레이 (초)
    MEMORY_INDEXING_ENQUEUE_TIMEOUT_SECONDS: float = float(
        os.getenv("MEMORY_INDEXING_ENQUEUE_TIMEOUT_SECONDS", "2.0")
    )

    # Auto-index sweep batch ceiling. The sweep runs on cron and only enqueues
    # deferred jobs, so this bounds one pass rather than total throughput.
    CORPUS_AUTO_INDEX_SWEEP_LIMIT: int = int(os.getenv("CORPUS_AUTO_INDEX_SWEEP_LIMIT", "200"))
    # Exact-trace source reads stay short; isolated GIN-indexed writes need a
    # separate budget. Neither phase runs in the canonical history transaction.
    SESSION_TURN_SEARCH_PROJECTION_REFRESH_TIMEOUT_SECONDS: float = float(
        os.getenv("SESSION_TURN_SEARCH_PROJECTION_REFRESH_TIMEOUT_SECONDS", "2.0")
    )
    SESSION_TURN_SEARCH_PROJECTION_WRITE_TIMEOUT_SECONDS: float = float(
        os.getenv("SESSION_TURN_SEARCH_PROJECTION_WRITE_TIMEOUT_SECONDS", "10.0")
    )
    # A long execution's exact-trace read scans that session's rows, so the
    # first 2s budget is sized for short turns only. A timed-out refresh used
    # to be dropped with no retry, freezing that turn's search document at its
    # first write forever (measured 2026-12-22: 178 stale executions). Retries
    # get a wider read budget and are bounded by max attempts.
    SESSION_TURN_SEARCH_PROJECTION_RETRY_TIMEOUT_SECONDS: float = float(
        os.getenv("SESSION_TURN_SEARCH_PROJECTION_RETRY_TIMEOUT_SECONDS", "15.0")
    )
    SESSION_TURN_SEARCH_PROJECTION_MAX_ATTEMPTS: int = int(
        os.getenv("SESSION_TURN_SEARCH_PROJECTION_MAX_ATTEMPTS", "3")
    )

    # Session RAG scope: vector layer over session_turn_search_documents.
    #
    # PostgreSQL FTS/trigram gives lexical recall only, so a Korean query sharing
    # no surface token with a stored turn cannot find it. This switch owns the
    # session scope's chroma layer, which every RAG scope is meant to have and be
    # able to turn off. Indexing is fire-and-forget after the turn commits, so
    # this can be false without affecting conversation persistence at all.
    SESSION_TURN_SEARCH_EMBEDDING_ENABLED: bool = is_truthy_env_var(
        "SESSION_TURN_SEARCH_EMBEDDING_ENABLED", default="true"
    )
    # Read half of the same layer, switchable separately: a deployment can write
    # vectors before trusting them, or read them without paying to write. The
    # recall arm is additive (it only appends rows lexical search missed), so
    # leaving it on cannot remove a lexical hit.
    SESSION_TURN_SEARCH_EMBEDDING_SEARCH_ENABLED: bool = is_truthy_env_var(
        "SESSION_TURN_SEARCH_EMBEDDING_SEARCH_ENABLED", default="true"
    )
    # Session-scope original-text match, switchable separately.
    #
    # The turn-document read model stores a bounded copy of each turn (body 24k
    # / search 36k chars), so a term in the omitted middle of a long turn is
    # invisible to it. One session's rows are small enough to match completely,
    # so a session-scoped search also matches chat_messages directly. The arm is
    # additive: it only appends messages the document surface did not cover, so
    # leaving it on cannot remove or reorder a document hit.
    SESSION_TURN_SEARCH_ROW_MATCH_ENABLED: bool = is_truthy_env_var(
        "SESSION_TURN_SEARCH_ROW_MATCH_ENABLED", default="true"
    )

    # Repo RAG scope: vector layer over the project index.
    #
    # The project index is a sqlite symbol/relation snapshot. It answers "where
    # is X defined" exactly and cannot answer "where is retry handled" at all,
    # because that question shares no identifier with the code. This switch owns
    # the repo scope's chroma layer, which every RAG scope is meant to have and
    # be able to turn off. Indexing is scheduled after the snapshot publishes and
    # swallows its own failures, so a build stays correct either way.
    REPO_CODE_SEARCH_EMBEDDING_ENABLED: bool = is_truthy_env_var(
        "REPO_CODE_SEARCH_EMBEDDING_ENABLED", default="true"
    )
    # Read half of the same layer, switchable separately: vectors can be
    # populated and inspected before anything depends on them. The recall arm is
    # additive (it only contributes candidates the exact snapshot query did not
    # return), so leaving it on cannot remove an exact symbol hit.
    REPO_CODE_SEARCH_EMBEDDING_SEARCH_ENABLED: bool = is_truthy_env_var(
        "REPO_CODE_SEARCH_EMBEDDING_SEARCH_ENABLED", default="true"
    )

    # Quality Score 임계값
    MEMORY_QUALITY_THRESHOLD: float = float(os.getenv("MEMORY_QUALITY_THRESHOLD", "0.7"))

    # =============================================================================
    # 디버깅 및 순환참조 감지 설정
    # =============================================================================
    # 순환참조 감지
    MAX_RECURSION_DEPTH: int = int(os.getenv("MAX_RECURSION_DEPTH", "50"))  # 기본 50, 필요시 조정 가능
    CIRCULAR_REF_WARNING_THRESHOLD: int = int(
        os.getenv("CIRCULAR_REF_WARNING_THRESHOLD", "10")
    )  # 같은 노드 10번 이상 방문시 경고
    CIRCULAR_REF_DETECTION_ENABLED: bool = is_truthy_env_var("CIRCULAR_REF_DETECTION_ENABLED", default="true")

    # 오류 추적
    ERROR_TRACKING_ENABLED: bool = is_truthy_env_var("ERROR_TRACKING_ENABLED", default="true")
    ERROR_TRACKING_MAX_HISTORY: int = int(os.getenv("ERROR_TRACKING_MAX_HISTORY", "100"))  # 최대 100개 오류 기록
    ERROR_TRACKING_VERBOSE: bool = is_truthy_env_var("ERROR_TRACKING_VERBOSE", default="false")  # 상세 스택 트레이스

    # =============================================================================
    # Recovery Engine 설정 (Self-Healing Loop)
    # =============================================================================
    # 최대 복구 시도 횟수 (failure_classifier 임계치)
    RECOVERY_MAX_ATTEMPTS: int = int(os.getenv("RECOVERY_MAX_ATTEMPTS", "3"))
    # 재시도 전략 설정
    RECOVERY_RETRY_BASE_DELAY: float = float(os.getenv("RECOVERY_RETRY_BASE_DELAY", "1.0"))
    RECOVERY_RETRY_MAX_DELAY: float = float(os.getenv("RECOVERY_RETRY_MAX_DELAY", "60.0"))
    RECOVERY_RETRY_EXPONENTIAL_BASE: float = float(os.getenv("RECOVERY_RETRY_EXPONENTIAL_BASE", "2.0"))
    # Rate Limit 전략 설정
    RECOVERY_RATE_LIMIT_INITIAL_WAIT: float = float(os.getenv("RECOVERY_RATE_LIMIT_INITIAL_WAIT", "5.0"))
    RECOVERY_RATE_LIMIT_MAX_WAIT: float = float(os.getenv("RECOVERY_RATE_LIMIT_MAX_WAIT", "120.0"))
    # Knowledge Loop 설정
    RECOVERY_KNOWLEDGE_MAX_EXPERIENCES: int = int(os.getenv("RECOVERY_KNOWLEDGE_MAX_EXPERIENCES", "1000"))

    # 디버그 추적
    DEBUG_TRACE_ENABLED: bool = is_truthy_env_var("DEBUG_TRACE_ENABLED", default="false")  # 함수 호출 추적
    DEBUG_TRACE_MAX_ARGS_LENGTH: int = int(os.getenv("DEBUG_TRACE_MAX_ARGS_LENGTH", "200"))  # 인자 출력 최대 길이

    # 파이프라인 실행 제한
    PIPELINE_MAX_ITERATIONS: int = int(os.getenv("PIPELINE_MAX_ITERATIONS", "100"))  # 파이프라인 최대 반복
    PIPELINE_TIMEOUT_SECONDS: int = int(os.getenv("PIPELINE_TIMEOUT_SECONDS", "300"))  # 5분 타임아웃

    # =============================================================================
    # 확장 기능 (플러그인) 설정
    # =============================================================================
    PROCESSOR_PLUGIN_DIRS: list[str] = [
        d.strip() for d in os.getenv("PROCESSOR_PLUGIN_DIRS", "custom_processors").split(",") if d.strip()
    ]

    # Edge 우선순위 설정 (낮을수록 먼저 평가)
    EDGE_PRIORITY_ERROR: int = int(os.getenv("EDGE_PRIORITY_ERROR", "0"))  # 에러는 최우선
    EDGE_PRIORITY_INTERRUPT: int = int(os.getenv("EDGE_PRIORITY_INTERRUPT", "1"))
    EDGE_PRIORITY_CYCLIC: int = int(os.getenv("EDGE_PRIORITY_CYCLIC", "2"))
    EDGE_PRIORITY_CONDITIONAL: int = int(os.getenv("EDGE_PRIORITY_CONDITIONAL", "3"))
    EDGE_PRIORITY_ROUTING: int = int(os.getenv("EDGE_PRIORITY_ROUTING", "4"))  # 새 이름
    EDGE_PRIORITY_SELECTIVE: int = int(os.getenv("EDGE_PRIORITY_SELECTIVE", "4"))  # deprecated
    EDGE_PRIORITY_PARALLEL: int = int(os.getenv("EDGE_PRIORITY_PARALLEL", "5"))
    EDGE_PRIORITY_LINEAR: int = int(os.getenv("EDGE_PRIORITY_LINEAR", "5"))

    # Edge 호환성 설정
    EDGE_EXCLUSIVE_PAIRS: str = os.getenv("EDGE_EXCLUSIVE_PAIRS", "")
    EDGE_COMPLEMENTARY_PAIRS: str = os.getenv(
        "EDGE_COMPLEMENTARY_PAIRS", "linear:*,parallel:conditional,parallel:selective,conditional:selective"
    )
    EDGE_EXCLUSIVE_EXECUTION: str = os.getenv("EDGE_EXCLUSIVE_EXECUTION", "")

    # Edge 실행 설정
    EDGE_PARALLEL_DEFAULT_TIMEOUT: int = int(os.getenv("EDGE_PARALLEL_DEFAULT_TIMEOUT", "600"))  # 10분
    EDGE_PARALLEL_MAX_CONCURRENT: int = int(os.getenv("EDGE_PARALLEL_MAX_CONCURRENT", "50"))
    EDGE_CYCLIC_MAX_ITERATIONS: int = int(os.getenv("EDGE_CYCLIC_MAX_ITERATIONS", "2000"))
    EDGE_CYCLIC_BACKOFF_BASE: float = float(os.getenv("EDGE_CYCLIC_BACKOFF_BASE", "2.0"))

    # 그래프 탐색 설정
    GRAPH_TRAVERSAL_MAX_NODES: int = int(os.getenv("GRAPH_TRAVERSAL_MAX_NODES", "2000"))  # 무한 루프 방지


# 싱글톤 인스턴스
config = Config()

# 애플리케이션 시작 시 디렉토리 생성
config.ensure_directories()
