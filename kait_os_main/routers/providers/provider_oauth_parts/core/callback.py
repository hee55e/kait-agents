"""Local callback server and callback HTML/processing helpers."""

from __future__ import annotations

import asyncio
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from fastapi.responses import HTMLResponse
from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.utils.logger import fingerprint_secret, summarize_oauth_error_payload

from . import state as oauth_state
from .exchange import _exchange_authorization_code
from .helpers import _record_oauth_error
from .state import (
    _local_callback_lock,
    _local_callback_paths,
    _local_callback_servers,
    _oauth_states,
    _state_lock,
)

logger = logging.getLogger(__name__)


async def _process_local_oauth_callback(
    *,
    state: str | None,
    code: str | None,
    error: str | None,
    error_description: str | None,
    error_code: str | None,
    error_uri: str | None,
) -> tuple[str, str | None, str]:
    if not state:
        if error or error_description or error_code or error_uri:
            error_summary = summarize_oauth_error_payload(
                {"error": error, "error_description": error_description, "error_code": error_code},
                default_error="oauth_callback_failed",
            )
            logger.warning(
                "[OAuth] Local callback missing state: %s",
                error_summary,
            )
        return "error", "missing_state", "unknown"

    if error:
        async with _state_lock:
            payload = _oauth_states.get(state)

        await _record_oauth_error(
            user_id=str(payload.get("user_id")) if payload else None,
            provider=str(payload.get("provider") or "unknown") if payload else "unknown",
            stage="callback",
            message=error,
            detail={
                "description": error_description,
                "code": error_code,
                "uri": error_uri,
            },
        )
        error_summary = summarize_oauth_error_payload(
            {"error": error, "error_description": error_description, "error_code": error_code},
            default_error="oauth_callback_failed",
        )
        logger.warning(
            "[OAuth] Local callback error. state_id=%s error=%s",
            fingerprint_secret(state, namespace="oauth_state_token"),
            error_summary,
        )
        detail_parts = [f"error={error}"]
        if error_description:
            detail_parts.append(f"description={error_description}")
        if error_code:
            detail_parts.append(f"code={error_code}")
        if error_uri:
            detail_parts.append(f"uri={error_uri}")
        return "error", " / ".join(detail_parts), "unknown"

    async with _state_lock:
        payload = _oauth_states.pop(state, None)

    if not payload:
        logger.warning(
            "[OAuth] Local callback invalid state: state_id=%s",
            fingerprint_secret(state, namespace="oauth_state_token"),
        )
        return "error", "invalid_state", "unknown"

    provider = payload.get("provider") or "unknown"
    if not code:
        logger.warning(
            "[OAuth] Local callback missing code: provider=%s state_id=%s",
            provider,
            fingerprint_secret(state, namespace="oauth_state_token"),
        )
        await _record_oauth_error(
            user_id=str(payload.get("user_id")),
            provider=str(provider),
            stage="callback",
            message="missing_code",
        )
        return "error", "missing_code", provider

    async with AsyncSessionLocal() as db:
        success = await _exchange_authorization_code(
            provider=provider,
            payload=payload,
            code=code,
            db=db,
        )

    return ("success" if success else "error", None if success else "token_exchange_failed", provider)


def _local_oauth_callback_cors_origin(origin: str | None) -> str:
    allowed = {
        "https://accounts.x.ai",
        "https://auth.x.ai",
    }
    return origin if origin in allowed else ""


def _ensure_local_callback_server(redirect_uri: str) -> None:
    parsed = urlparse(redirect_uri)
    host = parsed.hostname or ""
    if host not in {"127.0.0.1", "localhost"}:
        return

    port = parsed.port
    if not port:
        return

    with _local_callback_lock:
        if port in _local_callback_servers:
            paths = _local_callback_paths.setdefault(port, set())
            if parsed.path:
                paths.add(parsed.path)
            return

        class LocalOAuthCallbackHandler(BaseHTTPRequestHandler):
            def _maybe_write_cors_headers(self) -> None:
                headers = getattr(self, "headers", {}) or {}
                origin = headers.get("Origin") if hasattr(headers, "get") else None
                allow_origin = _local_oauth_callback_cors_origin(origin)
                if allow_origin:
                    self.send_header("Access-Control-Allow-Origin", allow_origin)
                    self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
                    self.send_header("Access-Control-Allow-Headers", "Content-Type")
                    self.send_header("Access-Control-Allow-Private-Network", "true")
                    self.send_header("Vary", "Origin")

            def do_OPTIONS(self):  # noqa: N802
                self.send_response(204)
                LocalOAuthCallbackHandler._maybe_write_cors_headers(self)
                self.end_headers()

            def do_GET(self):  # noqa: N802
                parsed_req = urlparse(self.path)
                allowed_paths = _local_callback_paths.get(port) or set()
                if allowed_paths and parsed_req.path not in allowed_paths:
                    self.send_response(404)
                    LocalOAuthCallbackHandler._maybe_write_cors_headers(self)
                    self.end_headers()
                    return

                query = parse_qs(parsed_req.query)
                state = (query.get("state") or [None])[0]
                code = (query.get("code") or [None])[0]
                error = (query.get("error") or [None])[0]
                error_description = (query.get("error_description") or [None])[0]
                error_code = (query.get("error_code") or [None])[0]
                error_uri = (query.get("error_uri") or [None])[0]

                try:
                    target_loop = oauth_state._oauth_loop
                    loop_closed = bool(target_loop and getattr(target_loop, "is_closed", lambda: False)())
                    loop_running = bool(target_loop and getattr(target_loop, "is_running", lambda: True)())

                    if target_loop and not loop_closed and loop_running:
                        future = asyncio.run_coroutine_threadsafe(
                            _process_local_oauth_callback(
                                state=state,
                                code=code,
                                error=error,
                                error_description=error_description,
                                error_code=error_code,
                                error_uri=error_uri,
                            ),
                            target_loop,
                        )
                        status, message, provider = future.result(timeout=15)
                    else:
                        logger.warning(
                            "[OAuth] Local callback event loop unavailable. has_loop=%s closed=%s running=%s",
                            bool(target_loop),
                            loop_closed,
                            loop_running,
                        )
                        status, message, provider = "error", "callback_loop_unavailable", "unknown"
                except Exception as exc:
                    logger.warning("[OAuth] Local callback processing failed: %s", exc)
                    status, message, provider = "error", "callback_processing_failed", "unknown"

                html = _get_callback_html(provider, status=status, message=message)
                body = html.body if isinstance(html.body, (bytes, bytearray)) else str(html.body).encode("utf-8")
                self.send_response(200)
                LocalOAuthCallbackHandler._maybe_write_cors_headers(self)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):  # noqa: A003
                return

        try:
            server = ThreadingHTTPServer((host, port), LocalOAuthCallbackHandler)
        except OSError as exc:
            logger.warning("[OAuth] Local callback server failed to bind %s:%s (%s)", host, port, exc)
            return

        _local_callback_servers[port] = server
        _local_callback_paths[port] = {parsed.path} if parsed.path else set()

        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        logger.info("[OAuth] Local callback server started on %s:%s", host, port)


def _escape_html(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def _get_callback_html(provider: str, status: str = "success", message: str | None = None) -> HTMLResponse:
    safe_message = _escape_html(message) if message else ""
    message_block = f"<div class=\"message\">{safe_message}</div>" if safe_message else ""
    html_content = f"""
<!DOCTYPE html>
<html>
<head>
  <title>OAuth 완료</title>
  <style>
    body {{
      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
      display: flex;
      justify-content: center;
      align-items: center;
      height: 100vh;
      margin: 0;
      background: #0f172a;
      color: #e2e8f0;
    }}
    .container {{
      text-align: center;
      padding: 2rem;
    }}
    .status {{
      font-size: 1.5rem;
      margin-bottom: 1rem;
    }}
    .success {{ color: #4ade80; }}
    .error {{ color: #f87171; }}
    .message {{
      color: #94a3b8;
      font-size: 0.9rem;
      margin-top: 0.5rem;
      word-break: break-word;
    }}
  </style>
</head>
<body>
  <div class="container">
    <div class="status {"success" if status == "success" else "error"}">
      {"✓ OAuth 연결 완료" if status == "success" else "✕ OAuth 연결 실패"}
    </div>
    {message_block}
    <div class="message">이 창은 자동으로 닫힙니다...</div>
  </div>
  <script>
    const payload = {{
      type: 'oauth_callback',
      status: '{status}',
      provider: '{provider}',
      message: '{safe_message}'
    }};
    if (window.opener) {{
      window.opener.postMessage(payload, '*');
    }}
    try {{
      window.localStorage.setItem('kait_provider_oauth_callback', JSON.stringify(payload));
      window.localStorage.removeItem('kait_provider_oauth_callback');
    }} catch (error) {{
      console.warn('failed to write provider oauth callback fallback');
    }}
    setTimeout(function() {{
      window.close();
    }}, 1000);
  </script>
</body>
</html>
"""
    return HTMLResponse(content=html_content)


__all__ = [
    "_process_local_oauth_callback",
    "_local_oauth_callback_cors_origin",
    "_ensure_local_callback_server",
    "_get_callback_html",
]
