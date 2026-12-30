"""Provider-reserved special tokens must never reach the wire inside text.

A provider's chat template owns tokens such as ``<｜...｜>`` (U+FF5C) or
``<|...|>``. They are not part of KAIT's canonical message vocabulary and are
not interoperable input: a strict endpoint answers HTTP 400
("Message text contains image special token ...; provide images as image
content parts") and the whole turn dies. Because the offending string is
persisted in conversation history, every later turn replays it and the session
stays dead until the history is repaired.

Two rules follow:

* Canonical text is sanitized at the provider wire boundary, not at the point
  where the string was produced. Producers are unbounded (model output, tool
  output, log excerpts, pasted text); the adapter is the only choke point that
  every request crosses.
* Only reserved-token *spelling* is removed. A real image lives in a structured
  ``image_url`` part and is untouched, so no image content is lost by this
  sanitizer.

Measured failure: 2026-12-08 17:40Z and 17:50Z sessions, ``BadRequestError`` 400
on the custom (deepseek) endpoint, reproduced on every subsequent turn.
"""
from __future__ import annotations

import re
from typing import Any

# U+FF5C FULLWIDTH VERTICAL LINE is what DeepSeek chat templates use; the ASCII
# pipe form appears in other templates and in hand-written text. The fullwidth
# form is also persisted without angle brackets (measured 2026-12-08: assistant
# reasoning carried ``｜name｜`` bare), so its brackets are optional. ASCII pipes
# are ordinary prose characters, so that form keeps its required brackets.
_RESERVED_TOKEN_RE = re.compile(
    # The angle brackets are optional because the bare form is measured (2026-12-08).
    # A trailing attribute such as ` parameter` is consumed only when it is
    # followed by `>`, so bare `｜DSML｜ is a token` keeps its prose instead of
    # eating the next word. An unterminated tag is consumed as far as it goes.
    r"(?:</?)?[\uff5c]([A-Za-z0-9_]{1,64})[\uff5c](?:[ \t]+[A-Za-z0-9_]{1,32}(?:>|$)|>)?"
    # ASCII pipe form keeps its required brackets: ASCII pipes are prose.
    r"|<\|([A-Za-z0-9_]{1,64})\|>"
)

# Names that are reserved regardless of vendor spelling. Anything containing
# "image" is included because image placeholders are the ones that turn a text
# message into a provider-side protocol violation.
_RESERVED_NAMES = frozenset(
    {
        "begin_of_sentence",
        "end_of_sentence",
        "begin_of_text",
        "end_of_text",
        "eos",
        "bos",
        "pad",
        "unk",
        "im_start",
        "im_end",
        "endoftext",
        "fim_prefix",
        "fim_middle",
        "fim_suffix",
        "fim_pad",
        "tool_call",
        "tool_response",
        "tool_calls",
        # Measured 2026-12-11: a tool-call tag from the model's own chat template
        # leaked into a reply body as visible text and corrupted a kait-choice
        # JSON payload. It is reserved spelling, not prose, so it belongs here
        # rather than in a per-surface parser.
        "dsml",
        "start_header_id",
        "end_header_id",
    }
)

# Cheap pre-check so the hot path costs one substring scan per string.
_MAYBE_MARKERS = ("\uff5c", "<|")


def _is_reserved_name(name: str) -> bool:
    lowered = name.lower()
    if "image" in lowered:
        return True
    return lowered in _RESERVED_NAMES


def strip_provider_special_tokens(text: str) -> str:
    """Remove provider-reserved special-token spellings from plain text."""
    if not isinstance(text, str) or not text:
        return text
    if not any(marker in text for marker in _MAYBE_MARKERS):
        return text

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2) or ""
        return "" if _is_reserved_name(name) else match.group(0)

    return _RESERVED_TOKEN_RE.sub(_replace, text)


def canonicalize_data_url(value: Any) -> Any:
    """Strip whitespace that makes a data URL fail scheme detection.

    A strict gateway decides "is this a data URL or a remote URL?" by looking at
    the start of the string. One leading space makes it a remote URL, and host
    parsing then rejects the whole request:

        Failed to parse: Host ' data:image' contains invalid character ' '

    Reproduced against the live endpoint on 2026-12-09: a clean data URL returned
    200, the same URL with one leading space returned exactly that message. The
    base64 payload itself was intact (111,020 chars = 27,755 * 4), so whitespace
    is the only defect and stripping recovers the intended image instead of
    dropping it. Non-data values are returned untouched.
    """
    if not isinstance(value, str) or not value:
        return value
    stripped = value.strip()
    if stripped == value:
        return value
    if stripped[:5].lower() == "data:":
        return stripped
    return value


def _canonicalize_data_urls_deep(node: Any) -> Any:
    """Canonicalize every data URL string anywhere in a wire payload, in place.

    Enumerating known keys is not enough. The same URL travels as
    ``image_url.url``, ``part["url"]``, ``source.url``, ``inline_data.data`` and
    inside nested tool-result content, and the shape nobody enumerated is exactly
    the one that reaches the gateway. Measured 2026-12-09: a key-enumerated fix
    passed its own unit tests and its end-to-end probe, yet session 0313278f kept
    failing because the value sat in a shape the enumeration did not cover.

    So walk the whole structure instead. Containers are mutated rather than
    rebuilt: this runs on every turn over the whole replayed history, and copying
    a long session's payload would double its memory for no benefit. Non-data
    strings are left untouched, so the walk is read-mostly and cheap.
    """
    if isinstance(node, str):
        return canonicalize_data_url(node)
    if isinstance(node, list):
        for index, item in enumerate(node):
            node[index] = _canonicalize_data_urls_deep(item)
        return node
    if isinstance(node, dict):
        for key, value in node.items():
            node[key] = _canonicalize_data_urls_deep(value)
        return node
    return node


def sanitize_wire_messages(payload: list[Any]) -> list[Any]:
    """Sanitize an already-serialized provider payload in place.

    Runs after the formatter produced the final wire shape, so it covers every
    message role, tool content strings, structured text parts and tool-call
    arguments with one owner. Text parts that become empty are dropped: an
    empty text part is itself a 400 on strict endpoints.
    """
    if not isinstance(payload, list):
        return payload

    for message in payload:
        if not isinstance(message, dict):
            continue

        content = message.get("content")
        if isinstance(content, str):
            cleaned = strip_provider_special_tokens(content)
            if cleaned != content:
                message["content"] = cleaned
        elif isinstance(content, list):
            rebuilt: list[Any] = []
            for part in content:
                if isinstance(part, dict):
                    # Any string field that can reach the wire as text, not just
                    # type=="text": persisted assistant reasoning parts carry the
                    # token under a "text" key with type "thinking" (measured
                    # 2026-12-08, session 528380e3), and provider replay paths
                    # forward them verbatim.
                    for key in ("text", "content", "output"):
                        value = part.get(key)
                        if isinstance(value, str) and value:
                            cleaned = strip_provider_special_tokens(value)
                            if cleaned != value:
                                part = {**part, key: cleaned}
                    # A data URL carrying surrounding whitespace is rejected by
                    # strict gateways as an invalid host, which fails the entire
                    # request and, because the value is replayed from history, every
                    # later turn too. Canonicalize before it reaches the wire.
                    image_url = part.get("image_url")
                    if isinstance(image_url, dict):
                        url = image_url.get("url")
                        if isinstance(url, str):
                            canonical = canonicalize_data_url(url)
                            if canonical != url:
                                part = {**part, "image_url": {**image_url, "url": canonical}}
                    elif isinstance(image_url, str):
                        canonical = canonicalize_data_url(image_url)
                        if canonical != image_url:
                            part = {**part, "image_url": canonical}
                    if isinstance(part.get("url"), str):
                        canonical = canonicalize_data_url(part["url"])
                        if canonical != part["url"]:
                            part = {**part, "url": canonical}
                    if part.get("type") == "text" and isinstance(part.get("text"), str):
                        if not part["text"].strip():
                            # An empty text part is itself a 400 on strict endpoints.
                            continue
                    rebuilt.append(part)
                elif isinstance(part, str):
                    rebuilt.append(strip_provider_special_tokens(part))
                else:
                    rebuilt.append(part)
            message["content"] = rebuilt

        # Responses API input items carry their text at the item level rather
        # than in a content part: ``function_call_output.output`` and
        # ``function_call.arguments``. Same reserved-token rule applies.
        for key in ("output", "arguments"):
            value = message.get(key)
            if isinstance(value, str) and value:
                cleaned = strip_provider_special_tokens(value)
                if cleaned != value:
                    message[key] = cleaned

        tool_calls = message.get("tool_calls")
        if isinstance(tool_calls, list):
            for tool_call in tool_calls:
                if not isinstance(tool_call, dict):
                    continue
                function = tool_call.get("function")
                if not isinstance(function, dict):
                    continue
                arguments = function.get("arguments")
                if isinstance(arguments, str):
                    cleaned = strip_provider_special_tokens(arguments)
                    if cleaned != arguments:
                        function["arguments"] = cleaned

    # Shape-agnostic pass: every string in every message, at any depth. This is
    # the owner of data URL whitespace; the key-enumerated work above stays for
    # the special-token and empty-part rules.
    for index, message in enumerate(payload):
        payload[index] = _canonicalize_data_urls_deep(message)

    return payload
