"""Runtime adapters backing the browser authority contract."""

__all__ = [
    "BrowserRuntimeAdapter",
    "BrowserUseRuntimeAdapter",
    "BrowserRuntimeAdapterRegistry",
    "ChromiumAttachedBrowserRuntimeAdapter",
]


def __getattr__(name: str):
    if name == "BrowserRuntimeAdapter":
        from .base import BrowserRuntimeAdapter

        return BrowserRuntimeAdapter
    if name == "BrowserUseRuntimeAdapter":
        from .browser_use import BrowserUseRuntimeAdapter

        return BrowserUseRuntimeAdapter
    if name == "BrowserRuntimeAdapterRegistry":
        from .registry import BrowserRuntimeAdapterRegistry

        return BrowserRuntimeAdapterRegistry
    if name == "ChromiumAttachedBrowserRuntimeAdapter":
        from .chromium_attached import ChromiumAttachedBrowserRuntimeAdapter

        return ChromiumAttachedBrowserRuntimeAdapter
    raise AttributeError(name)
