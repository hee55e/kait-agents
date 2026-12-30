from pathlib import Path
from typing import Any, ClassVar

from kait_os_main.core.common.registry_base import RegistryBase
from .base import FileParser


class ParserRegistry(RegistryBase[FileParser]):
    """Registry that maps file extensions to parser classes by priority.

    - Multiple parsers may support the same extension; higher priority wins.
    - Only parsers with available dependencies are registered.
    """
    
    _base_class = FileParser
    
    def __init__(self) -> None:
        super().__init__()
        # Initialized only once due to Singleton pattern
        if not hasattr(self, "_ext_to_parsers"):
            self._ext_to_parsers: dict[str, list[type[FileParser]]] = {}
        self._complete_init()

    def _get_discovery_paths(self) -> list[Path]:
        # Parsers are currently registered via import side-effects or manual registration
        # No manifest discovery for now
        return []
    
    def _validate_class(self, cls: type) -> bool:
        # FileParser is a Protocol, so we check attributes manually
        return hasattr(cls, "supported_extensions") and hasattr(cls, "parse")

    def register(self, parser_cls: type[FileParser], name: str | None = None, **kwargs) -> None:
        """Register a parser class."""
        # Determines name from class if not provided (compatibility)
        if name is None:
            name = getattr(parser_cls, "name", parser_cls.__name__)
            
        # Register in RegistryBase (maps name -> class)
        # We catch ValueError to allow re-registration without error if needed, 
        # or use override=True (default in our override?)
        # RegistryBase.register signature: register(name, type_class, *, manifest=None, override=True)
        # We'll use override=True by default for compatibility
        super().register(name, parser_cls, override=True)

        # Custom logic: map extensions to parsers
        if not parser_cls.is_available():
            return
            
        for ext in parser_cls.supported_extensions():
            bucket = self._ext_to_parsers.setdefault(ext.lower(), [])
            if parser_cls not in bucket:
                bucket.append(parser_cls)
                bucket.sort(key=lambda c: getattr(c, "priority", 100), reverse=True)

    def get_best(self, ext: str) -> type[FileParser] | None:
        """Get best parser class for extension."""
        parsers = self._ext_to_parsers.get(ext.lower())
        if not parsers:
            return None
        return parsers[0]

    def get_all(self, ext: str) -> list[type[FileParser]]:
        """Get all parser classes for extension."""
        return list(self._ext_to_parsers.get(ext.lower(), []))


# Singleton instance
registry = ParserRegistry.get_instance()
