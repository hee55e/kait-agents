"""Public-network admission and redirect handling for remote MCP HTTP clients."""

from __future__ import annotations

import httpx

from kait_os_main.core.common.network_url_safety import (
    AddressResolver,
    NetworkUrlSafetyResult,
    PublicNetworkAsyncHTTPTransport,
    validate_public_http_url,
)

_DEFAULT_MAX_REDIRECTS = 5


class MCPRemoteAdmissionError(ValueError):
    """Remote MCP URL rejection with a stable machine-readable code."""

    def __init__(self, result: NetworkUrlSafetyResult) -> None:
        self.error_code = result.error_code or "mcp_remote_url_denied"
        self.detail = result.detail
        super().__init__(result.error or "remote MCP URL is not permitted")


def _denied_result(error_code: str, message: str) -> NetworkUrlSafetyResult:
    return NetworkUrlSafetyResult(False, "", error_code, message)


async def admit_remote_mcp_url(
    url: str,
    *,
    resolver: AddressResolver | None = None,
) -> str:
    """Validate one resolved MCP request URL without treating preflight as dial authority."""
    result = await validate_public_http_url(url, resolver=resolver)
    if not result.ok:
        raise MCPRemoteAdmissionError(result)
    return result.url


def create_remote_mcp_http_client(
    *,
    timeout: httpx.Timeout | float,
    resolver: AddressResolver | None = None,
) -> httpx.AsyncClient:
    """Create an HTTPX client whose actual TCP dial is public-address pinned."""
    transport = PublicNetworkAsyncHTTPTransport(resolver=resolver)
    return httpx.AsyncClient(
        timeout=timeout,
        transport=transport,
        trust_env=False,
        follow_redirects=False,
    )


def _origin(url: httpx.URL) -> tuple[str, str, int]:
    scheme = url.scheme.lower()
    default_port = 443 if scheme == "https" else 80
    return scheme, (url.host or "").lower(), url.port or default_port


async def send_remote_mcp_request(
    client: httpx.AsyncClient,
    request: httpx.Request,
    *,
    resolver: AddressResolver | None = None,
    stream: bool = False,
    max_redirects: int = _DEFAULT_MAX_REDIRECTS,
) -> httpx.Response:
    """Send one MCP request and follow only bounded, admitted same-origin redirects."""
    if max_redirects < 0:
        raise ValueError("max_redirects must be non-negative")

    current = request
    original_origin = _origin(current.url)
    redirect_count = 0
    await admit_remote_mcp_url(str(current.url), resolver=resolver)

    while True:
        response = await client.send(current, stream=stream, follow_redirects=False)
        next_request = response.next_request
        if next_request is None:
            return response

        await response.aclose()
        if redirect_count >= max_redirects:
            raise MCPRemoteAdmissionError(
                _denied_result("mcp_redirect_limit_exceeded", "remote MCP redirect limit exceeded")
            )

        if _origin(next_request.url) != original_origin:
            raise MCPRemoteAdmissionError(
                _denied_result(
                    "mcp_redirect_origin_denied",
                    "remote MCP redirects must remain on the original origin",
                )
            )
        await admit_remote_mcp_url(str(next_request.url), resolver=resolver)

        redirect_count += 1
        current = next_request


__all__ = [
    "MCPRemoteAdmissionError",
    "admit_remote_mcp_url",
    "create_remote_mcp_http_client",
    "send_remote_mcp_request",
]
