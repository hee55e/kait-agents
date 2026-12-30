from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from kait_os_main.tools.handlers.common.coercion import coerce_bounded_int

from .client import XAPIClient, XAPIError, XAPIResponse, bounded_json_value, resolve_access_token

DEFAULT_PAGE_SIZE = 10
MAX_PAGE_SIZE = 100
MAX_SEARCH_QUERY_CHARS = 512
MAX_POST_TEXT_CHARS = 280
MAX_PAGINATION_TOKEN_CHARS = 1024
_PRICE_SNAPSHOT_DATE = "2026-08-10"
_USER_READ_USD = Decimal("0.010")
_POST_READ_USD = Decimal("0.005")
_POST_CREATE_USD = Decimal("0.015")
_POST_CREATE_WITH_URL_USD = Decimal("0.200")
_POST_DELETE_USD = Decimal("0.010")
_USER_ID_RE = re.compile(r"^[0-9]{1,19}$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_URL_RE = re.compile(r"https?://", re.IGNORECASE)
_USER_FIELDS = "id,name,username,created_at,description,protected,profile_image_url,verified,public_metrics"
_POST_FIELDS = "id,text,author_id,conversation_id,created_at,lang,public_metrics,referenced_tweets,reply_settings"


def _identifier(value: Any, *, field: str) -> str:
    candidate = str(value or "").strip()
    if not _USER_ID_RE.fullmatch(candidate):
        raise ValueError(f"{field} must be a 1-19 digit X identifier")
    return candidate


def _username(value: Any) -> str:
    candidate = str(value or "").strip().lstrip("@")
    if not _USERNAME_RE.fullmatch(candidate):
        raise ValueError("username must contain 1-15 ASCII letters, digits, or underscores")
    return candidate


def _pagination_token(value: Any, *, field: str) -> str | None:
    if value in (None, ""):
        return None
    candidate = str(value)
    if len(candidate) > MAX_PAGINATION_TOKEN_CHARS or any(ord(ch) < 32 or ord(ch) == 127 for ch in candidate):
        raise ValueError(f"{field} is not a safe opaque pagination token")
    return candidate


def _project_errors(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [bounded_json_value(item) for item in value[:20] if isinstance(item, dict)]


def _project_user(value: Any) -> dict[str, Any]:
    source = value if isinstance(value, dict) else {}
    result: dict[str, Any] = {}
    for key in (
        "id",
        "name",
        "username",
        "created_at",
        "description",
        "protected",
        "profile_image_url",
        "verified",
        "public_metrics",
    ):
        if key in source:
            result[key] = bounded_json_value(source.get(key))
    return result


def _project_post(value: Any) -> dict[str, Any]:
    source = value if isinstance(value, dict) else {}
    result: dict[str, Any] = {}
    for key in (
        "id",
        "text",
        "author_id",
        "conversation_id",
        "created_at",
        "lang",
        "public_metrics",
        "referenced_tweets",
        "reply_settings",
    ):
        if key in source:
            result[key] = bounded_json_value(source.get(key))
    return result


def _envelope(response: XAPIResponse) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not isinstance(response.payload, dict):
        raise XAPIError(
            message="X API response was not an object",
            status_code=502,
            provider_code="INVALID_RESPONSE",
        )
    return response.payload, _project_errors(response.payload.get("errors"))


def _single_data(response: XAPIResponse, *, resource: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    payload, errors = _envelope(response)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise XAPIError(
            message=f"X API {resource} response did not include an object data field",
            status_code=502,
            provider_code="MISSING_DATA",
            detail={"partial_errors": errors, "rate_limit": response.rate_limit},
        )
    return data, errors


def _list_data(response: XAPIResponse) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    payload, errors = _envelope(response)
    raw_data = payload.get("data")
    if raw_data in (None, []):
        data: list[dict[str, Any]] = []
    elif isinstance(raw_data, list):
        data = [item for item in raw_data if isinstance(item, dict)][:MAX_PAGE_SIZE]
    else:
        raise XAPIError(
            message="X API list response contained an invalid data field",
            status_code=502,
            provider_code="INVALID_LIST_RESPONSE",
            detail={"partial_errors": errors, "rate_limit": response.rate_limit},
        )
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    return data, bounded_json_value(meta), errors


def _cost(*, category: str, resource_count: int = 1, extra_user_reads: int = 0, contains_url: bool = False) -> dict[str, Any]:
    if category == "user_read":
        amount = _USER_READ_USD * resource_count
    elif category == "post_read":
        amount = (_POST_READ_USD * resource_count) + (_USER_READ_USD * extra_user_reads)
    elif category == "post_create":
        amount = _POST_CREATE_WITH_URL_USD if contains_url else _POST_CREATE_USD
    elif category == "post_delete":
        amount = _POST_DELETE_USD
    else:
        amount = Decimal("0")
    return {
        "currency": "USD",
        "estimated_upper_bound": format(amount, ".3f"),
        "pricing_snapshot_date": _PRICE_SNAPSHOT_DATE,
        "basis": "official_public_list_price_snapshot",
        "billing_receipt": False,
    }


def _list_result(
    response: XAPIResponse,
    *,
    posts: list[dict[str, Any]],
    meta: dict[str, Any],
    partial_errors: list[dict[str, Any]],
    extra_user_reads: int = 0,
) -> dict[str, Any]:
    next_token = str(meta.get("next_token") or "")
    return {
        "posts": [_project_post(item) for item in posts],
        "count": len(posts),
        "meta": meta,
        "next_token": next_token or None,
        "has_more": bool(next_token),
        "pages_fetched": 1,
        "automatic_pagination": False,
        "partial_errors": partial_errors,
        "rate_limit": response.rate_limit,
        "cost_estimate": _cost(
            category="post_read",
            resource_count=len(posts),
            extra_user_reads=extra_user_reads,
        ),
    }


@dataclass(slots=True)
class XService:
    client: XAPIClient

    async def _authenticated_user(self) -> tuple[dict[str, Any], XAPIResponse, list[dict[str, Any]]]:
        response = await self.client.request(
            "GET",
            "/users/me",
            params={"user.fields": _USER_FIELDS},
        )
        data, errors = _single_data(response, resource="authenticated user")
        user = _project_user(data)
        if not _USER_ID_RE.fullmatch(str(user.get("id") or "")):
            raise XAPIError(
                message="X authenticated user response did not include a valid user id",
                status_code=502,
                provider_code="INVALID_AUTHENTICATED_USER",
                detail={"partial_errors": errors, "rate_limit": response.rate_limit},
            )
        return user, response, errors

    async def get_authenticated_user(self) -> dict[str, Any]:
        user, response, errors = await self._authenticated_user()
        return {
            "user": user,
            "partial_errors": errors,
            "rate_limit": response.rate_limit,
            "cost_estimate": _cost(category="user_read"),
        }

    async def get_user(self, *, user_id: Any = None, username: Any = None) -> dict[str, Any]:
        has_id = user_id not in (None, "")
        has_username = username not in (None, "")
        if has_id == has_username:
            raise ValueError("provide exactly one of user_id or username")
        if has_id:
            segment = quote(_identifier(user_id, field="user_id"), safe="")
            path = f"/users/{segment}"
        else:
            segment = quote(_username(username), safe="")
            path = f"/users/by/username/{segment}"
        response = await self.client.request(
            "GET",
            path,
            params={"user.fields": _USER_FIELDS},
        )
        data, errors = _single_data(response, resource="user")
        return {
            "user": _project_user(data),
            "partial_errors": errors,
            "rate_limit": response.rate_limit,
            "cost_estimate": _cost(category="user_read"),
        }

    async def get_post(self, post_id: Any) -> dict[str, Any]:
        segment = quote(_identifier(post_id, field="post_id"), safe="")
        response = await self.client.request(
            "GET",
            f"/tweets/{segment}",
            params={"tweet.fields": _POST_FIELDS},
        )
        data, errors = _single_data(response, resource="Post")
        return {
            "post": _project_post(data),
            "partial_errors": errors,
            "rate_limit": response.rate_limit,
            "cost_estimate": _cost(category="post_read"),
        }

    async def search_recent_posts(
        self,
        *,
        query: Any,
        max_results: Any = DEFAULT_PAGE_SIZE,
        next_token: Any = None,
        sort_order: Any = "recency",
    ) -> dict[str, Any]:
        query_value = str(query or "").strip()
        if not query_value or len(query_value) > MAX_SEARCH_QUERY_CHARS or "\x00" in query_value:
            raise ValueError(f"query must contain 1-{MAX_SEARCH_QUERY_CHARS} safe characters")
        limit = coerce_bounded_int(
            max_results,
            default=DEFAULT_PAGE_SIZE,
            minimum=10,
            maximum=MAX_PAGE_SIZE,
            field="max_results",
        )
        order = str(sort_order or "recency").strip().lower()
        if order not in {"recency", "relevancy"}:
            raise ValueError("sort_order must be recency or relevancy")
        params: dict[str, Any] = {
            "query": query_value,
            "max_results": limit,
            "sort_order": order,
            "tweet.fields": _POST_FIELDS,
        }
        token = _pagination_token(next_token, field="next_token")
        if token:
            params["next_token"] = token
        response = await self.client.request("GET", "/tweets/search/recent", params=params)
        posts, meta, errors = _list_data(response)
        return _list_result(response, posts=posts, meta=meta, partial_errors=errors)

    async def get_own_posts(
        self,
        *,
        max_results: Any = DEFAULT_PAGE_SIZE,
        pagination_token: Any = None,
        exclude_replies: bool = False,
        exclude_reposts: bool = False,
    ) -> dict[str, Any]:
        user, _identity_response, identity_errors = await self._authenticated_user()
        limit = coerce_bounded_int(
            max_results,
            default=DEFAULT_PAGE_SIZE,
            minimum=5,
            maximum=MAX_PAGE_SIZE,
            field="max_results",
        )
        params: dict[str, Any] = {
            "max_results": limit,
            "tweet.fields": _POST_FIELDS,
        }
        excludes: list[str] = []
        if exclude_replies:
            excludes.append("replies")
        if exclude_reposts:
            excludes.append("retweets")
        if excludes:
            params["exclude"] = ",".join(excludes)
        token = _pagination_token(pagination_token, field="pagination_token")
        if token:
            params["pagination_token"] = token
        response = await self.client.request("GET", f"/users/{user['id']}/tweets", params=params)
        posts, meta, errors = _list_data(response)
        result = _list_result(
            response,
            posts=posts,
            meta=meta,
            partial_errors=[*identity_errors, *errors][:20],
            extra_user_reads=1,
        )
        result["authenticated_user"] = {key: user.get(key) for key in ("id", "username", "name") if key in user}
        return result

    async def get_own_mentions(
        self,
        *,
        max_results: Any = DEFAULT_PAGE_SIZE,
        pagination_token: Any = None,
    ) -> dict[str, Any]:
        user, _identity_response, identity_errors = await self._authenticated_user()
        limit = coerce_bounded_int(
            max_results,
            default=DEFAULT_PAGE_SIZE,
            minimum=5,
            maximum=MAX_PAGE_SIZE,
            field="max_results",
        )
        params: dict[str, Any] = {
            "max_results": limit,
            "tweet.fields": _POST_FIELDS,
        }
        token = _pagination_token(pagination_token, field="pagination_token")
        if token:
            params["pagination_token"] = token
        response = await self.client.request("GET", f"/users/{user['id']}/mentions", params=params)
        posts, meta, errors = _list_data(response)
        result = _list_result(
            response,
            posts=posts,
            meta=meta,
            partial_errors=[*identity_errors, *errors][:20],
            extra_user_reads=1,
        )
        result["authenticated_user"] = {key: user.get(key) for key in ("id", "username", "name") if key in user}
        return result

    async def create_post(self, *, text: Any) -> dict[str, Any]:
        text_value = str(text or "")
        if not text_value.strip():
            raise ValueError("text must not be blank")
        if len(text_value) > MAX_POST_TEXT_CHARS or "\x00" in text_value:
            raise ValueError(f"text must contain 1-{MAX_POST_TEXT_CHARS} safe characters")
        response = await self.client.request(
            "POST",
            "/tweets",
            json_payload={"text": text_value},
            mutation=True,
        )
        try:
            data, errors = _single_data(response, resource="Post creation")
        except XAPIError as exc:
            exc.outcome_unknown = True
            raise
        post_id = str(data.get("id") or "")
        if not _USER_ID_RE.fullmatch(post_id):
            raise XAPIError(
                message="X create response did not include a valid Post id",
                status_code=502,
                provider_code="INVALID_CREATE_RESPONSE",
                detail={"partial_errors": errors, "rate_limit": response.rate_limit},
                outcome_unknown=True,
            )
        contains_url = bool(_URL_RE.search(text_value))
        return {
            "creation_state": "created",
            "post": {"id": post_id, "text": str(data.get("text") or text_value)[:MAX_POST_TEXT_CHARS]},
            "contains_url": contains_url,
            "automatic_retry": False,
            "partial_errors": errors,
            "rate_limit": response.rate_limit,
            "cost_estimate": _cost(category="post_create", contains_url=contains_url),
        }

    async def delete_own_post(self, post_id: Any) -> dict[str, Any]:
        normalized_id = _identifier(post_id, field="post_id")
        response = await self.client.request(
            "DELETE",
            f"/tweets/{quote(normalized_id, safe='')}",
            mutation=True,
        )
        try:
            data, errors = _single_data(response, resource="Post deletion")
        except XAPIError as exc:
            exc.outcome_unknown = True
            raise
        deleted = data.get("deleted")
        if not isinstance(deleted, bool):
            raise XAPIError(
                message="X delete response did not include data.deleted",
                status_code=502,
                provider_code="INVALID_DELETE_RESPONSE",
                detail={"partial_errors": errors, "rate_limit": response.rate_limit},
                outcome_unknown=True,
            )
        return {
            "deletion_state": "deleted" if deleted else "not_deleted",
            "post_id": normalized_id,
            "deleted": deleted,
            "ownership_enforcement": "provider",
            "ownership_precheck": False,
            "automatic_retry": False,
            "partial_errors": errors,
            "rate_limit": response.rate_limit,
            "cost_estimate": _cost(category="post_delete"),
        }


async def build_x_service(
    context: dict[str, Any] | None,
    *,
    timeout_seconds: float = 30.0,
) -> XService:
    token = await resolve_access_token(context)
    if not token:
        raise XAPIError(
            message="X_ACCESS_TOKEN is not configured for X",
            status_code=401,
            provider_code="MISSING_ACCESS_TOKEN",
        )
    return XService(XAPIClient(access_token=token, timeout_seconds=timeout_seconds))


__all__ = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "MAX_POST_TEXT_CHARS",
    "MAX_SEARCH_QUERY_CHARS",
    "XService",
    "build_x_service",
]
