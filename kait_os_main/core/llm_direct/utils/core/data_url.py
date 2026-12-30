from __future__ import annotations

def parse_base64_data_url(value: str | None) -> tuple[str | None, str | None]:
    """
    Parse `data:<mime>;base64,<payload>` URL and return (mime, payload).

    Returns (None, None) for unsupported/invalid inputs.
    """
    if not isinstance(value, str):
        return None, None

    raw = value.strip()
    if not raw or not raw.lower().startswith("data:"):
        return None, None

    comma_index = raw.find(",")
    if comma_index <= 5:
        return None, None

    header = raw[5:comma_index]
    payload = raw[comma_index + 1 :]
    if not payload:
        return None, None

    header_parts = [part.strip() for part in header.split(";") if part.strip()]
    if not header_parts:
        return None, None

    mime_type = header_parts[0]
    markers = {part.lower() for part in header_parts[1:]}
    if "base64" not in markers:
        return None, None

    if not mime_type:
        return None, None

    return mime_type, payload


__all__ = ["parse_base64_data_url"]
