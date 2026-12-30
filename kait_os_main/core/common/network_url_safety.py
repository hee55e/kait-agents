from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpcore
import httpx
from httpcore._backends.auto import AutoBackend

_ALLOWED_HTTP_SCHEMES = {"http", "https"}
_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
}

AddressResolver = Callable[[str, int], Awaitable[Iterable[object]]]


@dataclass(frozen=True, slots=True)
class NetworkUrlSafetyResult:
    ok: bool
    url: str
    error_code: str | None = None
    error: str | None = None
    detail: dict[str, object] | None = None
    resolved_addresses: tuple[str, ...] = ()


class PublicNetworkAddressError(OSError):
    """Raised when connection-time resolution is unsafe or unusable."""

    def __init__(self, result: NetworkUrlSafetyResult) -> None:
        self.result = result
        super().__init__(result.error or "network target is blocked")


def is_blocked_network_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    mapped_ipv4 = getattr(address, "ipv4_mapped", None)
    if mapped_ipv4 is not None and is_blocked_network_address(mapped_ipv4):
        return True
    return bool(
        not address.is_global
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    )


def _normalize_hostname(raw_hostname: str | None) -> str:
    return str(raw_hostname or "").strip().lower().rstrip(".")


def _literal_addresses(hostname: str) -> tuple[str, ...] | None:
    try:
        return (str(ipaddress.ip_address(hostname.split("%", 1)[0])),)
    except ValueError:
        return None


async def _default_address_resolver(hostname: str, port: int) -> Iterable[object]:
    loop = asyncio.get_running_loop()
    return await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)


def _coerce_resolved_addresses(records: Iterable[object]) -> tuple[str, ...]:
    addresses: list[str] = []
    for record in records:
        candidate: object | None = None
        if isinstance(record, str):
            candidate = record
        elif isinstance(record, (tuple, list)):
            if len(record) >= 5 and isinstance(record[4], (tuple, list)) and record[4]:
                candidate = record[4][0]
            elif record:
                candidate = record[0]
        if candidate in (None, ""):
            continue
        try:
            normalized = str(ipaddress.ip_address(str(candidate).split("%", 1)[0]))
        except ValueError:
            continue
        if normalized not in addresses:
            addresses.append(normalized)
    return tuple(addresses)


def _resolved_address_result(
    url: str,
    hostname: str,
    addresses: tuple[str, ...],
) -> NetworkUrlSafetyResult:
    if not addresses:
        return NetworkUrlSafetyResult(
            False,
            url,
            "url_dns_resolution_failed",
            "url host did not resolve to a usable IP address",
            {"host": hostname},
        )
    blocked = tuple(address for address in addresses if is_blocked_network_address(ipaddress.ip_address(address)))
    if blocked:
        return NetworkUrlSafetyResult(
            False,
            url,
            "blocked_private_url",
            "private, local, or reserved network URLs are blocked",
            {"host": hostname, "blocked_addresses": list(blocked)},
            addresses,
        )
    return NetworkUrlSafetyResult(True, url, resolved_addresses=addresses)


async def resolve_public_host_addresses(
    hostname: str,
    port: int,
    *,
    resolver: AddressResolver | None = None,
    url: str | None = None,
) -> NetworkUrlSafetyResult:
    normalized_hostname = _normalize_hostname(hostname)
    result_url = str(url or hostname or "").strip()
    if not normalized_hostname:
        return NetworkUrlSafetyResult(False, result_url, "missing_url_host", "url host is required")
    if normalized_hostname in _BLOCKED_HOSTNAMES or normalized_hostname.endswith(".localhost"):
        return NetworkUrlSafetyResult(
            False,
            result_url,
            "blocked_private_url",
            "localhost or metadata host URLs are blocked",
            {"host": normalized_hostname},
        )

    addresses = _literal_addresses(normalized_hostname)
    if addresses is None:
        resolve = resolver or _default_address_resolver
        try:
            records = await resolve(normalized_hostname, port)
        except Exception as exc:
            return NetworkUrlSafetyResult(
                False,
                result_url,
                "url_dns_resolution_failed",
                "url host DNS resolution failed",
                {"host": normalized_hostname, "exception_type": type(exc).__name__},
            )
        addresses = _coerce_resolved_addresses(records)
    return _resolved_address_result(result_url, normalized_hostname, addresses)


async def validate_public_http_url(
    url: str,
    *,
    resolver: AddressResolver | None = None,
) -> NetworkUrlSafetyResult:
    normalized = str(url or "").strip()
    if not normalized:
        return NetworkUrlSafetyResult(False, normalized, "missing_url", "url is required")

    try:
        parsed = urlparse(normalized)
        port = parsed.port
    except ValueError:
        return NetworkUrlSafetyResult(False, normalized, "invalid_url", "url is invalid")

    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_HTTP_SCHEMES:
        return NetworkUrlSafetyResult(
            False,
            normalized,
            "blocked_url_scheme",
            f"only http/https URLs are allowed, got: {parsed.scheme or '<empty>'}",
            {"scheme": parsed.scheme},
        )
    if parsed.username is not None or parsed.password is not None:
        return NetworkUrlSafetyResult(
            False,
            normalized,
            "blocked_url_credentials",
            "URLs containing embedded credentials are blocked",
        )

    hostname = _normalize_hostname(parsed.hostname)
    return await resolve_public_host_addresses(
        hostname,
        port or (443 if scheme == "https" else 80),
        resolver=resolver,
        url=normalized,
    )


class PublicAddressNetworkBackend(httpcore.AsyncNetworkBackend):
    """Resolve once at connect time, validate every answer, then connect to a pinned IP.

    HTTP/TLS still carries the original URL hostname through httpcore, so certificate
    verification and SNI remain hostname-based while the TCP destination cannot be
    changed by a second resolver lookup between validation and connect.
    """

    def __init__(
        self,
        *,
        resolver: AddressResolver | None = None,
        backend: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        self._resolver = resolver
        self._backend = backend or AutoBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        result = await resolve_public_host_addresses(
            host,
            port,
            resolver=self._resolver,
            url=f"tcp://{host}:{port}",
        )
        if not result.ok:
            raise PublicNetworkAddressError(result)

        last_error: Exception | None = None
        for address in result.resolved_addresses:
            try:
                return await self._backend.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as exc:
                last_error = exc
        if last_error is not None:
            raise last_error
        raise PublicNetworkAddressError(
            NetworkUrlSafetyResult(
                False,
                f"tcp://{host}:{port}",
                "url_dns_resolution_failed",
                "url host did not resolve to a usable IP address",
                {"host": host},
            )
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        return await self._backend.connect_unix_socket(path, timeout=timeout, socket_options=socket_options)

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


class PublicNetworkAsyncHTTPTransport(httpx.AsyncHTTPTransport):
    """HTTPX transport with connection-time public-address pinning."""

    def __init__(self, *, resolver: AddressResolver | None = None, **kwargs: Any) -> None:
        kwargs["trust_env"] = False
        super().__init__(**kwargs)
        pool = getattr(self, "_pool", None)
        if pool is None or not hasattr(pool, "_network_backend"):
            raise RuntimeError("httpx/httpcore transport does not expose the required network backend boundary")
        pool._network_backend = PublicAddressNetworkBackend(resolver=resolver)  # type: ignore[attr-defined]
