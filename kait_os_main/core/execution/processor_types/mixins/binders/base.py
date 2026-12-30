"""
Binder Base Class
"""
from abc import ABC, abstractmethod
from typing import Any, Dict, List

class BaseBinder(ABC):
    """
    Abstract base class for all Binders.
    Binders are responsible for dynamic tool generation based on context.
    """
    
    @property
    @abstractmethod
    def name(self) -> str:
        """Unique identifier for the binder."""
        pass

    @abstractmethod
    async def get_tools(self, context: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Generate a list of tools (UTCP definitions) based on the context.
        """
        pass