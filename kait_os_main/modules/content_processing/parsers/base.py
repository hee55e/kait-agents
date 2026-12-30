from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ParserResult:
    """Normalized output for all file parsers.

    - text: Best-effort human-readable text extracted
    - mime_hint: Best-effort MIME type hint for the original input
    - metadata: Lightweight metadata such as page counts, sheet names, title.
      Document parsers may additionally expose a structured ``document`` payload
      here. That payload is the parser-owned multimodal/citation map; ``text``
      remains a backward-compatible flattened projection only.
    - warnings: Non-fatal issues encountered during parsing
    """

    text: str
    mime_hint: str
    metadata: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


class FileParser(Protocol):
    """Interface for all file parsers."""

    name: str
    priority: int

    @classmethod
    def supported_extensions(cls) -> set[str]:
        """Lowercase extensions including the leading dot, e.g., {'.pdf'}"""
        ...

    @classmethod
    def is_available(cls) -> bool:
        """Return True if the parser's optional dependencies are importable."""
        ...

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParserResult:
        """Parse file content and return structured result, or raise on fatal error."""
        ...


def safe_decode_bytes(content: bytes, default_encoding: str = "utf-8") -> str:
    """Attempt to decode bytes with charset detection; fallback to utf-8 replace.

    Uses charset-normalizer when available. Keeps behavior deterministic and safe.
    """

    try:
        from charset_normalizer import from_bytes  # type: ignore

        best = from_bytes(content).best()
        if best is not None:
            return str(best)
    except Exception:
        pass

    try:
        return content.decode(default_encoding, errors="replace")
    except Exception:
        return content.decode("utf-8", errors="replace")
