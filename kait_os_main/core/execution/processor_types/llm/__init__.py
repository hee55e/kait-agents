from . import execution as execution

__all__ = ["LLMProcessorType", "execution"]


def __getattr__(name: str):
    if name == "LLMProcessorType":
        from .orchestrator import LLMProcessorType

        return LLMProcessorType
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
