"""WebSocket protocol handler for one-shot UTCP request/response tools."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import websockets

from kait_os_main.tools.processing.schema_utils import apply_schema_defaults, get_input_schema

from ..base import BaseHandler, HandlerContext
from ..http.http_handler_parts import HTTPRequestBuildingMixin, HTTPTemplateMixin

logger = logging.getLogger(__name__)


class WebSocketHandler(HTTPRequestBuildingMixin, HTTPTemplateMixin, BaseHandler):
    """WebSocket protocol handler with the same templating/env contract as HTTP."""

    PROVIDER_TYPES = {"websocket", "ws", "wss"}
    CATEGORY = "context"

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any] | None = None,
        context: HandlerContext | None = None,
        user_id=None,
        db=None,
    ) -> str:
        if context:
            user_id = context.user_id or user_id
            db = context.db or db

        timeout_seconds = context.timeout_seconds if context and context.timeout_seconds > 0 else self.timeout_seconds
        url_template = provider.get("url_template") or provider.get("url")
        if not url_template:
            return "[WebSocket] Missing websocket URL"

        raw_headers = provider.get("headers") or {}
        headers, missing_header_env_keys = await self._prepare_headers(raw_headers, args, manual, user_id, db)
        if missing_header_env_keys:
            return (
                f"[WebSocket] Missing required env key(s): {missing_header_env_keys}\n"
                f"  Header keys: {sorted(raw_headers.keys())}\n"
                f"  Hint: register the declared env_keys in user secrets/environment."
            )

        resolved_url_template, missing_env_keys = await self._resolve_url_template_expressions(
            str(url_template),
            args,
            user_id=user_id,
            db=db,
        )
        if missing_env_keys:
            return (
                f"[WebSocket] Missing required env key(s): {missing_env_keys}\n"
                f"  URL template: {url_template}\n"
                f"  Hint: register the declared env_keys in user secrets/environment."
            )

        url, _ = self._render_url(resolved_url_template, args, manual)
        missing_params = re.findall(r"(?<!\$)\{([^}]+)\}", url)
        if missing_params:
            return (
                f"[WebSocket] URL path parameters missing: {missing_params}\n"
                f"  URL: {url}\n"
                f"  Provided args: {sorted(args.keys()) if args else []}"
            )

        message = self._prepare_message(provider, args, manual)
        await self._release_db_transaction_before_remote_wait(db)

        try:
            async with self._connect(url, headers, timeout_seconds) as ws:
                if message is not None:
                    outbound = self._serialize_message(message)
                    logger.debug("[WebSocket] Sending payload (%s bytes)", len(outbound))
                    await ws.send(outbound)

                reply = await asyncio.wait_for(ws.recv(), timeout=timeout_seconds)
                logger.info("[WebSocket] Received response (%s bytes)", len(reply) if hasattr(reply, "__len__") else "?")
                return self._parse_reply(reply)

        except TimeoutError:
            logger.error("[WebSocket] Timeout after %s seconds", timeout_seconds)
            return f"[WebSocket] Timeout after {timeout_seconds} seconds"
        except websockets.exceptions.InvalidURI:
            logger.error("[WebSocket] Invalid URI: %s", url)
            return f"[WebSocket] Invalid URI: {url}"
        except Exception as error:
            logger.error("[WebSocket] Execution failed: %s", error, exc_info=True)
            return f"[WebSocket] Execution error: {error}"

    def _prepare_message(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any] | None,
    ) -> Any:
        payload_template = provider.get("payload")
        if payload_template is None:
            payload_template = provider.get("message_template")

        send_message = provider.get("send_message", payload_template is not None)
        if not send_message:
            return None

        if payload_template is None:
            return apply_schema_defaults(args, get_input_schema(manual))

        payload_provider = dict(provider)
        payload_provider["body_template"] = payload_template
        payload_provider.pop("payload", None)
        payload_provider.pop("message_template", None)
        return self._prepare_request_body(args, payload_provider, manual)

    def _connect(self, url: str, headers: dict[str, str], timeout_seconds: int):
        connect_kwargs: dict[str, Any] = {
            "open_timeout": timeout_seconds,
            "close_timeout": 5,
        }
        if headers:
            try:
                return websockets.connect(url, additional_headers=headers, **connect_kwargs)
            except TypeError:
                return websockets.connect(url, extra_headers=headers, **connect_kwargs)
        return websockets.connect(url, **connect_kwargs)

    def _serialize_message(self, message: Any) -> str | bytes:
        if isinstance(message, (bytes, bytearray)):
            return bytes(message)
        if isinstance(message, str):
            return message
        return json.dumps(message, ensure_ascii=False)

    def _parse_reply(self, reply: Any) -> str:
        if isinstance(reply, str):
            try:
                parsed = json.loads(reply)
                return json.dumps(parsed, ensure_ascii=False, indent=2)
            except json.JSONDecodeError:
                return reply

        if isinstance(reply, (bytes, bytearray)):
            decoded = bytes(reply).decode("utf-8", errors="replace")
            try:
                parsed = json.loads(decoded)
                return json.dumps(parsed, ensure_ascii=False, indent=2)
            except json.JSONDecodeError:
                return decoded

        try:
            return json.dumps(reply, ensure_ascii=False, indent=2)
        except TypeError:
            return str(reply)
