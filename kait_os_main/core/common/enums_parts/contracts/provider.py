"""
UTCP provider-related enums.
"""

from __future__ import annotations

from enum import Enum


class ProviderType(str, Enum):
    # HTTP
    HTTP = "http"
    HTTPS = "https"

    # WebSocket
    WEBSOCKET = "websocket"
    WS = "ws"
    WSS = "wss"

    # Streaming
    SSE = "sse"
    HTTP_STREAM = "http_stream"

    # RPC
    GRPC = "grpc"
    GRAPHQL = "graphql"

    # System
    CLI = "cli"
    TCP = "tcp"
    UDP = "udp"
    WEBRTC = "webrtc"
    SHELL = "shell"

    # AI
    LLM = "llm"
    MCP = "mcp"
    SUBAGENT = "subagent"

    # Automation
    COMPUTER_USE = "computer_use"
    GEMINI_COMPUTER_USE = "gemini_computer_use"
    ELECTRON_COMPUTER_USE = "electron_computer_use"
    FAST_BROWSER = "fast_browser"
    FAST_BROWSER_AGENT = "fast_browser_agent"
    CHROMIUM_BROWSER = "chromium_browser"

    # Native
    NATIVE = "native"

    # Terminal
    TERMINAL = "terminal"

    # Context / history internals
    SESSION_HISTORY = "session_history"

    # Workspace / AI Builder internals
    WORKSPACE_MANAGER = "workspace_manager"
    AI_PROFILE_MANAGER = "ai_profile_manager"
    AI_INSTANCE_CREATOR = "ai_instance_creator"
    AGENT_CREATOR = "agent_creator"
    CORPUS_MANAGER = "corpus_manager"
