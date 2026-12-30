"""Single owner of KAIT's "is this key or value a secret" decision.

Every place that decides whether configuration data carries a credential asks
this module: the Processor config-preset sanitizer, the Connector Profile
secret-free gate, the AI Manager credential-mutation gate, the user-tool header
scrubber and the embedding text sanitizer (and, from the AI package slices on,
package export/import). No other module keeps its own list of secret key names
or credential value patterns.

Layers
    ``classify_key(key, parent_path=...)``
        Key heuristic. Keys are split into lower-case word tokens (snake, kebab,
        dotted and camelCase: ``clientSecret``, ``x-api-key`` and
        ``X-Goog-Api-Key`` all become word tokens). The last word (the "head",
        after dropping trailing digits and value modifiers such as ``_value`` or
        ``_json``) decides: credential heads (``secret``, ``password``,
        ``credential(s)``, ``cookie``, ``authorization``, ``dsn``, ``pat`` ...)
        are secrets; ``*_token`` and ``*_key`` are secret families with an
        explicit never-list of qualifiers (``stop_token``, ``prompt_cache_key``,
        ``idempotency_key``, ``public_key`` ...); ``*_tokens`` counts
        (``max_tokens``) and ``token_*`` settings are never secrets. A credential
        word before the head (``api_key_fallback``, ``token_list``) still makes
        the key a secret unless only descriptors follow it (``api_key_header``,
        ``secret_ref``, ``token_budget``). ``*_env``
        and ``*_env_var`` keys name an environment variable (a reference). URL
        keys (``url``, ``base_url``, ``*_url``, ``*_uri``, ``*_endpoint``,
        ``url_template``, ``api_base``) hold URLs. Opaque pass-through maps
        (``headers``, ``extra_body``, ``extra_query``, ``query_params``,
        ``params``, ``env``, ``auth``, ``mcp`` / ``mcpServers`` ...) have
        arbitrary entry names, so their values are sensitive by default.
    ``scan_value(text)``
        Credential-shaped values anywhere in a string (provider key prefixes,
        PEM private keys, JWTs, service-account JSON, webhook URLs, signed URL
        parameters, ``Bearer`` credentials). Hits carry a pattern id and
        offsets, never the value.
    ``is_placeholder_only(text)``
        ``${env.NAME}`` / ``${NAME}`` references with only literal decoration
        (``Bearer ${env.X}``) are references, not secrets.
    ``sanitize_url(url)``
        Drops userinfo and credential query/fragment parameters from one
        absolute URL. It is applied only to values of URL keys, never to prose.
    ``walk_and_classify(value, mode=...)``
        Generic JSON walker combining the layers. ``remove`` returns a cleaned
        copy; ``detect`` returns the input unchanged. Every decision is a
        ``SecretHit`` with an RFC 6901 pointer, a kind and a rule id - never the
        value. Prose is never rewritten: a credential embedded in longer text is
        reported, and only a string that *is* a credential is removed.

The value-pattern table lives in the private ``core.common.secret_value_patterns``
and the key word lists in the private ``core.common.secret_key_vocabulary``; both
are used only through this module. All three modules are pure (standard library
and ``core.common.canonical_json``); they never import services, DB models or
CRUD.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from typing import Literal, TypeGuard
from urllib.parse import unquote, unquote_plus

import kait_os_main.core.common.secret_key_vocabulary as vocab
from kait_os_main.core.common.canonical_json import format_json_pointer, is_json_pointer
from kait_os_main.core.common.secret_value_patterns import VALUE_PATTERN_IDS, ValueHit, redact_jwts, scan_value


class KeyClass(StrEnum):
    """What the value stored under a key is."""

    SECRET = "secret"
    OPAQUE_SENSITIVE_MAP = "opaque_sensitive_map"
    URL_FIELD = "url_field"
    PLACEHOLDER_CAPABLE = "placeholder_capable"
    NOT_SECRET = "not_secret"


WalkMode = Literal["remove", "detect"]
HitKind = Literal["key", "value", "url", "opaque_map", "reference"]
HitAction = Literal["removed", "sanitized", "reported", "kept"]
PathToken = str | int

MAX_WALK_DEPTH = 100


class SecretClassifierError(ValueError):
    """A value cannot be walked (cycle, excessive depth or bad arguments)."""

    def __init__(self, code: str, message: str, *, pointer: str = "") -> None:
        self.code = code
        self.pointer = pointer
        detail = f"{message} (pointer={pointer!r})" if pointer else message
        super().__init__(detail)


# ---------------------------------------------------------------------------
# Key classification
# ---------------------------------------------------------------------------

_KEY_SEPARATOR = re.compile(r"[^A-Za-z0-9]+")
_KEY_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")


def _is_schema_declaration(value: object) -> TypeGuard[Mapping[object, object]]:
    if not isinstance(value, Mapping) or not all(
        isinstance(key, str) and key in vocab.SCHEMA_KEYWORDS for key in value
    ):
        return False
    declared = value.get("type", "string")
    types = declared if isinstance(declared, list) else [declared]
    return all(isinstance(item, str) and item in vocab.JSON_TYPES for item in types)


@lru_cache(maxsize=8192)
def _split_key(key: str) -> tuple[str, ...]:
    tokens: list[str] = []
    for part in _KEY_SEPARATOR.split(key):
        if part:
            tokens.extend(word.lower() for word in _KEY_WORD.findall(part))
    return tuple(tokens)


def key_tokens(key: object) -> tuple[str, ...]:
    """Split a key into lower-case word tokens (snake, kebab, dotted, camelCase)."""

    return _split_key(str(key))


def normalize_key(key: object) -> str:
    """Canonical ``snake_case`` spelling of a key (``X-Goog-Api-Key`` -> ``x_goog_api_key``)."""

    return "_".join(key_tokens(key))


def _core_tokens(tokens: tuple[str, ...]) -> tuple[str, ...]:
    end = len(tokens)
    while end and tokens[end - 1].isdigit():
        end -= 1
    return tokens[:end]


def _is_env_reference(core: tuple[str, ...]) -> bool:
    if len(core) >= 2 and core[-1] == "env":
        return True
    if len(core) >= 2 and core[-1] == "environment" and _is_secret_key(core[:-1]):
        return True
    if len(core) >= 2 and core[-2] in vocab.ENV_WORDS and core[-1] in vocab.ENV_REFERENCE_HEADS:
        return True
    return (
        len(core) >= 3
        and core[-1] in {"name", "names"}
        and core[-2] in {"var", "variable", "key"}
        and core[-3] in vocab.ENV_WORDS
    )


def _is_url_key(core: tuple[str, ...]) -> bool:
    return core[-1] in vocab.URL_HEADS or "_".join(core) in vocab.URL_KEYS


def _is_opaque_key(core: tuple[str, ...]) -> bool:
    if "_".join(core) in vocab.OPAQUE_MAP_KEYS:
        return True
    if core[-1] in vocab.AUTH_BLOCK_HEADS:
        return True
    return core[0] == "mcp" and (len(core) == 1 or (len(core) == 2 and core[1] in vocab.MCP_OPAQUE_SUFFIXES))


def _is_secret_key(core: tuple[str, ...]) -> bool:
    for compound in vocab.SECRET_COMPOUNDS:
        if core[-len(compound) :] == compound:
            return True
    effective = list(core)
    while len(effective) >= 2 and effective[-1] in vocab.VALUE_MODIFIERS:
        effective.pop()
    return _head_is_secret(effective) or _names_embedded_credential(effective)


def _is_credential_word(words: list[str], index: int) -> bool:
    word = words[index]
    qualifier = words[index - 1] if index else None
    if word in vocab.EMBEDDED_CREDENTIAL_WORDS:
        return True
    if word == "token":
        return qualifier not in vocab.TOKEN_NEVER_QUALIFIERS
    if word == "tokens":
        return qualifier in vocab.TOKEN_PLURAL_SECRET_QUALIFIERS
    return word in {"key", "keys"} and qualifier in vocab.EMBEDDED_KEY_QUALIFIERS


def _names_embedded_credential(effective: list[str]) -> bool:
    """A credential word before the head names that credential unless only descriptors follow it."""

    if effective[0] in vocab.FLAG_PREFIXES:
        return False
    for index in range(len(effective) - 2, -1, -1):
        if _is_credential_word(effective, index):
            trailing = [word for word in effective[index + 1 :] if not word.isdigit()]
            return not all(word in vocab.CREDENTIAL_DESCRIPTORS for word in trailing)
    return False


def _head_is_secret(effective: list[str]) -> bool:
    head = effective[-1]
    qualifier = effective[-2] if len(effective) >= 2 else None
    if effective[0] == "authorization":
        return head not in vocab.AUTHORIZATION_NON_SECRET_HEADS
    if head in vocab.SECRET_HEADS:
        return True
    if head in vocab.AUTH_BLOCK_HEADS:
        # ``auth_data``/``auth_value``: a modifier was stripped, so this is the
        # authentication material itself, not an auth settings block.
        return True
    if head == "pass":
        return qualifier not in vocab.PASS_NEVER_QUALIFIERS
    if head == "token":
        return qualifier not in vocab.TOKEN_NEVER_QUALIFIERS
    if head == "tokens":
        return qualifier in vocab.TOKEN_PLURAL_SECRET_QUALIFIERS
    if head == "key":
        return qualifier is None or qualifier not in vocab.KEY_NEVER_QUALIFIERS
    if head == "keys":
        return qualifier is not None and qualifier not in vocab.KEY_NEVER_QUALIFIERS
    return False


@lru_cache(maxsize=8192)
def _classify_tokens(tokens: tuple[str, ...]) -> KeyClass:
    core = _core_tokens(tokens)
    if not core:
        return KeyClass.NOT_SECRET
    if _is_env_reference(core):
        return KeyClass.PLACEHOLDER_CAPABLE
    if _is_url_key(core):
        return KeyClass.URL_FIELD
    if _is_opaque_key(core):
        return KeyClass.OPAQUE_SENSITIVE_MAP
    if _is_secret_key(core):
        return KeyClass.SECRET
    return KeyClass.NOT_SECRET


def _is_list_index(token: PathToken) -> bool:
    return isinstance(token, int) or (isinstance(token, str) and token.isdigit())


def _in_opaque_pair_context(parent_path: tuple[PathToken, ...]) -> bool:
    if len(parent_path) < 2 or not _is_list_index(parent_path[-1]):
        return False
    list_key = parent_path[-2]
    if not isinstance(list_key, str):
        return False
    core = _core_tokens(key_tokens(list_key))
    return bool(core) and _is_opaque_key(core)


def classify_key(key: str, *, parent_path: tuple[PathToken, ...] = ()) -> KeyClass:
    """Classify the value stored under ``key``.

    ``parent_path`` is the path of the object that holds ``key`` (object keys as
    strings, list indices as ints). It matters for name/value pair objects in an
    opaque list (``headers: [{"name": ..., "value": ...}]``): there the name
    field is ``not_secret`` and the value field is ``opaque_sensitive_map``
    (sensitive unless the pair's name says otherwise).
    """

    tokens = key_tokens(key)
    if not tokens:
        return KeyClass.NOT_SECRET
    if _in_opaque_pair_context(parent_path):
        joined = "_".join(tokens)
        if joined in vocab.PAIR_NAME_FIELDS:
            return KeyClass.NOT_SECRET
        if joined in vocab.PAIR_VALUE_FIELDS:
            return KeyClass.OPAQUE_SENSITIVE_MAP
    return _classify_tokens(tokens)


def is_credential_query_param(name: str) -> bool:
    """Whether a URL query/fragment parameter name carries a credential."""

    lowered = str(name).strip().lower()
    if lowered in {"sig", "signature", "code"} or lowered.startswith(("x-amz-", "x-goog-")):
        return True
    return classify_key(lowered) in {KeyClass.SECRET, KeyClass.OPAQUE_SENSITIVE_MAP}


# ---------------------------------------------------------------------------
# Value patterns (the table lives in core.common.secret_value_patterns)
# ---------------------------------------------------------------------------


def _covers_whole_value(text: str, hits: list[ValueHit]) -> bool:
    start = len(text) - len(text.lstrip())
    end = len(text.rstrip())
    return any(hit.start <= start and hit.end >= end for hit in hits)


# ---------------------------------------------------------------------------
# Placeholders
# ---------------------------------------------------------------------------

_PLACEHOLDER_TOKEN = re.compile(r"\$\{(?:env\.)?([A-Za-z_][A-Za-z0-9_]*)\}")
# Decoration around placeholders: separators and whole auth-scheme words only, so
# a literal credential never turns into a reference by gaining a ``${X}``.
_PLACEHOLDER_DECORATION = re.compile(
    r"(?:[ \t:;,=/._-]|(?<![A-Za-z])(?:bearer|basic|token|bot|apikey|api-key|key|digest|oauth|jwt|ssws)(?![A-Za-z]))*",
    re.IGNORECASE,
)
_MAX_PLACEHOLDER_DECORATION = 64
_ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]{0,127}")


def placeholder_names(text: str) -> list[str]:
    """Names referenced by every ``${env.NAME}``/``${NAME}`` token in ``text``."""

    if not isinstance(text, str):
        return []
    return list(dict.fromkeys(match.group(1) for match in _PLACEHOLDER_TOKEN.finditer(text)))


def is_placeholder_only(text: str) -> list[str] | None:
    """Referenced names when ``text`` is only placeholders plus literal decoration.

    Decoration is spaces, ``: ; , = / . _ -`` and whole auth-scheme words such
    as ``Bearer``/``Basic``/``token`` (``Bearer ${env.X}``, ``${USER}:${PASS}``),
    at most 64 characters. Any other letters, digits or symbols outside the
    placeholders make the string a literal, so ``None`` is returned.
    """

    if not isinstance(text, str):
        return None
    names: list[str] = []
    literal: list[str] = []
    position = 0
    for match in _PLACEHOLDER_TOKEN.finditer(text):
        literal.append(text[position : match.start()])
        names.append(match.group(1))
        position = match.end()
    if not names:
        return None
    literal.append(text[position:])
    if sum(map(len, literal)) > _MAX_PLACEHOLDER_DECORATION or any(
        _PLACEHOLDER_DECORATION.fullmatch(piece) is None for piece in literal
    ):
        return None
    return list(dict.fromkeys(names))


# ---------------------------------------------------------------------------
# URLs
# ---------------------------------------------------------------------------

_URL_WITH_AUTHORITY = re.compile(r"^((?:[A-Za-z][A-Za-z0-9+.-]*:)?//)([^/?#]*)(.*)$", re.DOTALL)
_URL_EDGE_CHARACTERS = "".join(chr(code) for code in range(33))
_TEMPLATE_VARIABLE = re.compile(r"\{[A-Za-z_][A-Za-z0-9_.-]*\}")


def _is_reference_value(value: str) -> bool:
    return bool(value) and (is_placeholder_only(value) is not None or _TEMPLATE_VARIABLE.fullmatch(value) is not None)


def _strip_credential_parameters(component: str) -> tuple[str, list[str]]:
    if not component:
        return component, []
    kept: list[str] = []
    removed: list[str] = []
    for field in component.split("&"):
        raw_name, separator, raw_value = field.partition("=")
        if not separator:
            kept.append(field)
            continue
        name = unquote_plus(raw_name)
        if is_credential_query_param(name) and not _is_reference_value(unquote_plus(raw_value)):
            removed.append(name)
            continue
        kept.append(field)
    return "&".join(kept), removed


def sanitize_url(url: str) -> tuple[str, list[str]]:
    """Drop userinfo and credential query/fragment parameters from one URL.

    Only ``scheme://authority...`` and ``//authority...`` URLs are touched. A
    value with whitespace inside is prose and is returned unchanged. Leading
    and trailing C0 controls/spaces and embedded tab/CR/LF are ignored the way
    URL parsers ignore them. Placeholder (``${env.X}``) and template
    (``{name}``) parameter values and placeholder-only userinfo are references
    and are kept. Returns ``(url, [])`` unchanged when nothing is removed;
    ``removed`` lists parameter names (``"userinfo"`` for credentials in the
    authority), never values.
    """

    if not isinstance(url, str):
        return url, []
    candidate = url.strip(_URL_EDGE_CHARACTERS).replace("\t", "").replace("\r", "").replace("\n", "")
    if not candidate or any(character.isspace() for character in candidate):
        return url, []
    match = _URL_WITH_AUTHORITY.match(candidate)
    if match is None:
        return url, []
    prefix, authority, tail = match.groups()
    removed: list[str] = []
    userinfo, at_sign, host = authority.rpartition("@")
    clean_authority = authority
    if at_sign and is_placeholder_only(unquote(userinfo)) is None:
        clean_authority = host
        removed.append("userinfo")
    before_fragment, fragment_separator, fragment = tail.partition("#")
    path, query_separator, query = before_fragment.partition("?")
    clean_query, query_removed = _strip_credential_parameters(query)
    clean_fragment, fragment_removed = _strip_credential_parameters(fragment)
    removed.extend(query_removed)
    removed.extend(fragment_removed)
    if not removed:
        return url, []
    query_suffix = "?" + clean_query if query_separator and (clean_query or not query) else ""
    fragment_suffix = "#" + clean_fragment if fragment_separator and (clean_fragment or not fragment) else ""
    return prefix + clean_authority + path + query_suffix + fragment_suffix, removed


# ---------------------------------------------------------------------------
# JSON walker
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WalkPolicy:
    """Consumer policy for ``walk_and_classify``.

    ``opaque_maps``
        ``"strip"`` (design default, used for sharing): every string or number
        inside an opaque map is removed, entry names are reported; placeholders,
        booleans and nulls stay. ``"classify"``: opaque maps are walked like any
        object (per-entry key classification and value scanning); only a string
        stored directly under an opaque key is treated as sensitive.
    ``keep_placeholders``
        Keep placeholder-only values under secret keys as references. ``False``
        removes them like any other secret-keyed value.
    ``extra_secret_keys``
        Additional normalized key names (``normalize_key``) that the consumer
        treats as secret, such as account references a snapshot must not carry.
    """

    opaque_maps: Literal["strip", "classify"] = "strip"
    keep_placeholders: bool = True
    extra_secret_keys: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.opaque_maps not in ("strip", "classify"):
            raise ValueError(f"unsupported opaque_maps policy: {self.opaque_maps!r}")
        for name in self.extra_secret_keys:
            if normalize_key(name) != name:
                raise ValueError(f"extra_secret_keys must be normalized: {name!r}")


DEFAULT_WALK_POLICY = WalkPolicy()
STRICT_DETECT_POLICY = WalkPolicy(opaque_maps="classify", keep_placeholders=False)


@dataclass(frozen=True)
class SecretHit:
    """One classifier decision. Holds locations, rule ids and names - never values.

    ``kind``: ``key`` (value under a secret key), ``value`` (credential-shaped
    string), ``url`` (credentials inside a URL value), ``opaque_map`` (value of
    an opaque pass-through map) or ``reference`` (a placeholder or environment
    variable name that is kept). ``action``: ``removed``/``sanitized`` in remove
    mode, ``reported`` in detect mode and for credentials inside prose, ``kept``
    for references. ``names``: removed URL parameter names, removed opaque-map
    entries (JSON Pointers relative to the map) or referenced variable names.
    """

    pointer: str
    path: tuple[PathToken, ...]
    kind: HitKind
    rule: str
    action: HitAction
    names: tuple[str, ...] = ()
    patterns: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "pointer": self.pointer,
            "kind": self.kind,
            "rule": self.rule,
            "action": self.action,
            "names": list(self.names),
            "patterns": list(self.patterns),
        }


_DROP = object()
_Sequence = list[object] | tuple[object, ...] | set[object] | frozenset[object]
_StringVisitor = Callable[[str, tuple[PathToken, ...]], object]


def _is_sequence(value: object) -> TypeGuard[_Sequence]:
    return isinstance(value, (list, tuple, set, frozenset))


def _iter_sequence(value: _Sequence) -> list[object]:
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=lambda item: (type(item).__name__, repr(item)))
    return list(value)


def _pair_fields(mapping: Mapping[object, object]) -> tuple[str, str] | None:
    names = [
        key
        for key, child in mapping.items()
        if isinstance(key, str) and normalize_key(key) in vocab.PAIR_NAME_FIELDS and isinstance(child, str)
    ]
    values = [key for key in mapping if isinstance(key, str) and normalize_key(key) in vocab.PAIR_VALUE_FIELDS]
    if len(names) == 1 and len(values) == 1:
        return names[0], values[0]
    return None


class _Walker:
    def __init__(self, *, mode: WalkMode, policy: WalkPolicy, root_pointer: str) -> None:
        self.removing = mode == "remove"
        self.policy = policy
        self.root_pointer = root_pointer
        self.hits: list[SecretHit] = []
        self._active: set[int] = set()

    # -- bookkeeping -------------------------------------------------------

    def _pointer(self, path: tuple[PathToken, ...]) -> str:
        return self.root_pointer + format_json_pointer(path)

    def _hit(
        self,
        path: tuple[PathToken, ...],
        kind: HitKind,
        rule: str,
        action: HitAction,
        *,
        names: tuple[str, ...] = (),
        patterns: tuple[str, ...] = (),
    ) -> None:
        self.hits.append(
            SecretHit(
                pointer=self._pointer(path),
                path=path,
                kind=kind,
                rule=rule,
                action=action,
                names=names,
                patterns=patterns,
            )
        )

    def _removal(self) -> HitAction:
        return "removed" if self.removing else "reported"

    def _enter(self, container: object, path: tuple[PathToken, ...]) -> None:
        if len(path) > MAX_WALK_DEPTH:
            raise SecretClassifierError(
                "value_too_deep", "Value nesting exceeds the walk limit", pointer=self._pointer(path)
            )
        identity = id(container)
        if identity in self._active:
            raise SecretClassifierError("cyclic_value", "Cyclic value cannot be walked", pointer=self._pointer(path))
        self._active.add(identity)

    def _leave(self, container: object) -> None:
        self._active.discard(id(container))

    def _reference(self, path: tuple[PathToken, ...], rule: str, names: list[str]) -> None:
        self._hit(path, "reference", rule, "kept", names=tuple(names))

    # -- generic nodes -----------------------------------------------------

    def visit(self, value: object, path: tuple[PathToken, ...]) -> object:
        if isinstance(value, str):
            return self.visit_text(value, path)
        if isinstance(value, Mapping):
            return self.visit_mapping(value, path)
        if _is_sequence(value):
            return self.visit_sequence(value, path, opaque_list=False)
        # Numbers, booleans, None and non-JSON scalars (UUID, datetime ...) are
        # immutable, carry no text to scan and are returned as they are.
        return value

    def visit_mapping(self, mapping: Mapping[object, object], path: tuple[PathToken, ...]) -> object:
        self._enter(mapping, path)
        try:
            output: dict[str, object] = {}
            schema_container = bool(path) and isinstance(path[-1], str) and path[-1] in vocab.SCHEMA_CONTAINER_KEYS
            for raw_key, child in mapping.items():
                key = str(raw_key)
                child_path = (*path, key)
                if schema_container and _is_schema_declaration(child):
                    result = self.visit_declaration(key, child, child_path)
                else:
                    result = self.visit_entry(key, child, child_path, parent_path=path)
                if self.removing and result is not _DROP:
                    output[key] = result
        finally:
            self._leave(mapping)
        return output if self.removing else mapping

    def visit_sequence(self, sequence: _Sequence, path: tuple[PathToken, ...], *, opaque_list: bool) -> object:
        self._enter(sequence, path)
        try:
            output: list[object] = []
            for index, item in enumerate(_iter_sequence(sequence)):
                item_path = (*path, index)
                if opaque_list and isinstance(item, Mapping):
                    pair = _pair_fields(item)
                    result = self.visit_pair(item, item_path, pair) if pair else self.visit_mapping(item, item_path)
                else:
                    result = self.visit(item, item_path)
                if self.removing and result is not _DROP:
                    output.append(result)
        finally:
            self._leave(sequence)
        return output if self.removing else sequence

    def visit_declaration(self, name: str, declaration: Mapping[object, object], path: tuple[PathToken, ...]) -> object:
        """A JSON Schema declaration of ``name``: example/default data is classified under ``name``."""

        self._enter(declaration, path)
        try:
            output: dict[str, object] = {}
            for raw_keyword, child in declaration.items():
                keyword = str(raw_keyword)
                child_path = (*path, keyword)
                if keyword in vocab.SCHEMA_DATA_KEYWORDS:
                    result = self.visit_entry(name, child, child_path, parent_path=path)
                elif keyword in vocab.SCHEMA_SUBSCHEMA_KEYWORDS:
                    result = self.visit_subschema(name, child, child_path)
                else:
                    result = self.visit_entry(keyword, child, child_path, parent_path=path)
                if self.removing and result is not _DROP:
                    output[keyword] = result
        finally:
            self._leave(declaration)
        return output if self.removing else declaration

    def visit_subschema(self, name: str, child: object, path: tuple[PathToken, ...]) -> object:
        if _is_schema_declaration(child):
            return self.visit_declaration(name, child, path)
        if not _is_sequence(child):
            return self.visit(child, path)
        self._enter(child, path)
        try:
            output: list[object] = []
            for index, item in enumerate(_iter_sequence(child)):
                item_path = (*path, index)
                if _is_schema_declaration(item):
                    result = self.visit_declaration(name, item, item_path)
                else:
                    result = self.visit(item, item_path)
                if self.removing and result is not _DROP:
                    output.append(result)
        finally:
            self._leave(child)
        return output if self.removing else child

    def visit_entry(
        self,
        key: str,
        child: object,
        path: tuple[PathToken, ...],
        *,
        parent_path: tuple[PathToken, ...],
    ) -> object:
        if self.policy.extra_secret_keys and normalize_key(key) in self.policy.extra_secret_keys:
            return self.visit_secret(child, path, rule="key.policy")
        return self.visit_classified(classify_key(key, parent_path=parent_path), child, path, secret_rule="key.secret")

    def visit_classified(
        self, key_class: KeyClass, child: object, path: tuple[PathToken, ...], *, secret_rule: str
    ) -> object:
        if key_class is KeyClass.SECRET:
            return self.visit_secret(child, path, rule=secret_rule)
        if key_class is KeyClass.OPAQUE_SENSITIVE_MAP:
            return self.visit_opaque(child, path)
        if key_class is KeyClass.URL_FIELD:
            return self.visit_strings(child, path, self.visit_url_text)
        if key_class is KeyClass.PLACEHOLDER_CAPABLE:
            return self.visit_strings(child, path, self.visit_env_name)
        return self.visit(child, path)

    def visit_pair(self, pair: Mapping[object, object], path: tuple[PathToken, ...], fields: tuple[str, str]) -> object:
        name_field, value_field = fields
        name = str(pair[name_field])
        if self.policy.extra_secret_keys and normalize_key(name) in self.policy.extra_secret_keys:
            name_class = KeyClass.SECRET
        else:
            name_class = classify_key(name)
        self._enter(pair, path)
        try:
            output: dict[str, object] = {}
            for raw_key, child in pair.items():
                key = str(raw_key)
                child_path = (*path, key)
                if key == name_field:
                    result = child
                elif key == value_field:
                    result = self.visit_classified(name_class, child, child_path, secret_rule="pair.secret")
                else:
                    result = self.visit_entry(key, child, child_path, parent_path=path)
                if self.removing and result is not _DROP:
                    output[key] = result
        finally:
            self._leave(pair)
        return output if self.removing else pair

    # -- classified values -------------------------------------------------

    def visit_secret(self, child: object, path: tuple[PathToken, ...], *, rule: str) -> object:
        if self.policy.keep_placeholders and isinstance(child, str):
            names = is_placeholder_only(child)
            if names is not None:
                self._reference(path, "reference.placeholder", names)
                return child
        self._hit(path, "key", rule, self._removal())
        return _DROP if self.removing else child

    def visit_opaque(self, child: object, path: tuple[PathToken, ...]) -> object:
        if isinstance(child, str):
            names = is_placeholder_only(child)
            if names is not None:
                self._reference(path, "reference.placeholder", names)
                return child
            self._hit(path, "opaque_map", "opaque_map.scalar", self._removal())
            return _DROP if self.removing else child
        if child is None or isinstance(child, bool):
            return child
        if isinstance(child, (int, float)):
            if self.policy.opaque_maps == "strip":
                self._hit(path, "opaque_map", "opaque_map.scalar", self._removal())
                return _DROP if self.removing else child
            return child
        if not isinstance(child, Mapping) and not _is_sequence(child):
            return child
        if self.policy.opaque_maps == "classify":
            if isinstance(child, Mapping):
                return self.visit_mapping(child, path)
            return self.visit_sequence(child, path, opaque_list=True)
        position = len(self.hits)
        dropped: list[str] = []
        stripped = self.strip_opaque(child, path, (), dropped)
        if dropped:
            # The map's own hit precedes the references found inside it (document order).
            self._hit(path, "opaque_map", "opaque_map.value", self._removal(), names=tuple(dropped))
            self.hits.insert(position, self.hits.pop())
        return stripped if self.removing else child

    def strip_opaque(
        self,
        node: Mapping[object, object] | _Sequence,
        path: tuple[PathToken, ...],
        relative: tuple[PathToken, ...],
        dropped: list[str],
    ) -> object:
        self._enter(node, path)
        try:
            if isinstance(node, Mapping):
                name_field = None
                if relative and isinstance(relative[-1], int):
                    fields = _pair_fields(node)
                    name_field = fields[0] if fields else None
                mapping_output: dict[str, object] = {}
                for raw_key, child in node.items():
                    key = str(raw_key)
                    if key == name_field:
                        mapping_output[key] = child
                        continue
                    kept = self.strip_leaf(child, (*path, key), (*relative, key), dropped)
                    if kept is not _DROP:
                        mapping_output[key] = kept
                return mapping_output
            sequence_output: list[object] = []
            for index, item in enumerate(_iter_sequence(node)):
                kept = self.strip_leaf(item, (*path, index), (*relative, index), dropped)
                if kept is not _DROP:
                    sequence_output.append(kept)
            return sequence_output
        finally:
            self._leave(node)

    def strip_leaf(
        self,
        value: object,
        path: tuple[PathToken, ...],
        relative: tuple[PathToken, ...],
        dropped: list[str],
    ) -> object:
        if isinstance(value, str) and (names := is_placeholder_only(value)) is not None:
            self._reference(path, "reference.placeholder", names)
            return value
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, Mapping) or _is_sequence(value):
            return self.strip_opaque(value, path, relative, dropped)
        # Strings, numbers and any other scalar inside an opaque map are dropped.
        dropped.append(format_json_pointer(relative))
        return _DROP

    def visit_strings(self, child: object, path: tuple[PathToken, ...], visit_string: _StringVisitor) -> object:
        """Apply ``visit_string`` to a string value or to the string items of a list value."""

        if isinstance(child, str):
            return visit_string(child, path)
        if isinstance(child, Mapping):
            return self.visit_mapping(child, path)
        if not _is_sequence(child):
            return child
        self._enter(child, path)
        try:
            output: list[object] = []
            for index, item in enumerate(_iter_sequence(child)):
                item_path = (*path, index)
                result = visit_string(item, item_path) if isinstance(item, str) else self.visit(item, item_path)
                if self.removing and result is not _DROP:
                    output.append(result)
        finally:
            self._leave(child)
        return output if self.removing else child

    def visit_url_text(self, text: str, path: tuple[PathToken, ...]) -> object:
        names = placeholder_names(text)
        if names:
            self._reference(path, "reference.placeholder", names)
        clean, removed = sanitize_url(text)
        current = text
        if removed:
            self._hit(
                path, "url", "url.credentials", "sanitized" if self.removing else "reported", names=tuple(removed)
            )
            if self.removing:
                current = clean
        return self.scan_text(current, path)

    def visit_env_name(self, text: str, path: tuple[PathToken, ...]) -> object:
        names = is_placeholder_only(text)
        if names is not None:
            self._reference(path, "reference.placeholder", names)
            return text
        if _ENV_NAME.fullmatch(text.strip()):
            self._reference(path, "reference.env_name", [text.strip()])
            return text
        return self.scan_text(text, path)

    def visit_text(self, text: str, path: tuple[PathToken, ...]) -> object:
        names = is_placeholder_only(text)
        if names is not None:
            self._reference(path, "reference.placeholder", names)
            return text
        return self.scan_text(text, path)

    def scan_text(self, text: str, path: tuple[PathToken, ...]) -> object:
        value_hits = scan_value(text)
        if not value_hits:
            return text
        whole = _covers_whole_value(text, value_hits)
        action: HitAction = "removed" if self.removing and whole else "reported"
        patterns = tuple(dict.fromkeys(hit.pattern_id for hit in value_hits))
        self._hit(path, "value", "value.pattern", action, patterns=patterns)
        return _DROP if action == "removed" else text


def walk_and_classify(
    value: object,
    *,
    root_pointer: str = "",
    mode: WalkMode,
    policy: WalkPolicy = DEFAULT_WALK_POLICY,
) -> tuple[object, list[SecretHit]]:
    """Classify every key and string of a JSON tree.

    ``mode="remove"`` returns a cleaned copy (new containers; scalars are shared
    because they are immutable): values under secret keys are dropped
    (placeholder references kept when the policy says so), opaque-map values
    follow ``policy.opaque_maps``, URL values lose userinfo and credential
    parameters, and a string that is entirely a credential is dropped (list
    items are removed; a dropped root becomes ``None``). A credential inside
    longer text is reported and the text is kept.
    ``mode="detect"`` returns ``value`` itself and only reports.

    Hits are in document order; each pointer is ``root_pointer`` + the RFC 6901
    pointer of the value inside ``value``. Keys are stringified. Values that are
    neither JSON containers nor strings are opaque scalars and are not scanned.
    Raises ``SecretClassifierError`` for cycles and nesting deeper than
    ``MAX_WALK_DEPTH``.
    """

    if mode not in ("remove", "detect"):
        raise SecretClassifierError("invalid_mode", f"Unsupported walk mode: {mode!r}")
    if not is_json_pointer(root_pointer):
        raise SecretClassifierError("invalid_root_pointer", "root_pointer must be an RFC 6901 JSON Pointer")
    walker = _Walker(mode=mode, policy=policy, root_pointer=root_pointer)
    result = walker.visit(value, ())
    if mode == "detect":
        return value, walker.hits
    return (None if result is _DROP else result), walker.hits


def first_secret_hit(value: object, *, policy: WalkPolicy = STRICT_DETECT_POLICY) -> SecretHit | None:
    """First non-reference hit of a detect walk, or ``None`` when nothing is sensitive."""

    _unchanged, hits = walk_and_classify(value, mode="detect", policy=policy)
    return next((hit for hit in hits if hit.kind != "reference"), None)


__all__ = [
    "DEFAULT_WALK_POLICY",
    "MAX_WALK_DEPTH",
    "STRICT_DETECT_POLICY",
    "VALUE_PATTERN_IDS",
    "HitAction",
    "HitKind",
    "KeyClass",
    "PathToken",
    "SecretClassifierError",
    "SecretHit",
    "ValueHit",
    "WalkMode",
    "WalkPolicy",
    "classify_key",
    "first_secret_hit",
    "is_credential_query_param",
    "is_placeholder_only",
    "key_tokens",
    "normalize_key",
    "placeholder_names",
    "redact_jwts",
    "sanitize_url",
    "scan_value",
    "walk_and_classify",
]
