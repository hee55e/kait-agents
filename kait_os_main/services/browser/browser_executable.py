"""The browser binary KAIT launches for its own local Browser-Use runtime (runtime=isolated).

Browser-Use means a profile-less session to run Playwright's Chromium after an installed
Google Chrome, and only then fall back to other Chromium browsers and Microsoft Edge. Its
Windows search pattern (``ms-playwright\\chromium-*\\chrome-win\\chrome.exe``) predates
Playwright's ``chrome-win64`` layout, so on a PC without Chrome the isolated runtime ran
the system Edge - its MSN new-tab page and Edge component extensions included - and that
Edge closed itself mid-session (2026-09-22). This keeps Browser-Use's intended order with
the current layouts:

1. ``KAIT_BROWSER_ISOLATED_EXECUTABLE`` (an operator's explicit binary, e.g. Edge for
   proprietary-codec playback; Playwright's Chromium has no H.264/AAC).
2. An installed Google Chrome.
3. Playwright's Chromium (``PLAYWRIGHT_BROWSERS_PATH`` or its default cache), newest revision.
4. ``None``: Browser-Use's own discovery.

``describe_isolated_browser_executable`` is the same resolution with the step that chose the
binary; the runtime availability read-model (``runtime_availability.py``) shows it to the owner.
"""

from __future__ import annotations

import logging
import os
import platform
import re
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

ISOLATED_BROWSER_EXECUTABLE_ENV = "KAIT_BROWSER_ISOLATED_EXECUTABLE"

_REVISION = re.compile(r"^chromium-(\d+)$")


def _existing(path: Path | str | None) -> Path | None:
    if not path:
        return None
    candidate = Path(os.path.expandvars(str(path))).expanduser()
    return candidate if candidate.is_file() else None


def _chrome_candidates(system: str) -> list[str]:
    if system == "Windows":
        return [
            r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe",
            r"%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe",
            r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
        ]
    if system == "Darwin":
        return ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    return ["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/opt/google/chrome/chrome"]


def _playwright_cache(system: str, environ: dict[str, str]) -> Path | None:
    configured = (environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if configured and configured != "0":
        return Path(os.path.expandvars(configured)).expanduser()
    if system == "Windows":
        local = environ.get("LOCALAPPDATA")
        return Path(local) / "ms-playwright" if local else None
    if system == "Darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    return Path.home() / ".cache" / "ms-playwright"


def _playwright_chromium(cache: Path | None, system: str) -> Path | None:
    if cache is None or not cache.is_dir():
        return None
    revisions = sorted(
        (int(match.group(1)), child)
        for child in cache.iterdir()
        if child.is_dir() and (match := _REVISION.match(child.name))
    )
    if system == "Windows":
        layouts = ("chrome-win64/chrome.exe", "chrome-win/chrome.exe")
    elif system == "Darwin":
        layouts = (
            "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "chrome-mac-x64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "chrome-mac/Chromium.app/Contents/MacOS/Chromium",
        )
    else:
        layouts = ("chrome-linux64/chrome", "chrome-linux/chrome")
    for _revision, directory in reversed(revisions):
        for layout in layouts:
            if (candidate := directory / layout).is_file():
                return candidate
    return None


@dataclass(frozen=True, slots=True)
class IsolatedBrowserExecutable:
    """Which binary the isolated runtime launches, and which step of the order chose it.

    ``source`` is one of :data:`ISOLATED_EXECUTABLE_SOURCES`. ``configured`` is the operator's
    ``KAIT_BROWSER_ISOLATED_EXECUTABLE`` value even when it is not a file, so a caller can say
    "your setting was ignored" instead of silently showing the fallback.
    """

    path: Path | None
    source: str
    configured: str | None
    configured_valid: bool | None


ISOLATED_EXECUTABLE_SOURCE_EXPLICIT = "explicit_env"
ISOLATED_EXECUTABLE_SOURCE_CHROME = "chrome"
ISOLATED_EXECUTABLE_SOURCE_PLAYWRIGHT = "playwright_chromium"
# Nothing found here: Browser-Use searches on its own at launch (and may try to install one).
ISOLATED_EXECUTABLE_SOURCE_DISCOVERY = "browser_use_discovery"
ISOLATED_EXECUTABLE_SOURCES = (
    ISOLATED_EXECUTABLE_SOURCE_EXPLICIT,
    ISOLATED_EXECUTABLE_SOURCE_CHROME,
    ISOLATED_EXECUTABLE_SOURCE_PLAYWRIGHT,
    ISOLATED_EXECUTABLE_SOURCE_DISCOVERY,
)


def describe_isolated_browser_executable(
    *,
    environ: dict[str, str] | None = None,
    system: str | None = None,
) -> IsolatedBrowserExecutable:
    """The same resolution as :func:`resolve_isolated_browser_executable`, with its source. Never logs."""
    environ = dict(os.environ if environ is None else environ)
    system = system or platform.system()
    explicit = (environ.get(ISOLATED_BROWSER_EXECUTABLE_ENV) or "").strip() or None
    explicit_found = _existing(explicit) if explicit else None
    configured_valid = None if explicit is None else explicit_found is not None
    if explicit_found is not None:
        return IsolatedBrowserExecutable(explicit_found, ISOLATED_EXECUTABLE_SOURCE_EXPLICIT, explicit, configured_valid)
    for candidate in _chrome_candidates(system):
        if found := _existing(os.path.expandvars(candidate) if "%" not in candidate else _expand_windows(candidate, environ)):
            return IsolatedBrowserExecutable(found, ISOLATED_EXECUTABLE_SOURCE_CHROME, explicit, configured_valid)
    if found := _playwright_chromium(_playwright_cache(system, environ), system):
        return IsolatedBrowserExecutable(found, ISOLATED_EXECUTABLE_SOURCE_PLAYWRIGHT, explicit, configured_valid)
    return IsolatedBrowserExecutable(None, ISOLATED_EXECUTABLE_SOURCE_DISCOVERY, explicit, configured_valid)


def resolve_isolated_browser_executable(
    *,
    environ: dict[str, str] | None = None,
    system: str | None = None,
) -> Path | None:
    """The binary for a KAIT-owned local Browser-Use session, or None for Browser-Use's discovery."""
    resolved = describe_isolated_browser_executable(environ=environ, system=system)
    if resolved.configured_valid is False:
        logger.warning(
            "[BrowserExecutable] %s=%s is not a file; using discovery", ISOLATED_BROWSER_EXECUTABLE_ENV, resolved.configured
        )
    return resolved.path


def _expand_windows(template: str, environ: dict[str, str]) -> str | None:
    def replace(match: re.Match[str]) -> str:
        return environ.get(match.group(1), environ.get(match.group(1).upper(), ""))

    expanded = re.sub(r"%([^%]+)%", replace, template)
    return None if expanded.startswith("\\") or "%" in expanded or not expanded.strip() else expanded
