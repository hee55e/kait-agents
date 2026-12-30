"""Hard outbound-data floor for public tool arguments, never provider auth.

Do not pass rejected data through an approval, an exception message or the log.
This is credential/copy detection, not an information-flow proof for prose.
"""
from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from urllib.parse import unquote

from kait_os_main.core.common.secret_classifier import KeyClass, classify_key, sanitize_url, scan_value
from kait_os_main.core.runtime import service_ports

from .native_effects import is_media_route

_EGRESS = frozenset({
    "world", "assets", "browser", "messenger", "generate", "browser_login_input",
    "ai_network", "delegate_task", "subagent", "xbrush_generate_video", "openai_video_read",
    "skill_manage", "skill_search", "computer_use", "portfolio", "agent_create", "ai_manager",
})
_WEB_ENDPOINT = re.compile(r"(?:https?://|(?<!:)//)[^\s<>\"'`]+", re.I)
# Zero-width matches: `q=password=value` must not let q consume the inner field.
_FIELD = re.compile(r"(?<![\w.-])(?=([\w.-]{1,64})\s*['\"]?\s*[:=]\s*['\"]?[^\s,;'\"<>{}])")
_KEY_COLLECTION = re.compile(r'(?:uniq|unique|distinct|deduped|sorted)(?:Keys|_keys)')
_REQUEST_MODES = frozenset({'omit', 'same-origin', 'include'})
_MAX_CHARS = 2_000_000
_MAX_NODES = 24_000


def _deny(name: str, code: str) -> None:
    raise service_ports.get_tool_permission_error_type()(
        tool_name=name, permission_level=service_ports.get_permission_level_enum().DENY,
        reason=(f"outbound_data.{code} — blocked before dispatch. Do not retry with these data. "
                "Use a protected credential channel or a public input."),
    )


def _native_browser(manual: dict) -> bool:
    provider = manual.get('tool_provider') or {}
    return (
        manual.get('name') == 'browser' and isinstance(provider, Mapping)
        and provider.get('provider_type') == 'native' and provider.get('function') == 'browser'
        and provider.get('module') in ('tools.handlers.browser.manager', 'kait_os_main.tools.handlers.browser.manager')
        and not provider.get('handler') and 'dispatcher' not in manual
        and not any((obj.get('implementation') or {}).get('code') for obj in (manual, provider))
    )


def _values(value: object, name: str, *, native_browser: bool) -> Iterator[tuple[str, str, bool]]:
    # Only an evaluate action, or an immediate evaluate step in a sequence,
    # owns a script. Nested form data cannot opt itself into that grammar.
    stack = [("", value, 'root' if native_browser else None)]
    remaining = _MAX_CHARS
    nodes = _MAX_NODES
    while stack:
        key, item, role = stack.pop()
        nodes -= 1
        if nodes < 0:
            _deny(name, "inspection_limit")
        if isinstance(item, Mapping):
            if len(item) > nodes or len(stack) + len(item) * 2 > _MAX_NODES:
                _deny(name, "inspection_limit")
            action = item.get('action') if role in ('root', 'step') else None
            for field, child in item.items():
                child_role = None
                if role == 'root' and action == 'sequence' and field == 'steps':
                    child_role = 'steps'
                elif action == 'evaluate' and field in ('script', 'fn') and isinstance(child, str):
                    child_role = 'script'
                stack.append(("", str(field), None))
                stack.append((str(field), child, child_role))
        elif isinstance(item, (tuple, list)):
            if len(item) + len(stack) > _MAX_NODES:
                _deny(name, "inspection_limit")
            stack.extend((key, child, 'step' if role == 'steps' else None) for child in item)
        elif isinstance(item, (int, float)) and not isinstance(item, bool):
            yield key, str(item), False
        elif isinstance(item, str) and item:
            remaining -= len(item)
            if remaining < 0:
                _deny(name, "inspection_limit")
            yield key, item, role == 'script'


def _secret_field(key: str) -> bool:
    # A browser keyboard 'key' and a tool's element/credential handles
    # are identifiers, not credential material.
    if key in {"key", "credential_id", "element_token", "basis_frame_id"}:
        return False
    return key in {"비밀번호", "비번", "암호", "인증키", "접근키"} or classify_key(key) is KeyClass.SECRET


def _public_script_fields(source: str) -> set[int]:
    """Offsets of closed metadata expressions, never a rewritten script.

    Use the browser's bounded lexer, not a search inside comments, templates
    or quoted payloads. An uncertain scan earns no exception. The full source
    still goes through the credential value, URL and nested-field checks.
    """
    from kait_os_main.services.browser.evaluate_scanner import EvaluateSourceScanError, StatementScanner
    from kait_os_main.services.browser.evaluate_source import EVALUATE_TRANSFORM_MAX_SOURCE_CHARS

    if len(source) > EVALUATE_TRANSFORM_MAX_SOURCE_CHARS:
        return set()
    try:
        statements = StatementScanner(source, 0, len(source)).scan()
    except (EvaluateSourceScanError, RecursionError):
        return set()

    offsets = set()
    for statement in statements:
        words = [token.text for token in statement]
        for i, token in enumerate(statement):
            if not i:
                continue
            # A RequestCredentials enum controls sending; it is not a credential.
            if (token.text in ('credentials', "'credentials'", '"credentials"')
                    and words[i - 1] in ('{', ',') and i + 3 < len(words)
                    and words[i + 1] == ':' and statement[i + 2].kind == 'str'
                    and words[i + 2][1:-1] in _REQUEST_MODES
                    and words[i + 3] in (',', '}') and not statement[i + 3].block_like):
                offsets.add(token.start + int(token.kind == 'str'))
            # Local key-name deduplication, not an array of literal API keys.
            elif (words[i - 1] in ('const', 'let', 'var') and _KEY_COLLECTION.fullmatch(token.text)
                    and words[i + 1:i + 10] == ['=', '[', '...', 'new', 'Set', '(', 'keys', ')', ']']
                    and (i + 10 == len(words) or words[i + 10] in (';', '}'))):
                offsets.add(token.start)
    return offsets


def _unsafe_text(text: str, *, browser_script: bool = False) -> bool:
    if scan_value(text):
        return True
    if ":" not in text and "=" not in text:
        return False
    if any(sanitize_url(match[0])[1] for match in _WEB_ENDPOINT.finditer(text)):
        return True
    public_offsets = None
    for match in _FIELD.finditer(text):
        if not _secret_field(match[1]):
            continue
        if not browser_script:
            return True
        if public_offsets is None:
            public_offsets = _public_script_fields(text)
        if match.start(1) not in public_offsets:
            return True
    return False


def _inspection_fields(manual: dict, args: dict) -> dict:
    """Only the local settings preview consumes default-key -> env-name pairs.

    Do not treat an arbitrary nested object, adapter or mutation as a preview.
    All strings still pass the value scanner; only their key/value relationship
    is projected to identifier pairs. Never modify the handler payload.
    """
    refs = args.get('engine_env_key_refs')
    if not isinstance(refs, dict) or manual.get('name') != 'generate' or args.get('action') != 'capabilities':
        return args
    provider = manual.get('tool_provider') or {}
    if (provider.get('provider_type') != 'native' or provider.get('function') != 'generate'
            or provider.get('module') not in {'tools.handlers.generate', 'kait_os_main.tools.handlers.generate'}
            or provider.get('handler') or 'dispatcher' in manual or (manual.get('implementation') or {}).get('code')):
        return args
    if len(refs) > 128:
        _deny('generate', 'inspection_limit')
    identifiers = []
    for engine, names in refs.items():
        if not isinstance(engine, str) or not re.fullmatch(r'[a-zA-Z0-9_.-]{1,128}', engine):
            _deny('generate', 'credential')
        if not isinstance(names, dict) or len(names) > 32:
            _deny('generate', 'credential')
        identifiers.append(engine)
        for key, alias in names.items():
            for item in (key, alias):
                if not isinstance(item, str) or not re.fullmatch(r'[A-Z_][A-Z0-9_]{0,127}', item):
                    _deny('generate', 'credential')
                identifiers.append(item)
    return {**args, 'engine_env_key_refs': identifiers}

def enforce_outbound_data(manual: dict, args: dict) -> None:
    name = str(manual.get("name") or "").strip().lower()
    provider = manual.get("tool_provider") or {}
    media = is_media_route(manual)
    if not media and name not in _EGRESS and not (manual.get('implementation') or {}).get('code') and (
        not isinstance(provider, Mapping) or str(provider.get('provider_type')).lower() not in {
            'http', 'https', 'rest', 'grpc', 'mcp', 'websocket',
        }
    ):
        return
    if name == "computer_use":
        from kait_os_main.core.permissions.approval_policy import native_connector_stop_reason
        if native_connector_stop_reason(tool_name=name, tool_args=args, manual=manual):
            return
    # Literal data and paths, including every item/step, before and after
    # argument expansion. No secret values or raw arguments in diagnostics.
    fields = _inspection_fields(manual, args)
    for key, text, script in _values(fields, name, native_browser=_native_browser(manual)):
        if _secret_field(key) or _unsafe_text(text, browser_script=script):
            _deny(name, "credential")
        if key in {
            'path', 'source', 'sources', 'attachments', 'value', 'local_path', 'file', 'file_path',
            'image', 'images', 'reference_images', 'mask', 'audio', 'reference_audios', 'reference_filenames',
        } and (media or name in {
            'assets', 'browser', 'ai_network', 'delegate_task', 'subagent', 'messenger',
        }) and len(text) <= 4096 and not text.startswith(('http://', 'https://', 'data:')):
            from kait_os_main.core.common.sensitive_file_source import is_sensitive_upload_source
            if is_sensitive_upload_source(unquote(text)):
                _deny(name, 'sensitive_source')
        for _ in range(3):
            if '%' not in text:
                break
            decoded = unquote(text)
            if decoded == text:
                break
            if _unsafe_text(decoded, browser_script=script):
                _deny(name, 'credential')
            text = decoded
        else:
            if re.search(r'%[0-9a-fA-F]{2}', text):
                _deny(name, 'inspection_limit')
        if name == "browser" and key == "type" and text.lower() == "password":
            _deny(name, "credential")
