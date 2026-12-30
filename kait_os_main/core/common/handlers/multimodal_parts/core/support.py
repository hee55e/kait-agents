import logging

logger = logging.getLogger(__name__)

# Provider inline payload limits (strictest baseline: Gemini 20MB).
MAX_FILE_SIZE_MB = 20.0

try:
    from kait_os_main.modules.content_processing.parsers import UniversalFileParser

    PARSER_AVAILABLE = True
except ImportError:
    UniversalFileParser = None  # type: ignore[assignment]
    PARSER_AVAILABLE = False
    logger.warning("UniversalFileParser not available - document parsing disabled")

