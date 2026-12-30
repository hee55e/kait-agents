from kait_os_main.modules.content_processing.parsers import UniversalFileParser
from kait_os_main.modules.content_processing.parsers.web.youtube_url_core import pseudo_filename_for_url


class FileParserService:
    """Minimal file-to-text parser by extension.
    Focus on safe text formats first. Binary formats can be added later.
    """

    TEXT_EXTS = {".txt", ".md", ".json", ".py", ".js", ".ts", ".tsx", ".csv", ".yml", ".yaml"}

    @classmethod
    def parse(cls, filename: str, content: bytes) -> tuple[str, str]:
        """Delegate to UniversalFileParser for robust, extensible parsing."""
        return UniversalFileParser.parse(filename, content)

    @staticmethod
    def parse_url(url: str) -> tuple[str, str]:
        """Route URLs to URL parsers via pseudo-extension.

        - YouTube → .yturl
        - Generic web → .url
        """
        pseudo = pseudo_filename_for_url(url)
        return UniversalFileParser.parse(pseudo, url.encode("utf-8"))
