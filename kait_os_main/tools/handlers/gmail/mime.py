from __future__ import annotations

import base64
import binascii
import re
from email import policy
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formataddr, getaddresses, make_msgid
from typing import Any, Iterable

MAX_RECIPIENTS = 50
MAX_SUBJECT_CHARS = 998
MAX_BODY_BYTES = 1_000_000
MAX_ATTACHMENTS = 10
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
MAX_TOTAL_ATTACHMENT_BYTES = 15 * 1024 * 1024
MAX_MIME_BYTES = 24 * 1024 * 1024
MAX_RETRIEVED_BODY_CHARS = 100_000
MAX_RETURNED_ATTACHMENTS = 100
MAX_RETRIEVED_MIME_DEPTH = 64
MAX_RETRIEVED_MIME_PARTS = 10_000
_MAX_HEADER_VALUE_CHARS = 4000
_CONTENT_TYPE_RE = re.compile(r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")


def _reject_header_injection(value: Any, *, field: str, max_chars: int = _MAX_HEADER_VALUE_CHARS) -> str:
    text = str(value or "")
    if "\r" in text or "\n" in text:
        raise ValueError(f"{field} must not contain CR or LF")
    if len(text) > max_chars:
        raise ValueError(f"{field} exceeds {max_chars} characters")
    return text


def _address_items(value: Any, *, field: str) -> list[str]:
    if value in (None, "", []):
        return []
    if isinstance(value, str):
        raw_items = [value]
    elif isinstance(value, (list, tuple)):
        raw_items = list(value)
    else:
        raise ValueError(f"{field} must be a string or array of strings")
    items: list[str] = []
    for index, item in enumerate(raw_items):
        if not isinstance(item, str):
            raise ValueError(f"{field}[{index}] must be a string")
        text = _reject_header_injection(item, field=f"{field}[{index}]", max_chars=998).strip()
        if not text:
            raise ValueError(f"{field}[{index}] must not be blank")
        items.append(text)
    return items


def normalize_addresses(value: Any, *, field: str, required: bool = False) -> list[str]:
    raw_items = _address_items(value, field=field)
    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        parsed = getaddresses([item])
        if not parsed:
            raise ValueError(f"{field} contains an invalid email address")
        for display_name, addr_spec in parsed:
            display_name = _reject_header_injection(display_name, field=f"{field} display name", max_chars=255)
            addr_spec = _reject_header_injection(addr_spec, field=f"{field} address", max_chars=320).strip()
            if not addr_spec or "@" not in addr_spec or any(character.isspace() for character in addr_spec):
                raise ValueError(f"{field} contains an invalid email address")
            try:
                parsed_address = Address(addr_spec=addr_spec)
            except Exception as exc:
                raise ValueError(f"{field} contains an invalid email address") from exc
            if not parsed_address.username or not parsed_address.domain:
                raise ValueError(f"{field} contains an invalid email address")
            key = addr_spec.casefold()
            if key in seen:
                continue
            seen.add(key)
            normalized.append(formataddr((display_name, addr_spec)) if display_name else addr_spec)
    if required and not normalized:
        raise ValueError(f"{field} requires at least one email address")
    return normalized


def _unique_recipient_count(*groups: Iterable[str]) -> int:
    seen: set[str] = set()
    for group in groups:
        for item in group:
            parsed = getaddresses([item])
            for _name, addr_spec in parsed:
                if addr_spec:
                    seen.add(addr_spec.casefold())
    return len(seen)


def validate_subject(value: Any) -> str:
    subject = _reject_header_injection(value, field="subject", max_chars=MAX_SUBJECT_CHARS)
    return subject


def _body_text(value: Any, *, field: str, required: bool = False) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value
    else:
        raise ValueError(f"{field} must be a string")
    if required and not text:
        raise ValueError(f"{field} is required")
    if len(text.encode("utf-8")) > MAX_BODY_BYTES:
        raise ValueError(f"{field} exceeds {MAX_BODY_BYTES} UTF-8 bytes")
    return text


def _decode_attachment_data(value: Any, *, field: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty base64 string")
    if len(value) > (MAX_ATTACHMENT_BYTES * 4 // 3) + 16:
        raise ValueError(f"{field} exceeds the encoded attachment limit")
    try:
        return base64.b64decode(value.encode("ascii"), altchars=b"-_", validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
        raise ValueError(f"{field} is not valid base64") from exc


def _normalize_attachments(value: Any) -> list[dict[str, Any]]:
    if value in (None, []):
        return []
    if not isinstance(value, list):
        raise ValueError("attachments must be an array")
    if len(value) > MAX_ATTACHMENTS:
        raise ValueError(f"attachments supports at most {MAX_ATTACHMENTS} items")
    normalized: list[dict[str, Any]] = []
    total_bytes = 0
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ValueError(f"attachments[{index}] must be an object")
        filename = _reject_header_injection(
            item.get("filename"), field=f"attachments[{index}].filename", max_chars=255
        ).strip()
        if not filename:
            raise ValueError(f"attachments[{index}].filename is required")
        content_type = str(item.get("content_type") or "application/octet-stream").strip().lower()
        if not _CONTENT_TYPE_RE.fullmatch(content_type):
            raise ValueError(f"attachments[{index}].content_type is invalid")
        data = _decode_attachment_data(
            item.get("data_base64"), field=f"attachments[{index}].data_base64"
        )
        if len(data) > MAX_ATTACHMENT_BYTES:
            raise ValueError(f"attachments[{index}] exceeds {MAX_ATTACHMENT_BYTES} decoded bytes")
        total_bytes += len(data)
        if total_bytes > MAX_TOTAL_ATTACHMENT_BYTES:
            raise ValueError(
                f"decoded attachments exceed the {MAX_TOTAL_ATTACHMENT_BYTES}-byte total limit"
            )
        maintype, subtype = content_type.split("/", 1)
        normalized.append(
            {
                "filename": filename,
                "content_type": content_type,
                "maintype": maintype,
                "subtype": subtype,
                "data": data,
                "size": len(data),
            }
        )
    return normalized


def _normalize_thread_header(value: Any, *, field: str) -> str | None:
    if value in (None, ""):
        return None
    text = _reject_header_injection(value, field=field, max_chars=998).strip()
    return text or None


def build_message(
    *,
    to: Any,
    cc: Any = None,
    bcc: Any = None,
    subject: Any = "",
    text_body: Any = "",
    html_body: Any = None,
    attachments: Any = None,
    message_id_header: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> dict[str, Any]:
    to_values = normalize_addresses(to, field="to", required=True)
    cc_values = normalize_addresses(cc, field="cc")
    bcc_values = normalize_addresses(bcc, field="bcc")
    recipient_count = _unique_recipient_count(to_values, cc_values, bcc_values)
    if recipient_count > MAX_RECIPIENTS:
        raise ValueError(f"at most {MAX_RECIPIENTS} unique recipients are allowed")

    subject_value = validate_subject(subject)
    plain = _body_text(text_body, field="text_body", required=html_body in (None, ""))
    html = None if html_body is None else _body_text(html_body, field="html_body")
    attachment_values = _normalize_attachments(attachments)

    stable_message_id = message_id_header or make_msgid(domain="kait.local")
    stable_message_id = _normalize_thread_header(stable_message_id, field="message_id_header")
    if not stable_message_id or not (stable_message_id.startswith("<") and stable_message_id.endswith(">")):
        raise ValueError("message_id_header must be an RFC Message-ID enclosed in angle brackets")

    message = EmailMessage(policy=policy.SMTP)
    message["To"] = ", ".join(to_values)
    if cc_values:
        message["Cc"] = ", ".join(cc_values)
    if bcc_values:
        message["Bcc"] = ", ".join(bcc_values)
    message["Subject"] = subject_value
    message["Message-ID"] = stable_message_id
    reply_header = _normalize_thread_header(in_reply_to, field="in_reply_to")
    references_header = _normalize_thread_header(references, field="references")
    if reply_header:
        message["In-Reply-To"] = reply_header
    if references_header:
        message["References"] = references_header

    message.set_content(plain)
    if html is not None:
        message.add_alternative(html, subtype="html")
    for attachment in attachment_values:
        message.add_attachment(
            attachment["data"],
            maintype=attachment["maintype"],
            subtype=attachment["subtype"],
            filename=attachment["filename"],
        )

    serialized = message.as_bytes(policy=policy.SMTP)
    if len(serialized) > MAX_MIME_BYTES:
        raise ValueError(f"serialized MIME exceeds the {MAX_MIME_BYTES}-byte KAIT limit")
    encoded = base64.urlsafe_b64encode(serialized).decode("ascii").rstrip("=")
    return {
        "raw": encoded,
        "message_id_header": stable_message_id,
        "mime_size_bytes": len(serialized),
        "recipient_count": recipient_count,
        "attachment_count": len(attachment_values),
        "attachment_bytes": sum(item["size"] for item in attachment_values),
    }


def _decode_base64url(value: Any) -> bytes:
    if not isinstance(value, str) or not value:
        return b""
    padding = "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode((value + padding).encode("ascii"))
    except (UnicodeEncodeError, binascii.Error, ValueError):
        return b""


def _part_headers(part: dict[str, Any]) -> dict[str, str]:
    result: dict[str, str] = {}
    headers = part.get("headers")
    if not isinstance(headers, list):
        return result
    for header in headers[:200]:
        if not isinstance(header, dict):
            continue
        name = str(header.get("name") or "").strip().lower()
        value = str(header.get("value") or "")[:_MAX_HEADER_VALUE_CHARS]
        if name and name not in result:
            result[name] = value
    return result


def _decode_text_part(part: dict[str, Any]) -> str:
    body = part.get("body") if isinstance(part.get("body"), dict) else {}
    data = _decode_base64url(body.get("data"))
    if not data:
        return ""
    headers = _part_headers(part)
    content_type = headers.get("content-type", "")
    match = re.search(r"charset\s*=\s*[\"']?([^;\"']+)", content_type, flags=re.IGNORECASE)
    charset = match.group(1).strip() if match else "utf-8"
    try:
        return data.decode(charset, errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")


def parse_gmail_message(payload: Any, *, include_html: bool = False) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Gmail message response must be an object")
    root = payload.get("payload")
    if not isinstance(root, dict):
        root = {}
    root_headers = _part_headers(root)
    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[dict[str, Any]] = []
    visited_parts = 0

    def visit(part: dict[str, Any], *, depth: int) -> None:
        nonlocal visited_parts
        if depth > MAX_RETRIEVED_MIME_DEPTH:
            raise ValueError(
                f"Gmail MIME nesting exceeds {MAX_RETRIEVED_MIME_DEPTH} levels"
            )
        visited_parts += 1
        if visited_parts > MAX_RETRIEVED_MIME_PARTS:
            raise ValueError(
                f"Gmail MIME structure exceeds {MAX_RETRIEVED_MIME_PARTS} parts"
            )
        mime_type = str(part.get("mimeType") or "").lower()
        filename = str(part.get("filename") or "")[:255]
        body = part.get("body") if isinstance(part.get("body"), dict) else {}
        attachment_id = body.get("attachmentId")
        if (attachment_id or filename) and len(attachments) < MAX_RETURNED_ATTACHMENTS:
            attachments.append(
                {
                    "attachment_id": str(attachment_id)[:1024] if attachment_id else None,
                    "filename": filename or None,
                    "mime_type": mime_type or None,
                    "size": int(body.get("size") or 0),
                }
            )
        if mime_type == "text/plain" and not attachment_id:
            text = _decode_text_part(part)
            if text:
                plain_parts.append(text)
        elif mime_type == "text/html" and not attachment_id:
            text = _decode_text_part(part)
            if text:
                html_parts.append(text)
        children = part.get("parts")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, dict):
                    visit(child, depth=depth + 1)

    visit(root, depth=0)
    text_body = "\n".join(plain_parts)
    html_body = "\n".join(html_parts)
    if not text_body and str(root.get("mimeType") or "").lower() not in {"text/plain", "text/html"}:
        body = root.get("body") if isinstance(root.get("body"), dict) else {}
        data = _decode_base64url(body.get("data"))
        if data:
            text_body = data.decode("utf-8", errors="replace")

    result: dict[str, Any] = {
        "id": str(payload.get("id") or ""),
        "thread_id": str(payload.get("threadId") or ""),
        "history_id": str(payload.get("historyId") or ""),
        "internal_date": str(payload.get("internalDate") or ""),
        "label_ids": [str(item) for item in (payload.get("labelIds") or [])[:100]],
        "snippet": str(payload.get("snippet") or "")[:1000],
        "size_estimate": int(payload.get("sizeEstimate") or 0),
        "headers": {
            "from": root_headers.get("from", ""),
            "reply_to": root_headers.get("reply-to", ""),
            "to": root_headers.get("to", ""),
            "cc": root_headers.get("cc", ""),
            "bcc": root_headers.get("bcc", ""),
            "subject": root_headers.get("subject", ""),
            "date": root_headers.get("date", ""),
            "message_id": root_headers.get("message-id", ""),
            "in_reply_to": root_headers.get("in-reply-to", ""),
            "references": root_headers.get("references", ""),
        },
        "text_body": text_body[:MAX_RETRIEVED_BODY_CHARS],
        "attachments": attachments,
        "attachment_count": len(attachments),
        "content_truncated": len(text_body) > MAX_RETRIEVED_BODY_CHARS
        or (include_html and len(html_body) > MAX_RETRIEVED_BODY_CHARS),
    }
    if include_html:
        result["html_body"] = html_body[:MAX_RETRIEVED_BODY_CHARS]
    return result


__all__ = [
    "MAX_ATTACHMENT_BYTES",
    "MAX_ATTACHMENTS",
    "MAX_BODY_BYTES",
    "MAX_MIME_BYTES",
    "MAX_RECIPIENTS",
    "MAX_RETRIEVED_BODY_CHARS",
    "MAX_RETRIEVED_MIME_DEPTH",
    "MAX_RETRIEVED_MIME_PARTS",
    "MAX_SUBJECT_CHARS",
    "MAX_TOTAL_ATTACHMENT_BYTES",
    "build_message",
    "normalize_addresses",
    "parse_gmail_message",
    "validate_subject",
]
