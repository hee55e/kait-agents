"""World-owned Jina adapter: inspect the upstream envelope before publishing evidence.

The generic UTCP text path cannot preserve target status, challenge metadata or
Retry-After. This adapter sends a fixed GET to Jina, never arbitrary headers.
Provider contract: https://github.com/jina-ai/reader#readme
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, replace
from time import monotonic
from urllib.parse import unquote, unquote_plus, urlsplit, urlunsplit

import httpx

from .coordination import CoordinationError, ReadCoordinator
from .output import utc_now_iso

MAX_CHARS = 250_000
# A deliberate public read should fit a full article page. The previous 20k
# default silently halved long guides (Prydwen character pages run ~38k), which
# made "truncated: true" the normal outcome instead of the exception.
DEFAULT_MAX_CHARS = 50_000
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_FORMATS = {"markdown", "text", "html", "screenshot"}
_SENSITIVE_QUERY = re.compile(
    r"(?:^|[-_])(?:sig(?:nature)?|key|token|auth(?:orization)?|credential|password|secret|session(?:id)?|policy|jwt)(?:$|[-_])"
    r"|^(?:expires?|x-amz-.*|x-goog-.*|keypairid|awsaccesskeyid|googleaccessid|accesskey|apikey|access_token|authToken|code)$",
    re.I,
)
_LINK = re.compile(r"(?:https?://|(?<![\w:])//)[^\s<>\"'`\]\)]+", re.I)
_LOGIN_PATH = re.compile(r"(?:^|/)(?:login|log-in|log_in|signin|sign-in|sign_in|sso|oauth2?/authorize)(?:/|$)", re.I)
_CHALLENGE_TITLE = re.compile(r"^(?:just a moment\b|attention required\b|captcha\b|security check\b|access verification\b|verify (?:you are|that you are) human\b|로봇이 아닙니다|자동입력 방지)", re.I)
_CHALLENGE_BODY = re.compile(r"\b(?:verify (?:that )?you are (?:a )?human|please (?:complete|solve|enter) (?:the )?captcha|checking your browser before accessing|enable javascript and cookies to continue|unusual traffic from your computer network|press (?:and hold|& hold) to confirm you are human)\b|\b(?:cf-chl-|/cdn-cgi/challenge-platform/)|로봇이 아님을 확인|자동입력 방지 문자를 입력", re.I)
_TARGET_ERROR = re.compile(r"target (?:url|site) (?:returned (?:error )?|responded with )(\d{3})\b", re.I)


class ReaderError(ValueError):
    def __init__(self, code: str, message: str, **detail: object) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ReaderOptions:
    max_chars: int
    timeout_ms: int
    respond_with: str | None
    token_budget: int | None
    no_cache: bool


def reader_options(request: Mapping[str, object], options: Mapping[str, object]) -> ReaderOptions:
    def value(key: str) -> object:
        return options.get(key, request.get(key))

    def integer(key: str, default: int | None, maximum: int) -> int | None:
        raw = value(key)
        if raw is None:
            return default
        if type(raw) is not int or not 1 <= raw <= maximum:
            raise ReaderError("invalid_reader_option", f"{key} must be an integer from 1 to {maximum}.")
        return raw

    mode = value("respond_with")
    fmt = request.get("format")
    if mode is None and fmt is not None:
        mode = fmt
    if mode is not None and (not isinstance(mode, str) or mode not in _FORMATS):
        raise ReaderError("invalid_reader_option", "respond_with must be markdown, text, html, or screenshot.")
    if mode is not None and fmt is not None and fmt != mode:
        raise ReaderError("invalid_reader_option", "format and respond_with must agree.")
    no_cache = value("no_cache")
    if no_cache is not None and type(no_cache) is not bool:
        raise ReaderError("invalid_reader_option", "no_cache must be boolean.")
    return ReaderOptions(integer("max_chars", DEFAULT_MAX_CHARS, MAX_CHARS), integer("timeout_ms", 30_000, 180_000), mode,
                         integer("token_budget", None, 2_000_000), no_cache is True)


def _has_sensitive_query(query: str) -> bool:
    return any(_SENSITIVE_QUERY.search(unquote_plus(field.partition("=")[0])) for field in re.split(r"[&;]", query))


def redact_url(url: str) -> str:
    # Never echo URL userinfo or fragments. Mask the entire signed query so
    # aliases, duplicate fields and unsigned parts cannot reconstruct it.
    try:
        parts = urlsplit(url)
        host = parts.netloc.rsplit("@", 1)[-1]
        query = "[REDACTED]" if _has_sensitive_query(parts.query) else parts.query
        return urlunsplit((parts.scheme, host, parts.path, query, ""))
    except ValueError:
        return "[REDACTED URL]"


def redact_links(text: str) -> str:
    return _LINK.sub(lambda m: redact_url(m[0]) if ("@" in m[0] or "?" in m[0] or "#" in m[0]) else m[0], text)


def public_read_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        if re.search(r"[\x00-\x20\\\x7f]", url) or parts.username is not None or parts.password is not None:
            raise ValueError
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError
        if _has_sensitive_query(parts.query):
            raise ReaderError("signed_url_not_supported", "Signed or credential-bearing URLs are not sent to public readers.")
        if _LOGIN_PATH.search(unquote(parts.path)):
            raise ReaderError("login_required", "Login pages belong in the visible browser.")
        return str(httpx.URL(urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))))
    except ReaderError:
        raise
    except (ValueError, httpx.InvalidURL) as exc:
        raise ReaderError("invalid_url", "A public absolute HTTP(S) URL without user information is required.") from exc


def check_page(*, status: int | None, title: str, body: str, warning: str, final_url: str) -> None:
    # Explicit upstream target status takes precedence (e.g. Reddit 403 inside 200).
    target_error = _TARGET_ERROR.search(warning)
    if target_error:
        status = int(target_error[1])
    if status in (403, 412):
        raise ReaderError("blocked_by_target", "The target rejected the public read.", target_status=status, retryable=False)
    if status == 401:
        raise ReaderError("login_required", "The target requires authentication; use the visible browser if needed.")
    if status == 429:
        raise ReaderError("rate_limited", "The target rate-limited the public read.", target_status=status)
    title = title.strip().lstrip("# ")
    plain_leading = re.sub(r"<[^>]*>", " ", body[:2400]).lstrip("# \t\n\r")
    # Check the title, provider warning, and challenge fingerprints rather than
    # treating any article that mentions the word CAPTCHA as an interstitial.
    if (_CHALLENGE_TITLE.search(title) or _CHALLENGE_TITLE.search(plain_leading)
            or re.search(r"(?im)^\s*#{0,6}\s*(?:just a moment[.!…]*|captcha)\s*$", plain_leading)
            or re.search(r"\b(?:captcha|challenge)\b", warning, re.I)
            or ((len(body) < 18_000 or not title) and _CHALLENGE_BODY.search(plain_leading))
            or re.search(r"\b(?:cf-chl-|/cdn-cgi/challenge-platform/)", body[:12_000], re.I)):
        raise ReaderError("captcha_detected", "The target returned a verification challenge, not the requested document.", retryable=False)
    if (_LOGIN_PATH.search(unquote(urlsplit(redact_url(final_url)).path))
            or re.fullmatch(r"(?:sign in|log in|login|로그인)(?:\s*[|\-–—:]\s*.*)?", title, re.I)):
        raise ReaderError("login_required", "The target returned a login gate; use the visible browser if needed.")
    if status and status >= 400:
        raise ReaderError("target_http_error", "The target returned an HTTP error, not a document.", target_status=status)


@dataclass(frozen=True)
class ReaderDocument:
    title: str
    final_url: str
    content: str
    content_type: str
    retrieved_at: str
    tokens: int | None = None
    warnings: tuple[dict[str, object], ...] = ()
    cached_across_workers: bool = False


async def _parse(payload: object, *, url: str, mode: str | None) -> ReaderDocument:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise ReaderError("reader_invalid_response", "Jina did not return a document envelope.")

    def text(key: str) -> str:
        value = data.get(key)
        return value if isinstance(value, str) else ""

    final = text("finalUrl") or text("url") or url
    try:
        parts = urlsplit(final)
        if parts.scheme not in {"https", "http"} or not parts.hostname or parts.username is not None:
            final = url
    except ValueError:
        final = url
    body, title, warning = text("content"), text("title"), text("warning")
    raw_status = data.get("httpStatus")
    status = int(raw_status) if type(raw_status) is int or (isinstance(raw_status, str) and raw_status.isdecimal() and len(raw_status) == 3) else None
    check_page(status=status, title=title, body=body, warning=warning, final_url=final)
    if mode == "screenshot":
        body = await _materialize_capture(text("screenshotUrl"))
    if not body.strip():
        raise ReaderError("empty_document_extracted", "Jina returned no readable body for the selected format.")
    usage = data.get("usage")
    tokens = usage.get("tokens") if isinstance(usage, dict) else None
    warnings = ({"code": "reader_provider_warning", "message": redact_links(warning)[:500]},) if warning else ()
    return ReaderDocument(redact_links(title), redact_url(final), redact_links(body), mode or "markdown", utc_now_iso(),
                          tokens if type(tokens) is int and tokens >= 0 else None, warnings)


async def _materialize_capture(url: str) -> str:
    # Jina returns a signed GCS URL, not a public image. Admit only its known
    # screenshot bucket; download without forwarding Authorization or logging
    # the request URL, and publish only the managed raster reference.
    from io import BytesIO

    from PIL import Image
    from kait_os_main.core.common.network_url_safety import PublicNetworkAsyncHTTPTransport
    from kait_os_main.services.assets.ingest import CoreConfig

    try:
        parts = urlsplit(url)
        if (parts.scheme, parts.netloc) != ("https", "storage.googleapis.com") or not re.fullmatch(
            r"/reader-6b7dc\.appspot\.com/screenshots/[A-Za-z0-9_./%-]+", parts.path
        ) or any(segment in {".", ".."} for segment in unquote(parts.path).split("/")) or parts.fragment:
            raise ValueError
        raw = bytearray()
        async with asyncio.timeout(15):
            async with PublicNetworkAsyncHTTPTransport() as transport:
                response = await transport.handle_async_request(httpx.Request("GET", url))
                try:
                    if response.status_code != 200:
                        raise ValueError
                    async for chunk in response.aiter_bytes():
                        if len(raw) + len(chunk) > MAX_RESPONSE_BYTES:
                            raise ValueError
                        raw.extend(chunk)
                finally:
                    await response.aclose()
        payload = bytes(raw)
        with Image.open(BytesIO(payload), formats=["PNG", "JPEG", "WEBP"]) as image:
            if image.width * image.height > 20_000_000:
                raise ValueError
            ext = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}[image.format]
            image.verify()
        name = f"{uuid.uuid4().hex}.{ext}"
        directory = CoreConfig.FILES_DIR / "world-captures"

        def publish() -> None:
            directory.mkdir(parents=True, exist_ok=True)
            temporary = directory / f".{name}.tmp"
            try:
                temporary.write_bytes(payload)
                temporary.replace(directory / name)
            finally:
                temporary.unlink(missing_ok=True)

        await asyncio.to_thread(publish)
        return f"/files/world-captures/{name}"
    except Exception:
        raise ReaderError("reader_screenshot_unshareable", "Jina's capture could not be safely materialized.") from None


class SessionReadCache:
    """Bounded singleflight cache shared by each public read stage."""

    def __init__(self, coordinator: ReadCoordinator | None = None, *, stage: str = "jina") -> None:
        self._coordinator = coordinator
        self._stage = stage
        self._cache: OrderedDict[tuple[str, str, str], tuple[ReaderOptions, ReaderDocument | ReaderError]] = OrderedDict()
        self._pending: dict[tuple[str, str, str], tuple[ReaderOptions, asyncio.Task]] = {}

    async def read(self, url: str, options: ReaderOptions, *, scope: tuple[str, str] | None,
                   fetch: Callable[[], Awaitable[ReaderDocument]]) -> tuple[ReaderDocument, bool]:
        cache_key = (*scope, url) if scope else None
        if cache_key is None:
            return await fetch(), False
        cached = self._cache.get(cache_key)
        if cached:
            self._cache.move_to_end(cache_key)
            original, result = cached
            return self._reuse(original, options, result), True
        pending = self._pending.get(cache_key)
        if pending:
            original, task = pending
            return self._reuse(original, options, await asyncio.shield(task)), True
        task = asyncio.create_task(self._store(cache_key, options, fetch))
        self._pending[cache_key] = (options, task)
        result = self._reuse(options, options, await asyncio.shield(task))
        return result, result.cached_across_workers

    @staticmethod
    def _reuse(original: ReaderOptions, options: ReaderOptions, result: ReaderDocument | ReaderError) -> ReaderDocument:
        if isinstance(result, ReaderError):
            # Return a new error: cached exceptions must not retain request frames.
            raise ReaderError(result.code, str(result), **result.detail)
        if (original.respond_with or "markdown") != (options.respond_with or "markdown"):
            raise ReaderError("reader_cached_format_mismatch", "This session already read the URL in another format; no second upstream request was sent.")
        if options.token_budget is not None and original.token_budget != options.token_budget:
            if result.tokens is None or result.tokens > options.token_budget:
                raise ReaderError("reader_token_budget_exceeded", "The cached document cannot satisfy the requested token budget.")
        return result

    async def _store(self, key: tuple[str, str, str], options: ReaderOptions, fetch: Callable[[], Awaitable[ReaderDocument]]) -> ReaderDocument | ReaderError:
        try:
            if self._coordinator is not None:
                return await self._shared_fetch(key, options, fetch)
            result = await self._fetch(fetch)
            self._cache[key] = (options, result)
            self._cache.move_to_end(key)
            while len(self._cache) > 128:
                self._cache.popitem(last=False)
            return result
        except CoordinationError:
            return ReaderError("reader_coordination_unavailable", "The shared World read queue is unavailable; no bypass was attempted.")
        except ReaderError as exc:
            return ReaderError(exc.code, str(exc), **exc.detail)
        finally:
            self._pending.pop(key, None)

    @staticmethod
    async def _fetch(fetch: Callable[[], Awaitable[ReaderDocument]]) -> ReaderDocument | ReaderError:
        try:
            result = await fetch()
        except ReaderError as exc:
            return ReaderError(exc.code, str(exc), **exc.detail)
        return replace(result, content=result.content[:MAX_CHARS + 1]) if len(result.content) > MAX_CHARS else result

    async def _shared_fetch(self, key, options, fetch):
        coordinator = self._coordinator
        assert coordinator is not None
        user_id, session_id, url = key
        digest = coordinator.key(self._stage, (user_id, session_id), url)
        owner = uuid.uuid4().hex
        # Cross-worker wait is bounded even if the owner process vanished.
        try:
            async with asyncio.timeout(2 * options.timeout_ms / 1000 + 65):
                while True:
                    status, payload = await coordinator.claim_read(digest, owner)
                    if status != "waiting":
                        break
                    await asyncio.sleep(0.2)
        except TimeoutError:
            return ReaderError("reader_queue_timeout", "Another worker still owns this session's read.")
        if status == "cached":
            original = ReaderOptions(**payload["options"])
            result = (ReaderError(**payload["error"]) if "error" in payload else ReaderDocument(**payload["document"]))
            return replace(self._reuse(original, options, result), cached_across_workers=True)
        try:
            result = await self._fetch(fetch)
            record = ({"error": {"code": result.code, "message": str(result), **result.detail}}
                      if isinstance(result, ReaderError) else {"document": asdict(result)})
            await coordinator.finish_read(digest, owner, {"options": asdict(options), **record})
            return result
        except BaseException:
            await coordinator.abandon_read(digest, owner)
            raise


class JinaReader:
    """One service-owned upstream queue; no cross-account result reuse."""

    def __init__(self, coordinator: ReadCoordinator | None = None) -> None:
        self._coordinator = coordinator
        self._slots = asyncio.Semaphore(3)
        self._anonymous_starts: deque[float] = deque()
        self._cache = SessionReadCache(coordinator)

    async def read(self, url: str, options: ReaderOptions, *, api_key: str | None, scope: tuple[str, str] | None) -> tuple[ReaderDocument, bool]:
        return await self._cache.read(url, options, scope=scope, fetch=lambda: self._retrieve(url, options, api_key))

    async def _retrieve(self, url: str, options: ReaderOptions, api_key: str | None) -> ReaderDocument:
        # ``timeout_ms`` is the total wall-clock budget for this read, not a
        # per-attempt value. A retry may only spend what is left of it, so a
        # 30s request can never turn into a 90s block.
        deadline = monotonic() + max(1.0, options.timeout_ms / 1000)
        for attempt in range(2):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ReaderError("reader_timeout", "Jina timed out after the bounded timeout policy.")
            timeout_s = max(1, int(remaining))
            token = None
            local_slot = False
            try:
                try:
                    async with asyncio.timeout(remaining):
                        if self._coordinator:
                            token = await self._coordinator.acquire(anonymous=not api_key)
                        else:
                            await self._slots.acquire()
                            local_slot = True
                            if not api_key:
                                await self._admit_anonymous()
                except TimeoutError:
                    raise ReaderError("reader_queue_timeout", "Jina's request queue is busy.") from None
                try:
                    return await self._request(url, options, api_key, timeout_s, deadline=deadline)
                except (TimeoutError, httpx.TimeoutException):
                    # Never inflate the caller's budget: retry only while the
                    # original ``timeout_ms`` deadline still has a full second.
                    if attempt or deadline - monotonic() < 1:
                        raise ReaderError("reader_timeout", "Jina timed out after the bounded timeout policy.") from None
            except CoordinationError:
                raise ReaderError("reader_coordination_unavailable", "The shared Jina queue is unavailable; no bypass was attempted.") from None
            finally:
                if local_slot:
                    self._slots.release()
                if token:
                    try:
                        await self._coordinator.release(token)
                    except CoordinationError:
                        # The lease expires automatically; never bypass the queue.
                        pass
        raise AssertionError("unreachable")

    async def _admit_anonymous(self) -> None:
        while True:
            now = monotonic()
            while self._anonymous_starts and self._anonymous_starts[0] <= now - 60:
                self._anonymous_starts.popleft()
            if len(self._anonymous_starts) < 20:
                self._anonymous_starts.append(now)
                return
            await asyncio.sleep(max(0.001, self._anonymous_starts[0] + 60 - now))

    async def _request(self, url: str, options: ReaderOptions, api_key: str | None, timeout_s: int, *, deadline: float | None = None) -> ReaderDocument:
        headers = {"Accept": "application/json", "X-Timeout": str(timeout_s)}
        if options.respond_with:
            headers["X-Respond-With"] = options.respond_with
        if options.token_budget is not None:
            headers["X-Token-Budget"] = str(options.token_budget)
        if options.no_cache:
            headers["X-No-Cache"] = "true"
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        body = bytearray()
        # The transport grace may never extend past the caller's deadline: the
        # declared budget is a hard ceiling, not a hint.
        hard_timeout = timeout_s + 2
        if deadline is not None:
            hard_timeout = max(0.1, min(hard_timeout, deadline - monotonic()))
        try:
            async with asyncio.timeout(hard_timeout):
                async with httpx.AsyncClient(timeout=hard_timeout, follow_redirects=False, trust_env=False) as client:
                    async with client.stream("GET", f"https://r.jina.ai/{url}", headers=headers) as response:
                        status = response.status_code
                        if status == 429:
                            raw_retry = response.headers.get("retry-after", "").strip()
                            retry = raw_retry if re.fullmatch(r"\d{1,10}|[a-zA-Z0-9,: ]{10,45} GMT", raw_retry) else None
                            raise ReaderError("rate_limited", "Jina rate-limited the request.", retry_after=retry)
                        if status in (408, 504):
                            raise TimeoutError
                        if status in (403, 412):
                            raise ReaderError("blocked_by_target", "The public read was rejected.", target_status=status, retryable=False)
                        if 300 <= status < 400:
                            raise ReaderError("reader_unexpected_redirect", "Jina returned an unexpected redirect; it was not followed.")
                        async for chunk in response.aiter_bytes():
                            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                                raise ReaderError("reader_response_too_large", "Jina's response exceeded the bounded transport size.")
                            body.extend(chunk)
        except httpx.TimeoutException:
            raise
        except (httpx.HTTPError, UnicodeError):
            raise ReaderError("reader_transport_error", "Jina could not be reached.") from None
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError):
            check_page(status=None, title="", body=body[:12_000].decode("utf-8", "replace"), warning="", final_url=url)
            if status >= 400:
                raise ReaderError("reader_http_error", "Jina returned an HTTP error.", status=status) from None
            raise ReaderError("reader_invalid_response", "Jina did not return valid JSON.") from None
        if status >= 400:
            if isinstance(payload, dict):
                message = payload.get("message")
                if isinstance(message, str):
                    check_page(status=None, title="", body=message, warning=message, final_url=url)
                if options.token_budget is not None and re.search(r"token.?budget|exceed.{0,35}tokens", str(message or ""), re.I):
                    raise ReaderError("reader_token_budget_exceeded", "Jina rejected an over-budget response.")
            raise ReaderError("reader_http_error", "Jina returned an HTTP error.", status=status)
        return await _parse(payload, url=url, mode=options.respond_with)
