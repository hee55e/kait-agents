from __future__ import annotations

from urllib.parse import urlparse


def compact_attachment_asset_uri(value: str | None) -> str:
    """Return the model-safe durable URI for one persisted user attachment."""
    raw = str(value or "").strip()
    if not raw or len(raw) > 2048 or any(ord(char) < 32 or ord(char) == 127 for char in raw):
        return ""
    if "\\" in raw:
        return ""

    parsed = urlparse(raw)
    if parsed.query or parsed.fragment:
        return ""
    if parsed.scheme in {"http", "https"}:
        path = parsed.path
    elif not parsed.scheme:
        path = raw
    elif parsed.scheme == "assets" and parsed.netloc == "attachments":
        path = "/files/attachments/" + parsed.path.lstrip("/")
    else:
        return ""

    if not path.startswith("/files/attachments/"):
        return ""
    remainder = path[len("/files/attachments/") :]
    parts = [part for part in remainder.split("/") if part]
    if len(parts) < 2:
        return ""
    if any(part in {".", "..", "_preupload"} for part in parts):
        return ""
    if any(part.lower() in {"%2e", "%2e%2e"} for part in parts):
        return ""
    return "assets://attachments/" + "/".join(parts)
