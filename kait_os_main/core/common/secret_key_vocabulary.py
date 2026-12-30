"""Key vocabulary of the secret classifier.

Private word lists of ``core.common.secret_classifier``: which key words name a
credential, which qualifiers make ``*_token``/``*_key`` an identifier, which
words only describe a credential, which keys hold URLs, opaque pass-through
maps or environment-variable references, and which JSON Schema keywords make
an object a parameter declaration. Only the classifier imports this module;
the decisions themselves live there.
"""

from __future__ import annotations


def _words(text: str) -> frozenset[str]:
    """A vocabulary written as space-separated key words."""

    return frozenset(text.split())


# Trailing words that describe the representation of a value, not what it is:
# ``api_key_value`` / ``private_key_pem`` / ``credentials_json`` are still the
# credential named by the word before them.
VALUE_MODIFIERS = _words(
    "value values raw plain plaintext encrypted enc b64 base64 hex str string text json pem der bytes "
    "data content literal"
)

# Heads that always name a credential.
SECRET_HEADS = _words(
    "secret secrets password passwords passwd pwd passphrase passcode credential credentials creds cookie "
    "cookies authorization apikey apikeys dsn pat jwt bearer"
)

# Word sequences that name a credential regardless of the head rule.
SECRET_COMPOUNDS: tuple[tuple[str, ...], ...] = (
    ("service", "account", "json"),
    ("service", "account", "info"),
    ("connection", "string"),
    ("conn", "string"),
    ("conn", "str"),
    ("access", "key", "id"),
)

# ``authorization*`` is a secret family except for these descriptive heads.
AUTHORIZATION_NON_SECRET_HEADS = _words(
    "type mode scheme method methods required policy server servers flow grant grants scope scopes status state"
)

# ``*_token`` never-list: tokenizer vocabulary and pagination cursors.
TOKEN_NEVER_QUALIFIERS = _words(
    "stop bos eos pad unk sep cls mask start end special eot eom eof newline image audio video think "
    "thinking delimiter separator boundary placeholder sentinel page next continuation cursor pagination"
)

# ``*_tokens`` is a count (``max_tokens``) unless the qualifier names credentials.
TOKEN_PLURAL_SECRET_QUALIFIERS = _words(
    "api access auth refresh bearer session oauth id bot secret personal sas jwt webhook verify verification app client"
)

# ``*_key`` never-list: identifier keys (cache keys, idempotency keys, sort
# keys, keyboard keys, public keys ...). Everything else ending in ``key`` is a
# credential family (``api_key``, ``hmac_key``, ``tavily_key``, ...).
KEY_NEVER_QUALIFIERS = _words(
    "public cache idempotency dedupe dedup deduplication foreign sort partition range policy profile "
    "scope entry order group grouped grouping task plan object pool trace index lookup route "
    "state config configuration filter role mindset model message edge snapshot document "
    "enable hold press hot shortcut keyboard modifier parameter param arg args argument variable var "
    "operator parser mime retry period purpose adapter canonical normalized generated cleaned "
    "import export reasoning type name label locale language lang translation field column "
    "attribute attr property prop header meta metadata unique composite join match cursor page dimension "
    "metric event item record row node pipeline processor thread conversation chat tenant namespace "
    "prefix suffix lock queue topic feature flag setting option category tag kind source target "
    "output input result response request run job batch step stage phase version revision schema template "
    "slot sheet table memory context window frame tab button mouse alias anchor skill "
    "tool workflow operation student course institution concurrency bucket file path asset image media "
    "audio video attachment view display map mapping dict json yaml sequence seq counter rank priority "
    "position shard region zone"
)

# ``pass`` is the head of a credential name unless it counts processing passes.
PASS_NEVER_QUALIFIERS = _words(
    "first second third single multi multiple one two final last next previous prev extra render review "
    "bypass compile build"
)

# A credential word followed by other words (``api_key_fallback``, ``token_list``,
# ``client_secret_new``) still names that credential unless every later word
# only describes it (``api_key_header``, ``secret_ref``, ``token_budget``).
EMBEDDED_CREDENTIAL_WORDS = _words(
    "secret secrets password passwords passwd pwd passphrase credential credentials creds apikey apikeys"
)
CREDENTIAL_DESCRIPTORS = _words(
    "id ids ref refs reference name names label hint placeholder arn env var path paths file files filename "
    "header headers param params parameter field fields location prefix format url uri endpoint policy type "
    "types kind mode method scheme source status required configured enabled count limit budget settings "
    "usage length ttl expires expiry expiration at seconds threshold total totals sum metrics stats"
)
# ``*_key`` before other words is a credential only after one of these qualifiers
# (``api_key_list``, ``secret_key_base``); ``virtual_key_code`` is not.
EMBEDDED_KEY_QUALIFIERS = _words(
    "api private secret secrets access signing encryption hmac master license subscription client app auth "
    "session service account shared storage consumer webhook bot integration"
)
# Boolean flags about a credential (``allow_api_key_fallback``, ``is_password_field``).
FLAG_PREFIXES = _words("allow allows enable disable use uses require requires has is include no skip accept")

URL_HEADS = frozenset({"url", "uri", "urls", "uris", "endpoint", "endpoints"})
URL_KEYS = frozenset({"url_template", "uri_template", "url_templates", "api_base"})

OPAQUE_MAP_KEYS = _words(
    "headers extra_headers default_headers http_headers request_headers custom_headers additional_headers "
    "extra_body extra_query query_params query_parameters params env envs env_vars environment_variables"
)

# ``auth``/``authentication`` blocks (``basic_auth``, ``proxy_auth`` ...) hold
# settings and credentials side by side: values are sensitive, booleans are not.
AUTH_BLOCK_HEADS = _words("auth authentication")
MCP_OPAQUE_SUFFIXES = frozenset({"servers", "server", "config", "configs", "settings"})

ENV_WORDS = frozenset({"env", "environment"})
ENV_REFERENCE_HEADS = frozenset({"var", "variable", "key", "keys", "name", "names"})

# ``[{"name": "Authorization", "value": "..."}]`` entries inside an opaque list.
PAIR_NAME_FIELDS = _words(
    "name key header header_name field field_name param param_name parameter parameter_name variable var var_name"
)
PAIR_VALUE_FIELDS = frozenset({"value", "header_value", "param_value", "parameter_value", "val"})

# JSON Schema containers whose object members declare parameters. A member is a
# declaration only when every key is a schema keyword and ``type`` names JSON
# types; its ``default``/``const``/``enum``/``example(s)`` are data of the
# declared name. Anything else under the container is walked as ordinary data.
SCHEMA_CONTAINER_KEYS = frozenset({"properties", "patternProperties", "$defs", "definitions"})
SCHEMA_KEYWORDS = frozenset(
    "type description title format enum const default examples example items properties patternProperties "
    "additionalProperties required $ref $id $schema $comment $defs definitions minimum maximum exclusiveMinimum "
    "exclusiveMaximum multipleOf minLength maxLength pattern minItems maxItems uniqueItems minProperties "
    "maxProperties allOf anyOf oneOf not if then else nullable readOnly writeOnly deprecated contentEncoding "
    "contentMediaType prefixItems contains propertyNames dependentRequired dependentSchemas".split()
)
SCHEMA_DATA_KEYWORDS = frozenset({"default", "const", "enum", "example", "examples"})
SCHEMA_SUBSCHEMA_KEYWORDS = frozenset(
    {"items", "additionalProperties", "not", "if", "then", "else", "contains", "allOf", "anyOf", "oneOf", "prefixItems"}
)
JSON_TYPES = frozenset({"string", "number", "integer", "boolean", "object", "array", "null"})


__all__ = [
    "AUTHORIZATION_NON_SECRET_HEADS",
    "AUTH_BLOCK_HEADS",
    "CREDENTIAL_DESCRIPTORS",
    "EMBEDDED_CREDENTIAL_WORDS",
    "EMBEDDED_KEY_QUALIFIERS",
    "ENV_REFERENCE_HEADS",
    "ENV_WORDS",
    "FLAG_PREFIXES",
    "JSON_TYPES",
    "KEY_NEVER_QUALIFIERS",
    "MCP_OPAQUE_SUFFIXES",
    "OPAQUE_MAP_KEYS",
    "PAIR_NAME_FIELDS",
    "PAIR_VALUE_FIELDS",
    "PASS_NEVER_QUALIFIERS",
    "SCHEMA_CONTAINER_KEYS",
    "SCHEMA_DATA_KEYWORDS",
    "SCHEMA_KEYWORDS",
    "SCHEMA_SUBSCHEMA_KEYWORDS",
    "SECRET_COMPOUNDS",
    "SECRET_HEADS",
    "TOKEN_NEVER_QUALIFIERS",
    "TOKEN_PLURAL_SECRET_QUALIFIERS",
    "URL_HEADS",
    "URL_KEYS",
    "VALUE_MODIFIERS",
]
