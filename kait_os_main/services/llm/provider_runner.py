"""Provider runner: llm_direct as the Control Plane's execution engine.

Implements KAIT_CONTROL_PLANE/contracts/runner/provider-runner.v1.md
(ADR 0005). The Go gateway owns the truth path (authz, budget,
idempotency, ledger); this service owns provider-native fidelity by
delegating straight to DirectLLM. It is stateless, holds no truth,
never retries or falls back (routing is control-plane authority), and
never logs credentials or prompts.

Run standalone (no KAIT OS boot):

    python -m kait_os_main.services.llm.provider_runner
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from kait_os_main.core.llm_direct import DirectLLM
from kait_os_main.schemas.message import Message

app = FastAPI(title="kait-provider-runner", docs_url=None, redoc_url=None)

_CANONICAL_ERRORS = {
    "auth_failed": 401,
    "rate_limited": 429,
    "provider_bad_request": 400,
    "provider_timeout": 504,
    "provider_unavailable": 502,
}


def _wire_messages(items: list[dict[str, Any]]) -> list[Message]:
    out: list[Message] = []
    for item in items:
        role = item.get("role", "user")
        content = item.get("content", "")
        if role == "system":
            out.append(Message.system(content))
        elif role == "assistant":
            out.append(Message.assistant(content))
        elif role == "tool":
            # v1 wire carries no tool_call_id; surfaced as plain context.
            out.append(Message.user(f"[tool result] {content}"))
        else:
            out.append(Message.user(content))
    return out


def _wire_tools(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Wire tool defs -> OpenAI tool format (DirectLLM's normalized input)."""
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema", {"type": "object"}),
            },
        }
        for t in items
    ]


def _error(code: str, message: str, retryable: bool) -> JSONResponse:
    return JSONResponse(
        status_code=_CANONICAL_ERRORS.get(code, 502),
        content={"code": code, "message": message, "retryable": retryable},
    )


def _provider_error_type(exc: Exception) -> str:
    """Extract a provider error subtype without exposing the raw response body."""
    for value in (getattr(exc, "code", None), getattr(exc, "type", None)):
        if isinstance(value, str) and value.strip():
            return value.strip().lower()

    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        nested = body.get("error")
        payload = nested if isinstance(nested, dict) else body
        for key in ("type", "code"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip().lower()
    return ""


def _classify_exception(exc: Exception) -> JSONResponse:
    """Map SDK exceptions to the canonical error vocabulary (safe messages
    only — provider raw bodies never leave the runner)."""
    name = type(exc).__name__
    if "Authentication" in name or "PermissionDenied" in name:
        return _error("auth_failed", "provider rejected the credential", False)
    if "RateLimit" in name:
        error_type = _provider_error_type(exc)
        if error_type == "exceeded_current_quota_error":
            return _error("rate_limited", "provider quota is unavailable", False)
        return _error("rate_limited", "provider rate limited the request", True)
    if "Timeout" in name:
        return _error("provider_timeout", "provider did not respond in time", True)
    if "BadRequest" in name or "UnprocessableEntity" in name or isinstance(exc, (KeyError, ValueError)):
        return _error("provider_bad_request", "provider rejected the request", False)
    return _error("provider_unavailable", "provider call failed", True)


@app.post("/runner/v1/execute")
async def execute(
    request: Request,
    x_provider_credential: str = Header(default=""),
    x_provider_base_url: str = Header(default=""),
) -> Any:
    try:
        body = await request.json()
    except Exception:
        return _error("provider_bad_request", "invalid request body", False)

    provider_kind = body.get("provider_kind", "")
    provider_model = body.get("provider_model", "")
    chat = body.get("request", {})
    if not provider_kind or not provider_model or not chat.get("messages"):
        return _error("provider_bad_request", "provider_kind, provider_model, messages required", False)
    if not x_provider_credential:
        return _error("auth_failed", "missing provider credential", False)

    config: dict[str, Any] = {}
    if chat.get("max_tokens"):
        config["max_tokens"] = chat["max_tokens"]
    if chat.get("temperature"):
        config["temperature"] = chat["temperature"]
    if chat.get("reasoning_effort"):
        config["reasoning_effort"] = chat["reasoning_effort"]
    # Provider-native options travel verbatim (no parameter flattening,
    # spec §16.7); llm_direct is their validator. Transport identity keys
    # are stripped: base_url comes from the CP catalog header only, and
    # credentials only from the credential header. The credential-projection
    # opt-out is stripped too: a remote caller must not be able to turn off the
    # boundary that keeps credentials out of the provider payload.
    options = chat.get("provider_options") or {}
    if isinstance(options, dict):
        for banned in ("base_url", "api_key", "bearer_token", "oauth_token", "credential_projection"):
            options.pop(banned, None)
        config.update(options)
    if x_provider_base_url:
        # SDK-ready base (no dialect path) — enables Anthropic/OpenAI
        # -compatible custom upstreams behind the same provider kind.
        config["base_url"] = x_provider_base_url

    try:
        llm = DirectLLM(provider_kind, provider_model, api_key=x_provider_credential, **config)
        tools = chat.get("tools") or []
        if tools:
            llm.bind_tools(_wire_tools(tools))
        response = await llm.ainvoke(_wire_messages(chat["messages"]))
    except Exception as exc:  # noqa: BLE001 — boundary translation point
        return _classify_exception(exc)

    text_parts = [
        part.get("text", "")
        for part in (response.content or [])
        if isinstance(part, dict) and part.get("type") == "text"
    ]
    tool_calls = [
        {"id": tc.get("id", ""), "name": tc.get("name", ""), "arguments": tc.get("args", {})}
        for tc in (response.tool_calls or [])
    ]
    usage = (response.metadata or {}).get("usage", {}) or {}
    # llm_direct providers normalize usage to either Anthropic-style
    # (input/output_tokens) or OpenAI-style (prompt/completion_tokens)
    # keys depending on the provider — accept both.
    input_tokens = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
    output_tokens = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
    return {
        "content": "".join(text_parts),
        "finish_reason": "tool_calls" if tool_calls else "stop",
        "tool_calls": tool_calls,
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "known": bool(usage),
        },
    }


def main() -> None:
    import uvicorn

    listen = os.environ.get("KAIT_RUNNER_LISTEN", "127.0.0.1:8090")
    host, _, port = listen.rpartition(":")
    uvicorn.run(app, host=host or "127.0.0.1", port=int(port))


if __name__ == "__main__":
    main()
