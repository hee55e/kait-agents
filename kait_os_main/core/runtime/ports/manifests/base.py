from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class BaseRuntimePortProvider(ABC):
    @abstractmethod
    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError


__all__ = ["BaseRuntimePortProvider"]
