"""Fixed official wire boundary for the SIWC OSS public client."""
from __future__ import annotations

import hmac
import re
import time
from collections.abc import Mapping

import httpx
from jose import jwt

ISSUER = "https://auth.openai.com"
AUTHORIZE = ISSUER + "/api/accounts/authorize"
TOKEN = ISSUER + "/api/accounts/oauth/token"
JWKS = ISSUER + "/.well-known/jwks.json"
DISCOVERY = ISSUER + "/.well-known/openid-configuration"
REVOKE = ISSUER + "/api/accounts/oauth/revoke"
RESOURCE = "https://api.openai.com/v1"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
DIRECT_SCOPES = {"resource.invoke", "chatgpt.tokens.use.direct"}
DYNAMIC_CLIENT = "dynamic_agent_client"
CALLBACK_PATH = "/auth/callback"
TERMINAL_REFRESH_ERRORS = frozenset({"invalid_grant", "invalid_refresh_token", "token_expired",
                                    "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused"})
ERROR_CODES = TERMINAL_REFRESH_ERRORS | frozenset({
    "invalid_client", "access_denied", "subscription_sharing_user_not_eligible",
    "subscription_sharing_usage_limit_exceeded", "subscription_sharing_usage_unavailable",
    "subscription_sharing_unsupported_capability", "subscription_sharing_route_not_supported",
    "subscription_sharing_invalid_user", "chatpass_v2_scope_not_authorized",
    "chatpass_v2_invalid_authorization_context", "subscription_sharing_user_unavailable",
})


class SIWCError(RuntimeError):
    """Only fixed messages and allowlisted provider codes may leave this boundary."""

    def __init__(self, code: str, *, status: int | None = None, provider_code=None, request_id=None):
        self.code = code
        self.status = status
        self.provider_code = provider_code if isinstance(provider_code, str) and provider_code in ERROR_CODES else None
        self.request_id = request_id if isinstance(request_id, str) and re.fullmatch(r"req_[A-Za-z0-9_-]{1,96}", request_id) else None
        super().__init__(f"Sign in with ChatGPT: {code}" + (f" ({self.provider_code})" if self.provider_code else ""))

    def public(self):
        return {"code": self.code, "upstream_status": self.status, "provider_code": self.provider_code,
                "request_id": self.request_id}


def client() -> httpx.AsyncClient:
    # Do not accept env proxies, redirects, path overrides, or caller headers.
    return httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(20, connect=5))


def json_object(response: httpx.Response, failure: str) -> dict:
    try:
        body = response.json() if len(response.content) <= 2_000_000 else None
    except ValueError:
        body = None
    if response.status_code != 200:
        code = (body.get("error") if isinstance(body, dict) else None)
        if isinstance(code, dict):
            code = code.get("code")
        raise SIWCError(failure, status=response.status_code, provider_code=code,
                        request_id=response.headers.get("x-request-id"))
    if not isinstance(body, dict):
        raise SIWCError("invalid_provider_response")
    return body


def issued_client(value: str | None) -> bool:
    # The issued value is opaque; the documented oaiapp_ prefix is an example, not identity.
    return (isinstance(value, str) and value != DYNAMIC_CLIENT
            and re.fullmatch(r"[A-Za-z0-9._~-]{1,256}", value) is not None)


def valid_credential(value) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 32768 and value.isascii() and re.fullmatch(r"[!-~]+", value) is not None


def token_set(body: Mapping, *, refresh: bool = False) -> dict:
    life = body.get("expires_in")
    scope = body.get("scope")
    access, renewal = body.get("access_token"), body.get("refresh_token")
    kind = body.get("token_type")
    if (not valid_credential(access) or not isinstance(kind, str) or kind.lower() != "bearer"
            or type(life) is not int or not 1 <= life <= 86400
            or not isinstance(scope, str) or len(scope) > 4096):
        raise SIWCError("invalid_token_response")
    scopes = sorted(set(scope.split()))
    if (refresh or "offline_access" in scopes) and not valid_credential(renewal):
        raise SIWCError("invalid_token_response")
    return {"access": access, "refresh": renewal if valid_credential(renewal) else None,
            "expires_at": time.time() + life, "scopes": scopes}


async def verify_identity(http, raw: str, client_id: str, nonce: str) -> dict:
    if not valid_credential(raw):
        raise SIWCError("invalid_identity")
    try:
        header = jwt.get_unverified_header(raw)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise ValueError()
        payload = json_object(await http.get(JWKS), "identity_keys_unavailable")
        keys = [k for k in payload["keys"] if isinstance(k, dict) and k.get("kid") == header["kid"]
                and k.get("kty") == "RSA" and k.get("use", "sig") == "sig" and k.get("alg", "RS256") == "RS256"]
        if len(keys) != 1:
            raise ValueError()
        claims = jwt.decode(raw, keys[0], algorithms=["RS256"], issuer=ISSUER, audience=client_id,
                            options={"require_iss": True, "require_aud": True, "require_exp": True,
                                     "require_iat": True, "require_sub": True})
        audience, azp = claims["aud"], claims.get("azp")
        if (isinstance(audience, list) and len(audience) > 1 and azp != client_id) or (azp is not None and azp != client_id):
            raise ValueError()
        subject, actual_nonce = claims["sub"], claims.get("nonce")
        if (not isinstance(subject, str) or not 0 < len(subject) <= 1024
                or not isinstance(actual_nonce, str) or not actual_nonce.isascii()
                or not hmac.compare_digest(actual_nonce, nonce) or claims["iat"] > time.time() + 60):
            raise ValueError()
    except (SIWCError, httpx.HTTPError):
        raise
    except Exception:
        raise SIWCError("invalid_identity") from None
    email = claims.get("email")
    return {"subject": subject, "email": email if isinstance(email, str) and len(email) <= 320 else None}
