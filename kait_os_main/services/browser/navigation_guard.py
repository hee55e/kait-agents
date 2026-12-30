from __future__ import annotations

import ipaddress
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from kait_os_main.contracts.browser import BrowserPolicyContract
from kait_os_main.core.common.network_url_safety import (
    is_blocked_network_address,
    resolve_public_host_addresses,
)
from kait_os_main.core.common.sensitive_file_source import is_sensitive_upload_source

_SAFE_NON_NETWORK_URLS = frozenset({"about:blank"})
_ALLOWED_NETWORK_SCHEMES = frozenset({"http", "https"})
_ALLOWED_LOCAL_FILE_SCHEME = "file"
_ALLOWED_DATA_SCHEME = "data"
_MAX_DATA_URL_LENGTH = 2 * 1024 * 1024
_METADATA_HOSTNAMES = frozenset({
    "metadata.google.internal",
    "metadata.google.internal.",
})
_LOCALHOST_HOSTNAMES = frozenset({"localhost", "localhost."})

_TRUSTED_PRIVATE_IPV4_NETWORKS = tuple(
    ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)

_DECIMAL_IPV4_SHORTHAND_PATTERN = re.compile(r"^(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){1,2}$")

AddressResolver = Callable[[str, int], Awaitable[Iterable[object]]]


# Not frozen/slotted: exceptions must accept traceback/context assignment by the
# runtime and contextlib (a frozen slotted dataclass raises TypeError there).
@dataclass(eq=False)
class BrowserNavigationGuardViolation(PermissionError):
    """Canonical browser navigation guard failure."""

    message: str
    url: str
    reason: str
    error_code: str = "browser_navigation_guard_blocked"
    details: dict[str, str] = field(default_factory=dict)

    def __str__(self) -> str:
        return self.message

    def to_payload(self) -> dict[str, str]:
        payload = {
            "error": self.message,
            "error_code": self.error_code,
            "url": self.url,
            "reason": self.reason,
        }
        payload.update(self.details)
        return payload


@dataclass(frozen=True, slots=True)
class BrowserNavigationRouteDecision:
    """Canonical route/interception preflight decision for browser navigation guard hooks."""

    allowed: bool
    url: str
    reason: str
    error_code: str = "browser_navigation_guard_blocked"
    details: dict[str, str] = field(default_factory=dict)

    def to_payload(self) -> dict[str, str | bool]:
        payload: dict[str, str | bool] = {
            "allowed": self.allowed,
            "url": self.url,
            "reason": self.reason,
        }
        if not self.allowed:
            payload["error_code"] = self.error_code
        payload.update(self.details)
        return payload


def _detail_payload(details: Mapping[str, object] | None = None) -> dict[str, str]:
    return {str(key): str(value) for key, value in dict(details or {}).items() if value is not None}


def _raise(url: str, reason: str, message: str, *, details: Mapping[str, object] | None = None) -> None:
    raise BrowserNavigationGuardViolation(message=message, url=url, reason=reason, details=_detail_payload(details))


def _normalized_hostname(hostname: str | None) -> str:
    return (hostname or "").strip().lower()


def _strip_ipv6_zone(hostname: str) -> str:
    return hostname.split("%", 1)[0]


def _parse_decimal_ipv4_shorthand(hostname: str) -> ipaddress.IPv4Address | None:
    """Parse browser-compatible two/three-part decimal IPv4 without octal/hex/integer forms."""

    if not _DECIMAL_IPV4_SHORTHAND_PATTERN.fullmatch(hostname):
        return None
    parts = tuple(int(part, 10) for part in hostname.split("."))
    if len(parts) == 2:
        first, tail = parts
        if first > 0xFF or tail > 0xFFFFFF:
            return None
        value = (first << 24) | tail
    elif len(parts) == 3:
        first, second, tail = parts
        if first > 0xFF or second > 0xFF or tail > 0xFFFF:
            return None
        value = (first << 24) | (second << 16) | tail
    else:
        return None
    return ipaddress.IPv4Address(value)


def _parse_ip_literal(hostname: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not hostname:
        return None
    normalized = _strip_ipv6_zone(hostname)
    try:
        return ipaddress.ip_address(normalized)
    except ValueError:
        return _parse_decimal_ipv4_shorthand(normalized)


def _is_loopback_hostname(hostname: str) -> bool:
    return hostname in _LOCALHOST_HOSTNAMES or hostname.endswith(".localhost")



def _is_trusted_private_ipv4(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return whether an explicit literal is inside the narrowly trusted RFC1918 set."""

    return isinstance(ip, ipaddress.IPv4Address) and any(ip in network for network in _TRUSTED_PRIVATE_IPV4_NETWORKS)


# Schemes a caller may legitimately type without ``//``; adding one would be wrong.
_KNOWN_URL_SCHEMES = frozenset(
    {"about", "blob", "chrome", "chrome-extension", "data", "devtools", "file", "javascript",
     "mailto", "tel", "view-source", "ws", "wss"}
)
# A host label: letters/digits/hyphen, not starting or ending with a hyphen.
_HOST_LABEL_PATTERN = re.compile(r"^(?!-)[A-Za-z0-9-]{1,63}(?<!-)$")
_ALPHABETIC_TLD_PATTERN = re.compile(r"^[A-Za-z]{2,63}$")
_HOST_PORT_PATTERN = re.compile(r"^(?P<host>\[[0-9A-Fa-f:.%]+\]|[^/?#\s@]+?)(?::(?P<port>\d{1,5}))?(?P<rest>[/?#].*)?$")


def _looks_like_hostname(hostname: str) -> bool:
    """Whether this text is a host a browser address bar would navigate to."""

    if not hostname or "@" in hostname or " " in hostname:
        return False
    if hostname.startswith("[") and hostname.endswith("]"):
        return _parse_ip_literal(hostname[1:-1]) is not None
    if _parse_ip_literal(hostname) is not None:
        return True
    if _is_loopback_hostname(hostname):
        return True
    labels = hostname.rstrip(".").split(".")
    if len(labels) < 2 or not all(_HOST_LABEL_PATTERN.fullmatch(label) for label in labels):
        return False
    return bool(_ALPHABETIC_TLD_PATTERN.fullmatch(labels[-1]))


def _scheme_for_host(hostname: str) -> str:
    """Local/private hosts are served over http; everything else gets https.

    This mirrors what Chrome's omnibox does, and it is deliberately the only
    choice this function makes: it never invents ``file://``, so the Tool Gate's
    file-URL check (which runs on the caller's raw arguments) cannot be bypassed
    by typing a Windows path.
    """

    bare = hostname[1:-1] if hostname.startswith("[") and hostname.endswith("]") else hostname
    if _is_loopback_hostname(bare):
        return "http"
    ip = _parse_ip_literal(bare)
    if ip is not None and (ip.is_loopback or _is_trusted_private_ipv4(ip)):
        return "http"
    return "https"


def fixup_public_navigation_url(raw: object) -> str | None:
    """Add the scheme a browser address bar would add, or leave the text alone.

    Only ``http``/``https`` are ever added, and only to something that already
    looks like a host. Anything else is returned unchanged so the navigation
    guard - which stays strict - produces its own error instead of this function
    guessing what the caller meant.
    """

    if not isinstance(raw, str):
        return None
    candidate = raw.strip()
    if not candidate or "://" in candidate:
        return None
    if candidate.startswith("//"):
        return f"https:{candidate}"
    scheme, separator, _ = candidate.partition(":")
    if separator and scheme.lower() in _KNOWN_URL_SCHEMES:
        return None
    # A Windows drive letter ("C:/x") is a path, not a scheme and not a host.
    if separator and len(scheme) == 1 and scheme.isalpha():
        return None
    match = _HOST_PORT_PATTERN.match(candidate)
    if match is None:
        return None
    hostname = match.group("host").lower()
    if not _looks_like_hostname(hostname):
        return None
    port = match.group("port")
    if port is not None and not 1 <= int(port) <= 65535:
        return None
    return f"{_scheme_for_host(hostname)}://{candidate}"


def _is_blocked_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_loopback: bool = False,
    allow_trusted_private_ipv4: bool = False,
) -> bool:
    if allow_loopback and ip.is_loopback:
        return False
    if allow_trusted_private_ipv4 and _is_trusted_private_ipv4(ip):
        return False
    return is_blocked_network_address(ip)


def _iter_resolved_ips(resolved_ips: Iterable[str] | str | None) -> tuple[str, ...]:
    if resolved_ips is None:
        return ()
    if isinstance(resolved_ips, str):
        return (resolved_ips,)
    return tuple(str(value) for value in resolved_ips if str(value).strip())


def _assert_resolved_ips_allowed(
    raw_url: str,
    resolved_ips: Iterable[str] | str | None,
    *,
    reason_prefix: str,
    allow_loopback: bool = False,
    allow_trusted_private_ipv4: bool = False,
) -> None:
    for value in _iter_resolved_ips(resolved_ips):
        ip_literal = _parse_ip_literal(value.strip())
        if ip_literal is None:
            _raise(
                raw_url,
                f"{reason_prefix}_invalid_ip",
                "Browser navigation blocked invalid resolved IP address",
                details={"resolved_ip": value},
            )
        if _is_blocked_ip(
            ip_literal,
            allow_loopback=allow_loopback,
            allow_trusted_private_ipv4=allow_trusted_private_ipv4,
        ):
            _raise(
                raw_url,
                f"{reason_prefix}_private_or_local_ip",
                "Browser navigation blocked private/local resolved IP address",
                details={"resolved_ip": str(ip_literal)},
            )


def _route_details(
    *,
    resource_type: str | None,
    is_main_frame: bool | None,
    request_id: str | None,
    frame_id: str | None,
    extra: Mapping[str, object] | None = None,
) -> dict[str, str]:
    details = _detail_payload(extra)
    normalized_resource_type = str(resource_type or "").strip().lower()
    if normalized_resource_type:
        details["resource_type"] = normalized_resource_type
    if is_main_frame is not None:
        details["is_main_frame"] = "true" if is_main_frame else "false"
    if request_id:
        details["request_id"] = str(request_id)
    if frame_id:
        details["frame_id"] = str(frame_id)
    return details


def _file_url_has_allowed_local_authority(raw_url: str, hostname: str) -> bool:
    parsed = urlsplit(raw_url)
    return not parsed.netloc or hostname in _LOCALHOST_HOSTNAMES


def _assert_data_url_allowed(raw_url: str) -> None:
    if len(raw_url) > _MAX_DATA_URL_LENGTH:
        _raise(
            raw_url,
            "data_url_too_large",
            "Browser navigation blocked data URL exceeding size limit",
            details={"max_length": _MAX_DATA_URL_LENGTH},
        )
    _metadata, separator, _data = raw_url[len(_ALLOWED_DATA_SCHEME) + 1 :].partition(",")
    if not separator:
        _raise(raw_url, "malformed_data_url", "Browser navigation blocked malformed data URL")


def browser_navigation_url_is_explicit_local_target(url: str | None) -> bool:
    """Return whether a user-requested navigation target is local development scope."""

    raw_url = str(url or "").strip()
    if not raw_url or raw_url.lower() in _SAFE_NON_NETWORK_URLS:
        return False
    parsed = urlsplit(raw_url)
    scheme = parsed.scheme.lower()
    hostname = _normalized_hostname(parsed.hostname)
    if scheme == _ALLOWED_LOCAL_FILE_SCHEME:
        return _file_url_has_allowed_local_authority(raw_url, hostname)
    if scheme == _ALLOWED_DATA_SCHEME:
        return False
    if scheme not in _ALLOWED_NETWORK_SCHEMES:
        return False
    if _is_loopback_hostname(hostname):
        return True
    ip_literal = _parse_ip_literal(hostname)
    return bool(
        ip_literal is not None
        and (ip_literal.is_loopback or _is_trusted_private_ipv4(ip_literal))
    )


_DESTINATION_SCOPE_PUBLIC = "public"
_DESTINATION_SCOPE_LOCAL = "local"
_EXPLICIT_SOURCES = frozenset({'explicit_navigation', 'explicit_navigate', 'explicit_tab_new'})


def _local_file_path(url: str) -> Path | None:
    """Never pass a remote share or ambiguous file path to the host resolver."""
    parsed = urlsplit(url)
    if parsed.scheme != 'file' or parsed.netloc.lower() not in {'', *_LOCALHOST_HOSTNAMES}:
        return None
    path = unquote(parsed.path, errors='strict')
    if (not path.startswith('/') or path.startswith('//') or '\\' in path or '\x00' in path
            or '%' in path or '..' in PurePosixPath(path).parts or is_sensitive_upload_source(path)):
        return None
    if re.match(r'^/[A-Za-z]:/', path):
        path = path[1:]
    if ':' in path[2:] or any(part.endswith((' ', '.')) for part in path.split('/') if part):
        return None
    return Path(path)


def _same_local_destination(anchor: str, target: str) -> bool:
    """A network origin is not a file grant, nor a grant for another service."""
    try:
        if not browser_navigation_url_is_explicit_local_target(target):
            return False
        left, right = urlsplit(anchor), urlsplit(target)
        if left.scheme != right.scheme or left.username is not None or right.username is not None:
            return False
        if left.scheme == 'file':
            document, resource = _local_file_path(anchor), _local_file_path(target)
            if not document or not resource:
                return False
            folder = document if left.path.endswith('/') else document.parent
            if not resource.is_relative_to(folder) or (folder == folder.parent and document != resource):
                return False
            resolved = resource.resolve()
            return resolved.is_relative_to(folder.resolve()) and not is_sensitive_upload_source(resolved)
        default = 443 if left.scheme == 'https' else 80
        return (left.hostname == right.hostname and (left.port if left.port is not None else default)
                == (right.port if right.port is not None else default))
    except (ValueError, OSError, RuntimeError):
        return False


@dataclass(frozen=True, slots=True)
class BrowserDestinationScope:
    """The destination class one browser session is allowed to reach.

    A scope is established only by an **explicit navigation request** (the URL a
    caller asked for), never by what a page reports about itself.  That is the
    whole point of this owner: a page can redirect, rewrite its own URL, or push
    history entries, and none of those may widen what the session can reach.

    ``public`` is the default for anything unrecognised, so a missing, malformed
    or page-derived record fails closed instead of granting local access.
    """

    kind: str
    anchor_url: str | None
    source: str

    @property
    def allows_local_targets(self) -> bool:
        return (self.kind == _DESTINATION_SCOPE_LOCAL and self.source in _EXPLICIT_SOURCES
                and isinstance(self.anchor_url, str) and _same_local_destination(self.anchor_url, self.anchor_url))

    def allows_local_url(self, url: str | None) -> bool:
        return bool(self.allows_local_targets and self.anchor_url and url and _same_local_destination(self.anchor_url, url))

    def to_payload(self) -> dict[str, str]:
        return {
            "kind": self.kind,
            "source": self.source,
            "anchor_url": self.anchor_url or "",
        }


def browser_destination_scope_for_explicit_request(
    url: str | None,
    *,
    source: str = "explicit_navigation",
) -> BrowserDestinationScope:
    """Derive the scope a caller's own navigation target selects.

    Local development work is preserved: an explicit ``file://``, loopback or
    trusted RFC1918 target selects the local scope.  Everything else - including
    a public page, an unparseable URL, or ``about:blank`` - selects public, which
    is how a session that was doing local work stops being able to reach local
    targets once it is sent to the open web.
    """

    raw_url = str(url or "").strip()
    try:
        is_local = browser_navigation_url_is_explicit_local_target(raw_url)
    except ValueError:
        is_local = False
    return BrowserDestinationScope(
        kind=_DESTINATION_SCOPE_LOCAL if is_local else _DESTINATION_SCOPE_PUBLIC,
        anchor_url=raw_url or None,
        source=source,
    )


def browser_destination_scope_from_recorded(value: object) -> BrowserDestinationScope:
    """Read a previously recorded scope back, failing closed to public.

    The adapter owns this internal record. Only restore a recognised source
    with a valid local anchor; provenance cannot be inferred from a URL alone.
    """

    if isinstance(value, BrowserDestinationScope):
        value = value.to_payload()
    if isinstance(value, Mapping) and value.get('kind') == _DESTINATION_SCOPE_LOCAL:
        anchor, source = value.get('anchor_url'), value.get('source')
        if isinstance(anchor, str) and isinstance(source, str) and source in _EXPLICIT_SOURCES:
            candidate = browser_destination_scope_for_explicit_request(anchor, source=source)
            if candidate.allows_local_targets:
                return candidate
    return BrowserDestinationScope(kind=_DESTINATION_SCOPE_PUBLIC, anchor_url=None, source="unrecorded")


def record_browser_destination_scope(scope: BrowserDestinationScope) -> dict[str, str]:
    """The session-state representation of a scope decision."""

    return scope.to_payload()


def browser_destination_scope_allows_local_targets(value: object) -> bool:
    """Whether a recorded scope permits local targets; public when unrecorded."""

    return browser_destination_scope_from_recorded(value).allows_local_targets


def assert_browser_navigation_allowed(
    url: str | None,
    policy: BrowserPolicyContract | None = None,
    *,
    resolved_ips: Iterable[str] | str | None = None,
    allow_local_targets: bool = True,
) -> None:
    """Block unsafe browser navigation before it reaches a runtime.

    This guard intentionally avoids public knobs.  It allows ordinary http/https
    URLs, explicit safe non-network about:blank, bounded data: URLs, and
    user-requested top-level local development targets (file://, loopback
    localhost/127/::1, plus explicit RFC1918 IPv4 literals) unless policy
    explicitly disables file URL navigation. It still blocks inline script
    schemes, malformed or unbounded data URLs, remote file authorities,
    metadata/link-local/reserved targets, and public hostnames that DNS-rebind
    to private/local IPs through one canonical owner.
    """

    if policy is not None and not policy.allows_navigation:
        _raise(str(url or ""), "policy_navigation_disabled", "Browser navigation is disabled by policy")
    raw_url = str(url or "").strip()
    if not raw_url:
        _raise(raw_url, "missing_url", "Browser navigation requires a URL")
    if raw_url.lower() in _SAFE_NON_NETWORK_URLS:
        return
    parsed = urlsplit(raw_url)
    scheme = parsed.scheme.lower()
    hostname = _normalized_hostname(parsed.hostname)
    if scheme == _ALLOWED_DATA_SCHEME:
        _assert_data_url_allowed(raw_url)
        return
    if scheme == _ALLOWED_LOCAL_FILE_SCHEME:
        if not _file_url_has_allowed_local_authority(raw_url, hostname):
            _raise(
                raw_url,
                "remote_file_authority",
                "Browser navigation blocked remote file URL authority",
                details={"hostname": hostname},
            )
        if policy is not None and not getattr(policy, "allows_file_url_navigation", True):
            _raise(
                raw_url,
                "policy_file_url_navigation_disabled",
                "Browser navigation blocked file URL by policy",
            )
        if not allow_local_targets:
            _raise(raw_url, "local_file_url", "Browser navigation blocked local file URL in this context")
        if not _same_local_destination(raw_url, raw_url):
            _raise(raw_url, 'unsafe_file_path', 'Browser navigation requires a safe local development file')
        return
    if scheme not in _ALLOWED_NETWORK_SCHEMES:
        _raise(raw_url, "unsupported_scheme", f"Browser navigation blocked unsupported URL scheme: {scheme or '<missing>'}")
    if not hostname:
        _raise(raw_url, "missing_hostname", "Browser navigation blocked URL without a hostname")
    if hostname in _METADATA_HOSTNAMES:
        _raise(raw_url, "metadata_hostname", "Browser navigation blocked metadata hostname")
    hostname_is_loopback = _is_loopback_hostname(hostname)
    if hostname_is_loopback:
        if not allow_local_targets:
            _raise(raw_url, "localhost_hostname", "Browser navigation blocked localhost hostname in this context")
        _assert_resolved_ips_allowed(raw_url, resolved_ips, reason_prefix="dns", allow_loopback=True)
        return
    ip_literal = _parse_ip_literal(hostname)
    if ip_literal is not None:
        if ip_literal.is_loopback:
            if not allow_local_targets:
                _raise(raw_url, "private_or_local_ip", "Browser navigation blocked private/local IP literal in this context")
            _assert_resolved_ips_allowed(raw_url, resolved_ips, reason_prefix="dns", allow_loopback=True)
            return
        if _is_trusted_private_ipv4(ip_literal):
            if not allow_local_targets:
                _raise(raw_url, "private_or_local_ip", "Browser navigation blocked private/local IP literal in this context")
            _assert_resolved_ips_allowed(
                raw_url,
                resolved_ips,
                reason_prefix="dns",
                allow_trusted_private_ipv4=True,
            )
            return
        if _is_blocked_ip(ip_literal):
            _raise(raw_url, "private_or_local_ip", "Browser navigation blocked private/local IP literal")
    _assert_resolved_ips_allowed(raw_url, resolved_ips, reason_prefix="dns")


async def resolve_browser_navigation_addresses(
    url: str | None,
    *,
    resolver: AddressResolver | None = None,
    allow_local_targets: bool = False,
) -> tuple[str, ...]:
    """Resolve browser network targets before runtime dispatch or interception.

    The returned set is suitable for assert_browser_navigation_allowed(...,
    resolved_ips=...). Public targets fail closed when DNS is unavailable. Explicit
    localhost/loopback development targets remain owner-policy controlled.
    """

    raw_url = str(url or "").strip()
    if not raw_url:
        return ()
    parsed = urlsplit(raw_url)
    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_NETWORK_SCHEMES:
        return ()
    hostname = _normalized_hostname(parsed.hostname)
    if not hostname:
        return ()
    ip_literal = _parse_ip_literal(hostname)
    if ip_literal is not None:
        return (str(ip_literal),)
    if allow_local_targets and _is_loopback_hostname(hostname):
        return ("127.0.0.1",)
    result = await resolve_public_host_addresses(
        hostname,
        parsed.port or (443 if scheme == "https" else 80),
        resolver=resolver,
        url=raw_url,
    )
    if not result.ok:
        reason = "dns_resolution_failed" if result.error_code == "url_dns_resolution_failed" else "dns_private_or_local_ip"
        _raise(raw_url, reason, result.error or "Browser navigation blocked unsafe DNS result", details=result.detail)
    return result.resolved_addresses


def evaluate_browser_navigation_route_request(
    url: str | None,
    policy: BrowserPolicyContract | None = None,
    *,
    resource_type: str | None = None,
    is_main_frame: bool | None = None,
    request_id: str | None = None,
    frame_id: str | None = None,
    resolved_ips: Iterable[str] | str | None = None,
    allow_local_targets: bool | None = None,
) -> BrowserNavigationRouteDecision:
    """Return a route/interception decision without requiring public tool knobs.

    Browser runtimes can use this from CDP/Playwright route callbacks for
    top-level, subframe, or subresource request evidence.  The same canonical
    URL/IP/DNS policy is reused, so route-level prevention does not fork a second
    SSRF owner.  Unknown resource type is treated as guardable network evidence.
    """

    raw_url = str(url or "").strip()
    route_context = _route_details(
        resource_type=resource_type,
        is_main_frame=is_main_frame,
        request_id=request_id,
        frame_id=frame_id,
    )
    route_allows_local_target = bool(allow_local_targets)
    try:
        assert_browser_navigation_allowed(
            raw_url,
            policy,
            resolved_ips=resolved_ips,
            allow_local_targets=route_allows_local_target,
        )
    except BrowserNavigationGuardViolation as exc:
        return BrowserNavigationRouteDecision(
            allowed=False,
            url=exc.url,
            reason=f"route_{exc.reason}",
            error_code=exc.error_code,
            details={**route_context, **exc.details},
        )
    return BrowserNavigationRouteDecision(
        allowed=True,
        url=raw_url,
        reason="allowed",
        details=route_context,
    )


def assert_browser_navigation_route_allowed(
    url: str | None,
    policy: BrowserPolicyContract | None = None,
    *,
    resource_type: str | None = None,
    is_main_frame: bool | None = None,
    request_id: str | None = None,
    frame_id: str | None = None,
    resolved_ips: Iterable[str] | str | None = None,
) -> None:
    """Raise the canonical guard violation for unsafe route/interception evidence."""

    decision = evaluate_browser_navigation_route_request(
        url,
        policy,
        resource_type=resource_type,
        is_main_frame=is_main_frame,
        request_id=request_id,
        frame_id=frame_id,
        resolved_ips=resolved_ips,
    )
    if not decision.allowed:
        _raise(
            decision.url,
            decision.reason,
            "Browser navigation route blocked unsafe request target",
            details=decision.details,
        )


def assert_browser_navigation_final_url_allowed(
    requested_url: str | None,
    final_url: str | None,
    policy: BrowserPolicyContract | None = None,
    *,
    redirect_chain: Iterable[str] | None = None,
    final_resolved_ips: Iterable[str] | str | None = None,
    redirect_resolved_ips: Mapping[str, Iterable[str] | str] | None = None,
    allow_local_targets: bool | None = None,
) -> None:
    """Validate redirect-chain/final navigation targets through the canonical guard.

    Runtimes can call this after navigation probes or network interception supply
    concrete redirect/final URL evidence.  This does not add public browser tool
    knobs; it gives runtime-aware layers one SSOT for post-navigation safety
    validation until route-level prevention is implemented.

    ``allow_local_targets`` lets a runtime pass the destination scope it recorded
    for the session.  When omitted, the allowance is derived from the requested
    URL, which is the historical behaviour for callers that have no scope record.
    Passing the recorded scope is what stops a public-scoped session from being
    redirected into host files or the local network.
    """

    requested = str(requested_url or "").strip()
    local_scope = browser_destination_scope_for_explicit_request(requested)
    local_targets_allowed = allow_local_targets is not False and local_scope.allows_local_targets
    for index, redirect_url in enumerate(tuple(redirect_chain or ()), start=1):
        raw_redirect = str(redirect_url or "").strip()
        try:
            assert_browser_navigation_allowed(
                raw_redirect,
                policy,
                resolved_ips=(redirect_resolved_ips or {}).get(raw_redirect),
                allow_local_targets=local_targets_allowed and local_scope.allows_local_url(raw_redirect),
            )
            local_targets_allowed = local_targets_allowed and local_scope.allows_local_url(raw_redirect)
        except BrowserNavigationGuardViolation as exc:
            _raise(
                exc.url,
                f"redirect_chain_{exc.reason}",
                "Browser navigation blocked unsafe redirect target",
                details={
                    "requested_url": requested,
                    "redirect_index": index,
                    **exc.details,
                },
            )
    raw_final = str(final_url or "").strip()
    if not raw_final:
        return
    try:
        assert_browser_navigation_allowed(
            raw_final,
            policy,
            resolved_ips=final_resolved_ips,
            allow_local_targets=local_targets_allowed and local_scope.allows_local_url(raw_final),
        )
    except BrowserNavigationGuardViolation as exc:
        _raise(
            exc.url,
            f"final_url_{exc.reason}",
            "Browser navigation blocked unsafe final URL",
            details={"requested_url": requested, **exc.details},
        )
