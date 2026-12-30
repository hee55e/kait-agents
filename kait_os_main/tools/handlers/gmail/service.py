from __future__ import annotations

import asyncio
from dataclasses import dataclass
from email.utils import getaddresses
from typing import Any

from kait_os_main.tools.handlers.common.coercion import coerce_bounded_int

from .client import GmailAPIClient, GmailAPIError, quote_path_segment, resolve_access_token
from .mime import build_message, parse_gmail_message

MAX_SEARCH_RESULTS = 100
DEFAULT_SEARCH_RESULTS = 20
MAX_SEARCH_PAGES = 5
MAX_LABEL_IDS = 100
MAX_THREAD_MESSAGES = 100
DEFAULT_THREAD_MESSAGES = 50
MAX_RECONCILIATION_POLLS = 3
MAX_RECONCILIATION_SECONDS = 15.0


def _string_list(
    value: Any,
    *,
    field: str,
    maximum: int,
    allow_empty: bool = True,
) -> list[str]:
    if value in (None, []):
        if allow_empty:
            return []
        raise ValueError(f"{field} requires at least one value")
    if not isinstance(value, list):
        raise ValueError(f"{field} must be an array")
    if len(value) > maximum:
        raise ValueError(f"{field} supports at most {maximum} values")
    result: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ValueError(f"{field}[{index}] must be a string")
        normalized = item.strip()
        if not normalized:
            raise ValueError(f"{field}[{index}] must not be blank")
        if len(normalized) > 255 or any(ord(character) < 32 or ord(character) == 127 for character in normalized):
            raise ValueError(f"{field}[{index}] is not a safe provider identifier")
        if normalized in seen:
            raise ValueError(f"{field} must not contain duplicates")
        seen.add(normalized)
        result.append(normalized)
    return result


def _safe_message_summary(value: Any) -> dict[str, Any]:
    source = value if isinstance(value, dict) else {}
    return {
        key: source.get(key)
        for key in ("id", "threadId", "labelIds", "historyId", "internalDate", "sizeEstimate")
        if source.get(key) not in (None, "", [])
    }


def _header_addresses(value: str) -> list[str]:
    return [address for _name, address in getaddresses([value]) if address]


def _reply_subject(subject: str) -> str:
    normalized = str(subject or "").strip()
    if normalized.lower().startswith("re:"):
        return normalized
    return f"Re: {normalized}" if normalized else "Re:"


def _required_provider_identifier(value: Any, *, field: str) -> str:
    candidate = str(value or "").strip()
    if not candidate:
        raise ValueError(f"{field} is required")
    if len(candidate) > 1024:
        raise ValueError(f"{field} exceeds the provider identifier limit")
    if any(ord(character) < 32 or ord(character) == 127 for character in candidate):
        raise ValueError(f"{field} contains control characters")
    return candidate


def _parent_reply_recipient(headers: dict[str, Any]) -> str:
    reply_to = str(headers.get("reply_to") or "")
    from_value = str(headers.get("from") or "")
    candidates = _header_addresses(reply_to) or _header_addresses(from_value)
    if not candidates:
        raise ValueError("parent message does not contain a valid Reply-To or From address")
    return candidates[0]


@dataclass(slots=True)
class GmailService:
    client: GmailAPIClient

    async def get_profile(self) -> dict[str, Any]:
        payload = await self.client.request(
            "GET",
            "/users/me/profile",
            retry_safe=True,
            max_attempts=3,
        )
        if not isinstance(payload, dict):
            raise GmailAPIError(
                message="Gmail profile response was not an object",
                status_code=502,
                provider_code="INVALID_PROFILE_RESPONSE",
            )
        return {
            "email_address": str(payload.get("emailAddress") or "")[:320],
            "messages_total": int(payload.get("messagesTotal") or 0),
            "threads_total": int(payload.get("threadsTotal") or 0),
            "history_id": str(payload.get("historyId") or ""),
        }

    async def search_messages(
        self,
        *,
        query: str = "",
        label_ids: Any = None,
        include_spam_trash: bool = False,
        max_results: int = DEFAULT_SEARCH_RESULTS,
        include_metadata: bool = False,
    ) -> dict[str, Any]:
        query_value = str(query or "")
        if len(query_value) > 2048 or "\x00" in query_value:
            raise ValueError("query exceeds the 2048-character safety limit")
        labels = _string_list(label_ids, field="label_ids", maximum=20)
        limit = coerce_bounded_int(
            max_results,
            default=DEFAULT_SEARCH_RESULTS,
            minimum=1,
            maximum=MAX_SEARCH_RESULTS,
            field="max_results",
        )

        messages: list[dict[str, Any]] = []
        page_token: str | None = None
        pages = 0
        result_size_estimate = 0
        while len(messages) < limit and pages < MAX_SEARCH_PAGES:
            params: dict[str, Any] = {
                "maxResults": min(100, limit - len(messages)),
                "includeSpamTrash": bool(include_spam_trash),
            }
            if query_value:
                params["q"] = query_value
            if labels:
                params["labelIds"] = labels
            if page_token:
                params["pageToken"] = page_token
            payload = await self.client.request(
                "GET",
                "/users/me/messages",
                params=params,
                retry_safe=True,
                max_attempts=3,
            )
            if not isinstance(payload, dict):
                raise GmailAPIError(
                    message="Gmail messages.list response was not an object",
                    status_code=502,
                    provider_code="INVALID_SEARCH_RESPONSE",
                )
            pages += 1
            result_size_estimate = int(payload.get("resultSizeEstimate") or result_size_estimate)
            raw_messages = payload.get("messages")
            if isinstance(raw_messages, list):
                for item in raw_messages:
                    if len(messages) >= limit:
                        break
                    if not isinstance(item, dict):
                        continue
                    message_id = str(item.get("id") or "").strip()
                    if not message_id:
                        continue
                    summary = {
                        "id": message_id,
                        "thread_id": str(item.get("threadId") or ""),
                    }
                    if include_metadata:
                        metadata = await self.client.request(
                            "GET",
                            f"/users/me/messages/{quote_path_segment(message_id, field='message_id')}",
                            params={
                                "format": "metadata",
                                "metadataHeaders": ["From", "To", "Subject", "Date", "Message-ID"],
                            },
                            retry_safe=True,
                            max_attempts=3,
                        )
                        parsed = parse_gmail_message(metadata, include_html=False)
                        summary.update(
                            {
                                "label_ids": parsed.get("label_ids", []),
                                "snippet": parsed.get("snippet", ""),
                                "headers": parsed.get("headers", {}),
                                "internal_date": parsed.get("internal_date", ""),
                            }
                        )
                    messages.append(summary)
            raw_page_token = payload.get("nextPageToken")
            page_token = str(raw_page_token) if raw_page_token else None
            if not page_token:
                break

        return {
            "messages": messages,
            "count": len(messages),
            "pages_fetched": pages,
            "result_size_estimate": result_size_estimate,
            "truncated": bool(page_token) or result_size_estimate > len(messages),
        }

    async def get_message(self, message_id: Any, *, include_html: bool = False) -> dict[str, Any]:
        segment = quote_path_segment(message_id, field="message_id")
        payload = await self.client.request(
            "GET",
            f"/users/me/messages/{segment}",
            params={"format": "full"},
            retry_safe=True,
            max_attempts=3,
        )
        return parse_gmail_message(payload, include_html=bool(include_html))

    async def get_thread(
        self,
        thread_id: Any,
        *,
        include_html: bool = False,
        max_messages: int = DEFAULT_THREAD_MESSAGES,
    ) -> dict[str, Any]:
        segment = quote_path_segment(thread_id, field="thread_id")
        limit = coerce_bounded_int(
            max_messages,
            default=DEFAULT_THREAD_MESSAGES,
            minimum=1,
            maximum=MAX_THREAD_MESSAGES,
            field="max_messages",
        )
        payload = await self.client.request(
            "GET",
            f"/users/me/threads/{segment}",
            params={"format": "full"},
            retry_safe=True,
            max_attempts=3,
        )
        if not isinstance(payload, dict):
            raise GmailAPIError(
                message="Gmail thread response was not an object",
                status_code=502,
                provider_code="INVALID_THREAD_RESPONSE",
            )
        raw_messages = payload.get("messages")
        if raw_messages in (None, []):
            raw_messages = []
        if not isinstance(raw_messages, list):
            raise GmailAPIError(
                message="Gmail thread response contained an invalid messages array",
                status_code=502,
                provider_code="INVALID_THREAD_RESPONSE",
            )
        messages = [
            parse_gmail_message(message, include_html=bool(include_html))
            for message in raw_messages[:limit]
            if isinstance(message, dict)
        ]
        return {
            "id": str(payload.get("id") or "")[:1024],
            "history_id": str(payload.get("historyId") or "")[:32],
            "messages": messages,
            "message_count": len(messages),
            "total_messages": len(raw_messages),
            "truncated": len(raw_messages) > limit,
        }

    async def list_labels(self) -> dict[str, Any]:
        payload = await self.client.request(
            "GET",
            "/users/me/labels",
            retry_safe=True,
            max_attempts=3,
        )
        if not isinstance(payload, dict):
            raise GmailAPIError(
                message="Gmail labels.list response was not an object",
                status_code=502,
                provider_code="INVALID_LABEL_LIST_RESPONSE",
            )
        raw_labels = payload.get("labels")
        if raw_labels in (None, []):
            raw_labels = []
        if not isinstance(raw_labels, list):
            raise GmailAPIError(
                message="Gmail labels.list response contained an invalid labels array",
                status_code=502,
                provider_code="INVALID_LABEL_LIST_RESPONSE",
            )
        labels: list[dict[str, Any]] = []
        for raw_label in raw_labels[:MAX_LABEL_IDS]:
            if not isinstance(raw_label, dict):
                continue
            label_id = str(raw_label.get("id") or "").strip()
            if not label_id:
                continue
            labels.append(
                {
                    "id": label_id[:255],
                    "name": str(raw_label.get("name") or "")[:255],
                    "type": str(raw_label.get("type") or "")[:64],
                    "message_list_visibility": str(raw_label.get("messageListVisibility") or "")[:64],
                    "label_list_visibility": str(raw_label.get("labelListVisibility") or "")[:64],
                    "messages_total": int(raw_label.get("messagesTotal") or 0),
                    "messages_unread": int(raw_label.get("messagesUnread") or 0),
                    "threads_total": int(raw_label.get("threadsTotal") or 0),
                    "threads_unread": int(raw_label.get("threadsUnread") or 0),
                }
            )
        return {
            "labels": labels,
            "count": len(labels),
            "total_labels": len(raw_labels),
            "truncated": len(raw_labels) > MAX_LABEL_IDS,
        }

    async def create_draft(self, params: dict[str, Any]) -> dict[str, Any]:
        built = build_message(
            to=params.get("to"),
            cc=params.get("cc"),
            bcc=params.get("bcc"),
            subject=params.get("subject", ""),
            text_body=params.get("text_body", ""),
            html_body=params.get("html_body"),
            attachments=params.get("attachments"),
        )
        payload = await self.client.request(
            "POST",
            "/users/me/drafts",
            json_payload={"message": {"raw": built["raw"]}},
            mutation_outcome_unknown=True,
        )
        if not isinstance(payload, dict) or not str(payload.get("id") or "").strip():
            raise GmailAPIError(
                message="Gmail draft response did not include a draft id",
                status_code=502,
                provider_code="INVALID_DRAFT_RESPONSE",
                outcome_unknown=True,
            )
        message = payload.get("message") if isinstance(payload.get("message"), dict) else {}
        return {
            "draft_id": str(payload.get("id")),
            "message": _safe_message_summary(message),
            "message_id_header": built["message_id_header"],
            "mime_size_bytes": built["mime_size_bytes"],
            "recipient_count": built["recipient_count"],
            "attachment_count": built["attachment_count"],
        }

    async def _reconcile_sent(self, message_id_header: str) -> dict[str, Any]:
        started = asyncio.get_running_loop().time()
        attempts = 0
        last_error: GmailAPIError | None = None
        while attempts < MAX_RECONCILIATION_POLLS:
            attempts += 1
            try:
                payload = await self.client.request(
                    "GET",
                    "/users/me/messages",
                    params={
                        "q": f"rfc822msgid:{message_id_header}",
                        "labelIds": ["SENT"],
                        "maxResults": 3,
                    },
                    retry_safe=True,
                    max_attempts=2,
                )
                messages = payload.get("messages") if isinstance(payload, dict) else None
                matches = [item for item in (messages or []) if isinstance(item, dict)]
                if len(matches) == 1:
                    match = matches[0]
                    return {
                        "status": "matched",
                        "attempts": attempts,
                        "message": {
                            "id": str(match.get("id") or ""),
                            "thread_id": str(match.get("threadId") or ""),
                        },
                    }
                if len(matches) > 1:
                    return {"status": "multiple", "attempts": attempts, "match_count": len(matches)}
            except GmailAPIError as exc:
                last_error = exc
            elapsed = asyncio.get_running_loop().time() - started
            if attempts >= MAX_RECONCILIATION_POLLS or elapsed >= MAX_RECONCILIATION_SECONDS:
                break
            await asyncio.sleep(min(5.0, max(0.0, MAX_RECONCILIATION_SECONDS - elapsed)))
        if last_error is not None:
            return {
                "status": "failed",
                "attempts": attempts,
                "provider_code": last_error.provider_code,
            }
        return {"status": "not_found", "attempts": attempts}

    async def _send_built_message(
        self,
        built: dict[str, Any],
        *,
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        message_payload: dict[str, Any] = {"raw": built["raw"]}
        if thread_id:
            message_payload["threadId"] = thread_id
        try:
            payload = await self.client.request(
                "POST",
                "/users/me/messages/send",
                json_payload=message_payload,
                mutation_outcome_unknown=True,
            )
        except GmailAPIError as exc:
            if not exc.outcome_unknown:
                raise
            reconciliation = await self._reconcile_sent(built["message_id_header"])
            if reconciliation.get("status") == "matched":
                return {
                    "delivery_state": "sent_reconciled",
                    "message": reconciliation["message"],
                    "message_id_header": built["message_id_header"],
                    "reconciliation": reconciliation,
                    "mime_size_bytes": built["mime_size_bytes"],
                }
            return {
                "delivery_state": "uncertain",
                "message_id_header": built["message_id_header"],
                "reconciliation": reconciliation,
                "provider_error": exc.public_detail(),
                "mime_size_bytes": built["mime_size_bytes"],
            }

        if not isinstance(payload, dict) or not str(payload.get("id") or "").strip():
            reconciliation = await self._reconcile_sent(built["message_id_header"])
            if reconciliation.get("status") == "matched":
                return {
                    "delivery_state": "sent_reconciled",
                    "message": reconciliation["message"],
                    "message_id_header": built["message_id_header"],
                    "reconciliation": reconciliation,
                    "mime_size_bytes": built["mime_size_bytes"],
                }
            return {
                "delivery_state": "uncertain",
                "message_id_header": built["message_id_header"],
                "reconciliation": reconciliation,
                "provider_error": {
                    "provider": "gmail",
                    "provider_code": "INVALID_SEND_RESPONSE",
                    "outcome_unknown": True,
                },
                "mime_size_bytes": built["mime_size_bytes"],
            }
        return {
            "delivery_state": "sent",
            "message": {
                "id": str(payload.get("id")),
                "thread_id": str(payload.get("threadId") or ""),
                "label_ids": [str(item) for item in (payload.get("labelIds") or [])[:100]],
            },
            "message_id_header": built["message_id_header"],
            "reconciliation": {"status": "not_needed", "attempts": 0},
            "mime_size_bytes": built["mime_size_bytes"],
            "recipient_count": built["recipient_count"],
            "attachment_count": built["attachment_count"],
        }

    async def send_message(self, params: dict[str, Any]) -> dict[str, Any]:
        built = build_message(
            to=params.get("to"),
            cc=params.get("cc"),
            bcc=params.get("bcc"),
            subject=params.get("subject", ""),
            text_body=params.get("text_body", ""),
            html_body=params.get("html_body"),
            attachments=params.get("attachments"),
        )
        return await self._send_built_message(built)

    async def reply_message(self, params: dict[str, Any]) -> dict[str, Any]:
        parent = await self.get_message(params.get("message_id"), include_html=False)
        headers = parent.get("headers") if isinstance(parent.get("headers"), dict) else {}
        parent_message_id = str(headers.get("message_id") or "").strip()
        if not parent_message_id:
            raise ValueError("parent message does not contain an RFC Message-ID header")
        parent_references = str(headers.get("references") or "").strip()
        references = f"{parent_references} {parent_message_id}".strip()
        built = build_message(
            to=[_parent_reply_recipient(headers)],
            cc=params.get("cc"),
            bcc=params.get("bcc"),
            subject=_reply_subject(str(headers.get("subject") or "")),
            text_body=params.get("text_body", ""),
            html_body=params.get("html_body"),
            attachments=params.get("attachments"),
            in_reply_to=parent_message_id,
            references=references,
        )
        thread_id = _required_provider_identifier(
            parent.get("thread_id"),
            field="parent thread_id",
        )
        result = await self._send_built_message(
            built,
            thread_id=thread_id,
        )
        result["parent_message_id"] = str(parent.get("id") or "")
        result["thread_id"] = thread_id
        return result

    async def modify_labels(self, params: dict[str, Any]) -> dict[str, Any]:
        message_id = str(params.get("message_id") or "").strip()
        segment = quote_path_segment(message_id, field="message_id")
        add_ids = _string_list(params.get("add_label_ids"), field="add_label_ids", maximum=MAX_LABEL_IDS)
        remove_ids = _string_list(
            params.get("remove_label_ids"), field="remove_label_ids", maximum=MAX_LABEL_IDS
        )
        if not add_ids and not remove_ids:
            raise ValueError("at least one label must be added or removed")
        overlap = sorted(set(add_ids) & set(remove_ids))
        if overlap:
            raise ValueError("the same label must not appear in add_label_ids and remove_label_ids")
        payload = await self.client.request(
            "POST",
            f"/users/me/messages/{segment}/modify",
            json_payload={"addLabelIds": add_ids, "removeLabelIds": remove_ids},
            mutation_outcome_unknown=True,
        )
        if not isinstance(payload, dict) or not str(payload.get("id") or "").strip():
            raise GmailAPIError(
                message="Gmail messages.modify response did not include a message id",
                status_code=502,
                provider_code="INVALID_LABEL_RESPONSE",
                outcome_unknown=True,
            )
        return {
            "message": {
                "id": str(payload.get("id")),
                "thread_id": str(payload.get("threadId") or ""),
                "label_ids": [str(item) for item in (payload.get("labelIds") or [])[:100]],
            },
            "added_label_ids": add_ids,
            "removed_label_ids": remove_ids,
        }

    async def watch(self, *, topic_name: str, label_ids: Any = None, label_filter_behavior: str = "include") -> dict[str, Any]:
        labels = _string_list(label_ids, field="label_ids", maximum=20)
        behavior = str(label_filter_behavior or "include").strip().lower()
        if behavior not in {"include", "exclude"}:
            raise ValueError("label_filter_behavior must be include or exclude")
        body: dict[str, Any] = {"topicName": str(topic_name or "").strip()}
        if not body["topicName"]:
            raise ValueError("topic_name is required")
        if labels:
            body["labelIds"] = labels
            body["labelFilterBehavior"] = behavior
        payload = await self.client.request(
            "POST",
            "/users/me/watch",
            json_payload=body,
            mutation_outcome_unknown=True,
        )
        if not isinstance(payload, dict):
            raise GmailAPIError(
                message="Gmail users.watch response was not an object",
                status_code=502,
                provider_code="INVALID_WATCH_RESPONSE",
                outcome_unknown=True,
            )
        return {
            "history_id": str(payload.get("historyId") or ""),
            "expiration_ms": int(payload.get("expiration") or 0),
        }

    async def stop(self) -> None:
        await self.client.request(
            "POST",
            "/users/me/stop",
            json_payload={},
            mutation_outcome_unknown=True,
        )

    async def list_history(
        self,
        *,
        start_history_id: str,
        page_token: str | None = None,
        max_results: int = 100,
        history_types: Any = None,
        label_id: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "startHistoryId": str(start_history_id or "").strip(),
            "maxResults": coerce_bounded_int(
                max_results, default=100, minimum=1, maximum=500, field="max_results"
            ),
        }
        if not params["startHistoryId"]:
            raise ValueError("start_history_id is required")
        types = _string_list(history_types, field="history_types", maximum=4)
        if types:
            params["historyTypes"] = types
        if page_token:
            params["pageToken"] = str(page_token)
        if label_id:
            params["labelId"] = str(label_id)
        payload = await self.client.request(
            "GET",
            "/users/me/history",
            params=params,
            retry_safe=True,
            max_attempts=3,
        )
        if not isinstance(payload, dict):
            raise GmailAPIError(
                message="Gmail history.list response was not an object",
                status_code=502,
                provider_code="INVALID_HISTORY_RESPONSE",
            )
        return payload


async def build_gmail_service(
    context: dict[str, Any] | None,
    *,
    timeout_seconds: float = 30.0,
) -> GmailService:
    token = await resolve_access_token(context)
    if not token:
        raise GmailAPIError(
            message="GMAIL_ACCESS_TOKEN is not configured for Gmail",
            status_code=401,
            provider_code="MISSING_ACCESS_TOKEN",
        )
    return GmailService(
        GmailAPIClient(access_token=token, timeout_seconds=timeout_seconds)
    )


__all__ = [
    "DEFAULT_SEARCH_RESULTS",
    "GmailService",
    "MAX_SEARCH_PAGES",
    "MAX_SEARCH_RESULTS",
    "build_gmail_service",
]
