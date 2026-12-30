"""Shared state/constants for provider OAuth router."""

from __future__ import annotations

import asyncio
import threading
from http.server import ThreadingHTTPServer
from typing import Any

_oauth_states: dict[str, dict[str, Any]] = {}
_state_lock = asyncio.Lock()
_oauth_loop: asyncio.AbstractEventLoop | None = None

_local_callback_servers: dict[int, ThreadingHTTPServer] = {}
_local_callback_paths: dict[int, set[str]] = {}
_local_callback_lock = threading.Lock()

_oauth_last_errors: dict[tuple[str, str], dict[str, Any]] = {}
_oauth_last_errors_lock = asyncio.Lock()

_GEMINI_CODE_ASSIST_ENDPOINT = "https://cloudcode-pa.googleapis.com"
_GEMINI_TIER_FREE = "free-tier"
_GEMINI_TIER_LEGACY = "legacy-tier"
_GEMINI_TIER_STANDARD = "standard-tier"
_ANTIGRAVITY_API_USER_AGENT = "google-api-nodejs-client/9.15.1"
_ANTIGRAVITY_API_CLIENT = "google-cloud-sdk vscode_cloudshelleditor/0.1"
_ANTIGRAVITY_CLIENT_METADATA = '{"ideType":"IDE_UNSPECIFIED","platform":"PLATFORM_UNSPECIFIED","pluginType":"GEMINI"}'
_ANTIGRAVITY_DEFAULT_PROJECT_ID = "rising-fact-p41fc"


def set_oauth_loop(loop: asyncio.AbstractEventLoop | None) -> None:
    """Set event loop used by local callback handler thread."""
    global _oauth_loop
    _oauth_loop = loop


__all__ = [
    "_oauth_states",
    "_state_lock",
    "_oauth_loop",
    "set_oauth_loop",
    "_local_callback_servers",
    "_local_callback_paths",
    "_local_callback_lock",
    "_oauth_last_errors",
    "_oauth_last_errors_lock",
    "_GEMINI_CODE_ASSIST_ENDPOINT",
    "_GEMINI_TIER_FREE",
    "_GEMINI_TIER_LEGACY",
    "_GEMINI_TIER_STANDARD",
    "_ANTIGRAVITY_API_USER_AGENT",
    "_ANTIGRAVITY_API_CLIENT",
    "_ANTIGRAVITY_CLIENT_METADATA",
    "_ANTIGRAVITY_DEFAULT_PROJECT_ID",
]
