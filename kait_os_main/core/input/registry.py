# registry.py - Input Parser 레지스트리
"""
Input Parser 중앙 레지스트리

모든 파서를 등록하고 관리하는 싱글톤 레지스트리입니다.
파서는 원시 입력(텍스트, 음성, 이미지 등)을 파싱하여
파이프라인이 이해할 수 있는 구조화된 데이터로 변환합니다.

핵심 개념:
- 파서가 등록되어 있어야만 해당 타입 처리 가능
- 파서 = 입력 처리 능력의 실체
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, ClassVar

from kait_os_main.core.common.registry_base import RegistryBase

from .base import BaseInputParser, ParsedInput

logger = logging.getLogger(__name__)


class InputParserRegistry(RegistryBase[BaseInputParser]):
    """
    입력 파서 중앙 레지스트리 (스레드 안전 싱글톤)

    Inherits standardized pattern from RegistryBase:
    - get_instance(): Thread-safe singleton
    - reset_instance(): Testing support
    - Manifest-based auto-discovery
    - Plugin support

    Note: 파서는 싱글톤 인스턴스로 관리됨 (create_instance=True)
    """

    # Singleton state
    _instance: ClassVar[InputParserRegistry | None] = None

    # Configuration
    _base_class: ClassVar[type] = BaseInputParser
    _manifest_required_keys: ClassVar[set[str]] = {"type_name", "entry_point", "class_name"}
    _manifest_glob_pattern: ClassVar[str] = "**/manifest.json"
    _type_name_key: ClassVar[str] = "type_name"

    def __init__(self) -> None:
        if hasattr(self, "_aliases_bootstrapped"):
            return
        super().__init__()
        self._aliases_bootstrapped = False
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        """Return parser discovery paths."""
        return [Path(__file__).parent / "types"]

    def _initialize(self) -> None:
        """Run base initialization and bootstrap required aliases once."""
        super()._initialize()
        with self._registry_lock:
            if self._aliases_bootstrapped:
                return
            self._aliases_bootstrapped = True
        self._ensure_text_aliases()

    def _ensure_text_aliases(self) -> None:
        """텍스트 파서가 있어야 하는 전제에서 alias만 보장."""
        if "text" not in self._registry:
            logger.critical("TextParser not registered. Ensure manifest.json is present for text parser.")
            return

        if "multimodal" not in self._registry:
            self.register("multimodal", self._registry["text"])

    def detect_type(self, raw_input: Any, attachments: list | None = None) -> str:
        """
        입력 타입 자동 감지 (OS 레벨 설계, 스레드 안전)
        """
        # Ensure initialized to access instances
        self._initialize()

        # 우선순위 1: 첨부파일 MIME 타입
        if attachments:
            detected = self._detect_from_attachments(attachments)
            if detected and self.can_handle(detected):
                return detected

        # 우선순위 1.5: 멀티모달 리스트 입력은 명시적으로 multimodal로 고정
        # (multimodal은 text parser alias이므로 일반 can_parse 순회에 포함하면
        # dict/기타 입력까지 과검출될 수 있다.)
        if isinstance(raw_input, list) and self.can_handle("multimodal"):
            return "multimodal"

        # 우선순위 2: 각 파서의 can_parse() 메서드
        # Iterate over instances (creating them if needed)
        with self._registry_lock:
             # Snapshot of type names to avoid locking issues during get()
             registered_types = list(self._registry.keys())

        for input_type in registered_types:
            if input_type in {"text", "multimodal"}:
                continue

            try:
                # Use get() to ensure singleton instance exists
                parser = self.get(input_type)
                if parser and parser.can_parse(raw_input):
                    return input_type
            except Exception as e:
                logger.debug(f"Parser {input_type} failed to check input: {e}")
                continue

        return "text"

    def _detect_from_attachments(self, attachments: list) -> str | None:
        """첨부파일에서 타입 감지 (MIME 기반) - Instance method now"""
        for attachment in attachments:
            mime = self._extract_mime(attachment)
            if not mime:
                continue
            
            mime_map = {
                "video/": "video",
                "image/": "image",
                "audio/": "voice",
                "application/pdf": "document",
                "text/plain": "text",
                "application/json": "api",
            }
            for mime_prefix, parser_type in mime_map.items():
                if mime.startswith(mime_prefix):
                    return parser_type
        return None

    @staticmethod
    def _extract_mime(attachment: Any) -> str:
        """첨부파일에서 MIME 타입 추출"""
        if isinstance(attachment, dict):
            return attachment.get("mime") or attachment.get("content_type") or ""
        elif hasattr(attachment, "mime"):
            return getattr(attachment, "mime", "")
        elif hasattr(attachment, "content_type"):
            return getattr(attachment, "content_type", "")
        return ""

    # ---------------------------------------------------------------------
    # Convenience API
    # ---------------------------------------------------------------------
    
    def get_parser_instance(self, input_type: str) -> BaseInputParser | None:
        """Direct access to RegistryBase.get."""
        return super().get(input_type, create_instance=True)

    async def parse(self, input_type: str, raw_input: Any, attachments: list | None = None) -> ParsedInput | None:
        """Parse input using the registered parser."""
        parser = self.get_parser_instance(input_type)
        if not parser:
            logger.error("No parser registered for type: %s", input_type)
            text_parser = self.get_parser_instance("text")
            if not text_parser:
                return None
            parser = text_parser

        try:
            return await parser.parse(raw_input, attachments)
        except Exception as e:
            logger.error("Parser %s failed: %s", input_type, e)
            text_parser = self.get_parser_instance("text")
            if text_parser and input_type != "text":
                logger.info("Falling back to text parser")
                safe_text = None
                try:
                    if isinstance(raw_input, (bytes, bytearray)):
                        safe_text = "[binary input omitted]"
                    else:
                        safe_text = str(raw_input)
                except Exception:
                    safe_text = "[unprintable input]"
                return await text_parser.parse(safe_text, attachments)
            return None

    def get_parser_info(self, input_type: str) -> dict[str, Any]:
        parser = self.get_parser_instance(input_type)
        if not parser:
            return {"error": f"No parser for {input_type}"}
        return {
            "type": input_type,
            "parser": parser.__class__.__name__,
            "can_parse": True,
            "description": parser.__doc__ or "No description",
        }

    def __str__(self) -> str:
        with self._registry_lock:
            return f"InputParserRegistry(parsers={list(self._registry.keys())})"


# 전역 레지스트리 인스턴스
parser_registry = InputParserRegistry.get_instance()
