"""SIWC OSS account lifecycle for the authenticated Windows-local KAIT owner."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import secrets
import socket
import sys
import time
import webbrowser
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import UUID, uuid4

import httpx

from . import openai_siwc_protocol as wire
from .openai_siwc_protocol import SIWCError
from .openai_siwc_store import SIWCStore

ATTEMPT_TIMEOUT = 300
AVAILABLE_ENV = "KAIT_ENABLE_OPENAI_SIWC_OSS"


def availability() -> str | None:
    from kait_os_main.core.config import Config
    from kait_os_main.core.permissions.capability_profile import get_active_capability_profile

    if (sys.platform != "win32" or get_active_capability_profile().name != "client_local"
            or Config.HOST != "127.0.0.1"):
        return "windows_loopback_client_required"
    if os.environ.get(AVAILABLE_ENV) != "1":
        return "oss_edition_not_enabled"
    return None


@dataclass(frozen=True, repr=False)
class SIWCBinding:
    owner: UUID
    account: UUID


@dataclass(repr=False)
class Attempt:
    owner: UUID
    id: UUID = field(default_factory=uuid4)
    state: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    nonce: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    verifier: str = field(default_factory=lambda: secrets.token_urlsafe(64))
    expires: float = field(default_factory=lambda: time.monotonic() + ATTEMPT_TIMEOUT)
    phase: str = "pending"
    redirect: str = ""
    account_id: UUID | None = None
    error: SIWCError | None = None
    retry_client: str | None = None
    server: asyncio.Server | None = None
    timer: asyncio.TimerHandle | None = None

    def finish(self, phase: str, error: SIWCError | None = None):
        self.phase, self.error = phase, error
        self.state = self.nonce = self.verifier = ""
        if self.server:
            self.server.close()
            self.server = None
        if self.timer:
            self.timer.cancel()
            self.timer = None

    def public(self):
        return {"attempt_id": str(self.id), "state": self.phase,
                "account_id": str(self.account_id) if self.account_id else None,
                "error": self.error.public() if self.error else None, "can_retry": self.retry_client is not None}


class SIWCService:
    def __init__(self, store: SIWCStore, *, http=wire.client, open_browser=webbrowser.open):
        self.store, self.http, self.open_browser = store, http, open_browser
        self.attempts: dict[UUID, Attempt] = {}
        self.lock = asyncio.Lock()

    def _storage(self, operation, *args):
        try:
            return operation(*args)
        except Exception:
            raise SIWCError("credential_store_unavailable") from None

    def _records(self, owner: UUID):
        return self._storage(self.store.read, owner)

    @staticmethod
    def _record(records, account_id: UUID):
        record = records.get(str(account_id))
        if record is None:
            raise SIWCError("account_not_found")
        return record

    def accounts(self, owner: UUID):
        return [{"account_id": key, "display_name": f"{record.get('email') or 'ChatGPT account'} · {key[:8]}",
                 "state": self._account_state(record)} for key, record in self._records(owner).items()]

    @staticmethod
    def _account_state(record):
        if not record.get("access"):
            return "signed_out"
        if not wire.DIRECT_SCOPES.issubset(record["scopes"]):
            return "plan_usage_disabled"
        if record["expires_at"] <= time.time() and not record.get("refresh"):
            return "reauth_required"
        return "connected"

    def _attempt(self, owner: UUID, attempt_id: UUID):
        attempt = self.attempts.get(attempt_id)
        if attempt is None or attempt.owner != owner:
            raise SIWCError("attempt_not_found")
        if attempt.phase in {"pending", "exchanging"} and attempt.expires <= time.monotonic():
            self._expire(attempt)
        return attempt

    @staticmethod
    def _expire(attempt):
        if attempt.phase in {"pending", "exchanging"}:
            attempt.finish("expired", SIWCError("attempt_expired"))

    def status(self, owner: UUID, attempt_id: UUID):
        return self._attempt(owner, attempt_id).public()

    def cancel(self, owner: UUID, attempt_id: UUID):
        attempt = self._attempt(owner, attempt_id)
        if attempt.phase in {"pending", "exchanging"}:
            attempt.finish("cancelled")
        return attempt.public()

    async def start(self, owner: UUID, account_id: UUID | None, *, enable_plan_usage: bool = False,
                    retry_attempt_id: UUID | None = None):
        for key, previous in list(self.attempts.items()):
            if previous.expires + ATTEMPT_TIMEOUT < time.monotonic():
                self._expire(previous)
                del self.attempts[key]
        if len(self.attempts) >= 128 or any(a.owner == owner and a.phase in {"pending", "exchanging"}
                                            for a in self.attempts.values()):
            raise SIWCError("authorization_busy")
        record = self._record(self._records(owner), account_id) if account_id else None
        if enable_plan_usage and record is None:
            raise SIWCError("saved_account_required")
        retry_client = None
        if retry_attempt_id:
            retry = self._attempt(owner, retry_attempt_id)
            if retry.account_id != account_id or retry.phase != "failed" or not retry.retry_client:
                raise SIWCError("attempt_not_retryable")
            retry_client, retry.retry_client = retry.retry_client, None
        host = self._storage(self.store.host)
        attempt = Attempt(owner=owner, account_id=account_id)
        expected_client = record["client_id"] if record else retry_client
        self.attempts[attempt.id] = attempt
        try:
            attempt.server = await asyncio.start_server(
                lambda reader, writer: self._callback(attempt, expected_client, reader, writer),
                host="127.0.0.1", port=0, family=socket.AF_INET, limit=8192, backlog=8,
            )
            if attempt.phase != "pending":
                attempt.server.close()
                attempt.server = None
                return attempt.public()
            port = attempt.server.sockets[0].getsockname()[1]
            attempt.redirect = f"http://127.0.0.1:{port}{wire.CALLBACK_PATH}"
            attempt.timer = asyncio.get_running_loop().call_later(ATTEMPT_TIMEOUT, self._expire, attempt)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(attempt.verifier.encode()).digest()).decode().rstrip("=")
            params = {"client_id": expected_client or wire.DYNAMIC_CLIENT,
                      "ext_agent_host_id": host, "response_type": "code", "redirect_uri": attempt.redirect,
                      "scope": wire.SCOPES, "resource": wire.RESOURCE, "state": attempt.state, "nonce": attempt.nonce,
                      "code_challenge_method": "S256", "code_challenge": challenge}
            if record:
                if record.get("id_token"):
                    params["id_token_hint"] = record["id_token"]
                if record.get("email"):
                    params["login_hint"] = record["email"]
                if enable_plan_usage:
                    params["prompt"] = "consent"
            elif expected_client is None:
                params["agent_name_hint"] = "KAIT"
            opened = await asyncio.wait_for(asyncio.to_thread(self.open_browser, wire.AUTHORIZE + "?" + urlencode(params)), 15)
            if not opened and attempt.phase == "pending":
                attempt.finish("failed", SIWCError("browser_launch_failed"))
        except asyncio.CancelledError:
            attempt.finish("cancelled")
            raise
        except Exception:
            attempt.finish("failed", SIWCError("loopback_or_browser_unavailable"))
        return attempt.public()

    async def _callback(self, attempt, expected_client, reader, writer):
        accepted = False
        try:
            payload = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
            start, *headers = payload.decode("ascii").split("\r\n")
            method, target, version = start.split(" ")
            hosts = [line[5:].strip() for line in headers if line.lower().startswith("host:")]
            uri = urlsplit(target)
            if (version != "HTTP/1.1" or method != "GET" or not target.startswith("/")
                    or hosts != [urlsplit(attempt.redirect).netloc] or uri.scheme or uri.netloc or uri.fragment
                    or uri.path != wire.CALLBACK_PATH or attempt.phase != "pending"
                    or attempt.expires <= time.monotonic()):
                return
            query = parse_qs(uri.query, max_num_fields=20, keep_blank_values=True)
            states = query.get("state", [])
            if len(states) != 1 or not states[0].isascii() or not hmac.compare_digest(states[0], attempt.state):
                return
            # Claim before any await; duplicate requests can never exchange a code.
            attempt.phase = "exchanging"
            if attempt.server:
                attempt.server.close()
            accepted = True
            if any(len(query.get(name, [])) > 1 for name in ("code", "client_id", "error")):
                attempt.finish("failed", SIWCError("invalid_callback"))
            elif "error" in query:
                code = query["error"][0]
                attempt.finish("failed", SIWCError("consent_declined" if code == "access_denied" else "authorization_rejected",
                                                    provider_code=code))
            else:
                await self._complete(attempt, expected_client, query)
        except (TimeoutError, ValueError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            # Never echo query strings, subresources, or details to the browser.
            body = (b"Return to KAIT to see the result." if accepted else b"Invalid callback.")
            status = b"200 OK" if accepted else b"400 Bad Request"
            writer.write(b"HTTP/1.1 " + status + b"\r\nContent-Type: text/plain; charset=utf-8\r\n"
                         b"Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\n"
                         b"Content-Security-Policy: default-src 'none'\r\nConnection: close\r\nContent-Length: "
                         + str(len(body)).encode() + b"\r\n\r\n" + body)
            try:
                await asyncio.wait_for(writer.drain(), 2)
            except (TimeoutError, OSError):
                pass
            finally:
                writer.close()

    async def _complete(self, attempt, expected_client, query):
        returned_client = query.get("client_id", [None])[0]
        client_id = expected_client or returned_client
        code = query.get("code", [None])[0]
        if not wire.issued_client(client_id) or not wire.valid_credential(code) or (returned_client is not None and returned_client != client_id):
            attempt.finish("failed", SIWCError("invalid_callback"))
            return
        try:
            async with self.http() as http:
                body = wire.json_object(await http.post(wire.TOKEN, data={"grant_type": "authorization_code",
                    "client_id": client_id, "code": code, "code_verifier": attempt.verifier,
                    "redirect_uri": attempt.redirect, "resource": wire.RESOURCE}), "code_exchange_failed")
                identity = await wire.verify_identity(http, body.get("id_token"), client_id, attempt.nonce)
            tokens = wire.token_set(body)
            async with self.lock:
                if attempt.phase != "exchanging" or attempt.expires <= time.monotonic():
                    self._expire(attempt)
                    return
                records = self._records(attempt.owner)
                if attempt.account_id:
                    account = str(attempt.account_id)
                    current = self._record(records, attempt.account_id)
                    if current["client_id"] != client_id or current["subject"] != identity["subject"]:
                        raise SIWCError("account_identity_mismatch")
                else:
                    existing = next(((k, r) for k, r in records.items() if r["client_id"] == client_id), None)
                    if existing and existing[1]["subject"] != identity["subject"]:
                        raise SIWCError("account_identity_mismatch")
                    account = existing[0] if existing else str(uuid4())
                records[account] = {**identity, **tokens, "client_id": client_id, "issuer": wire.ISSUER,
                                    "id_token": body["id_token"]}
                self._storage(self.store.write, attempt.owner, records)
                attempt.account_id = UUID(account)
                attempt.finish(self._account_state(records[account]))
        except SIWCError as exc:
            if attempt.phase == "exchanging":
                if exc.code == "code_exchange_failed" and exc.provider_code == "invalid_grant":
                    attempt.retry_client = client_id
                attempt.finish("failed", exc)
        except Exception:
            if attempt.phase == "exchanging":
                attempt.finish("failed", SIWCError("authorization_unavailable"))

    @staticmethod
    def _clear(record):
        record.update(access=None, refresh=None, id_token=None, expires_at=0, scopes=[])

    async def _access(self, http, owner: UUID, account_id: UUID):
        async with self.lock:
            records = self._records(owner)
            record = self._record(records, account_id)
            state = self._account_state(record)
            if state != "connected":
                raise SIWCError(state)
            if record["expires_at"] <= time.time() + 45 and record.get("refresh"):
                try:
                    body = wire.json_object(await http.post(wire.TOKEN, data={"grant_type": "refresh_token",
                        "client_id": record["client_id"], "refresh_token": record["refresh"],
                        "resource": wire.RESOURCE}), "refresh_failed")
                except SIWCError as exc:
                    if exc.provider_code in wire.TERMINAL_REFRESH_ERRORS:
                        self._clear(record)
                        self._storage(self.store.write, owner, records)
                        raise SIWCError("reauth_required", status=exc.status, provider_code=exc.provider_code) from None
                    raise
                record.update(wire.token_set(body, refresh=True))
                # Keep the original validated ID token; a refresh token response has no attempt nonce.
                self._storage(self.store.write, owner, records)
                if self._account_state(record) != "connected":
                    raise SIWCError("plan_usage_disabled")
            return record["access"]

    async def confirm_dispatch(self, owner: UUID, account_id: UUID, expected: str) -> None:
        # A catalog fetch awaited network I/O: sign-out or renewal may have won during it.
        async with self.lock:
            record = self._record(self._records(owner), account_id)
            if (self._account_state(record) != "connected" or record["expires_at"] <= time.time()
                    or not hmac.compare_digest(record["access"], expected)):
                raise SIWCError("account_session_changed")

    async def _catalog(self, http, owner, account_id):
        token = await self._access(http, owner, account_id)
        response = await http.get(wire.RESOURCE + "/models", headers={"Authorization": "Bearer " + token})
        body = wire.json_object(response, "models_unavailable")
        if not isinstance(body.get("models"), list):
            raise SIWCError("invalid_provider_response")
        models, seen = [], set()
        for item in body["models"]:
            if not isinstance(item, dict) or item.get("visibility") != "list":
                continue
            slug, name = item.get("slug"), item.get("display_name")
            if isinstance(slug, str) and 0 < len(slug) <= 200 and isinstance(name, str) and 0 < len(name) <= 320 and slug not in seen:
                models.append({"slug": slug, "display_name": name})
                seen.add(slug)
        return token, models

    async def models(self, owner, account_id):
        try:
            async with self.http() as http:
                token, models = await self._catalog(http, owner, account_id)
                await self.confirm_dispatch(owner, account_id, token)
                return models
        except httpx.HTTPError:
            raise SIWCError("models_unavailable") from None

    async def sign_out(self, owner, account_id):
        async with self.lock:
            records = self._records(owner)
            record = self._record(records, account_id)
            for attempt in self.attempts.values():
                if attempt.owner == owner and attempt.account_id == account_id:
                    self.cancel(owner, attempt.id)
            token = record.get("refresh")
            revocation = "not_applicable"
            if token:
                revocation = "unconfirmed"
                try:
                    async with self.http() as http:
                        metadata = wire.json_object(await http.get(wire.DISCOVERY), "revocation_unavailable")
                        if metadata.get("issuer") == wire.ISSUER and metadata.get("revocation_endpoint") == wire.REVOKE:
                            for attempt_index in range(2):
                                try:
                                    result = await http.post(wire.REVOKE, data={"token": token,
                                        "token_type_hint": "refresh_token", "client_id": record["client_id"]})
                                    if result.status_code == 200 and not result.content:
                                        revocation = "confirmed"
                                        break
                                    if result.status_code < 500:
                                        break
                                except httpx.HTTPError:
                                    pass
                                if attempt_index == 0:
                                    await asyncio.sleep(0.4)
                except (SIWCError, httpx.HTTPError):
                    pass
                finally:
                    self._clear(record)
                    self._storage(self.store.write, owner, records)
            else:
                self._clear(record)
                self._storage(self.store.write, owner, records)
            return {"account_id": str(account_id), "state": "signed_out", "remote_revocation": revocation}


_service: SIWCService | None = None


def get_siwc_service() -> SIWCService:
    from kait_os_main.services.system.app_paths import get_app_data_root

    global _service
    blocked = availability()
    if blocked:
        raise SIWCError(blocked)
    if _service is None:
        try:
            _service = SIWCService(SIWCStore(get_app_data_root() / "provider-oauth" / "openai-siwc"))
        except Exception:
            raise SIWCError("credential_store_unavailable") from None
    return _service
