# DeepSeek Direct Provider

This directory is the provider-local SSOT for the official DeepSeek V4 API contract.

## Models

| Model | Context | Maximum output | Chat | Responses | FIM |
|---|---:|---:|---|---|---|
| `deepseek-v4-flash` | 1M | 384K | yes | explicit, stateless | no |
| `deepseek-v4-pro` | 1M | 384K | yes | explicit, stateless | beta only |

Legacy slugs such as `deepseek-chat`, `deepseek-reasoner`, R1, Speciale, and
vision variants are intentionally not part of the Direct catalog.

## Transport ownership

- Chat Completions request/response/usage normalization is owned here.
- The shared OpenAI formatter is used for OpenAI-compatible message and tool wire shapes.
- The shared OpenAI Responses parser/stream runtime is reused only when
  `deepseek_transport="responses"` is explicitly selected on
  `deepseek-v4-flash` or `deepseek-v4-pro`.
- Responses always sends full history. `previous_response_id`, `store`,
  `conversation`, OpenAI `include`, background, context management, and other
  OpenAI-only request fields are removed.
- Both Responses invoke and stream preserve `text.format` schemas and project configured effort to `reasoning.effort`; local `config` is removed before the SDK call. Installed OpenAI SDK with mock HTTP owns this regression, not a permissive client-only fake.

## Thinking

Thinking is enabled by default.

```python
config={"thinking": {"type": "enabled"}, "reasoning_effort": "high"}
```

Supported values:

- `thinking.type`: `enabled` or `disabled`
- `reasoning_effort`: `low`, `high` or `max`

When thinking is enabled, sampling knobs (`temperature`, `top_p`,
`frequency_penalty`, `presence_penalty`) are omitted because DeepSeek does not
apply them to thinking generation.

DeepSeek requires `reasoning_content` during a thinking + tool continuation.
KAIT replays it only for the active assistant tool-call message after the most
recent user turn. Historical reasoning traces are not replayed.

## Tools and JSON output

Normal function tools use the stable endpoint. Strict tools require explicit
beta opt-in:

```python
config={"deepseek_beta": True, "tools_strict_mode": True}
```

Strict mode sets `strict: true`; every object node receives a full `required`
list and `additionalProperties: false`.

Chat accepts only configured `response_format.type=text|json_object`. JSON Object does not guarantee schema conformance. Chat rejects `set_response_schema()` and explicit `json_schema` before calling the client, without silently weakening the request. Explicit Responses transport maps `set_response_schema()` to `text.format` in both invoke and stream; the model-wide structured-output flag is retained, while the provider support query is transport-aware.

## Assistant prefix

Assistant prefix completion is beta-only. Put the prefix text on the final
assistant message metadata:

```python
Message.assistant("", metadata={"deepseek_prefix": "The answer is"})
```

With `deepseek_beta=true`, the provider sends that final assistant message as
`{"content": "The answer is", "prefix": true}`. Without beta opt-in it raises
an explicit error.

## FIM

FIM is deliberately separated from regular `ainvoke`:

```python
result = await provider.afim_complete(
    "def fibonacci(n):\n    ",
    suffix="\nprint(fibonacci(10))",
)
```

Contract:

- model must be `deepseek-v4-pro`
- `deepseek_beta=true` is required
- the SDK `/completions` surface is used
- `max_tokens` must be an integer in `1..4096` (booleans rejected); omission retains the KAIT default of 128
- return shape is `{"text", "finish_reason", "usage"}`

## Remaining admission boundaries

No new vision preview/model entry is admitted here. Broader Responses mapping (non-thinking sampling, user, web search, explicit format config and tool/replay combinations) remains separate validation work. Current official Chat compatibility aliases `medium`/`xhigh` to `high` are not implemented by the strict local effort selector. Offline SDK wire tests are not paid API/account or deployed-runtime acceptance.

## Usage and cache projection

Chat usage normalizes:

- `prompt_tokens`
- `completion_tokens`
- `total_tokens`
- `cached_tokens` / `cache_hit_tokens`
- `cache_miss_tokens`
- `reasoning_tokens` when present

Responses usage additionally receives cache hit/miss aliases after the shared
Responses normalizer runs.

Official pricing in the manifest is per million tokens:

- Flash: cache hit `$0.0028`, input `$0.14`, output `$0.28`
- Pro: cache hit `$0.003625`, input `$0.435`, output `$0.87`

## Official documentation

- `https://api-docs.deepseek.com`
- `https://api-docs.deepseek.com/api/create-chat-completion`
- `https://api-docs.deepseek.com/guides/thinking_mode`
- `https://api-docs.deepseek.com/guides/tool_calls`
- `https://api-docs.deepseek.com/guides/json_mode`
- `https://api-docs.deepseek.com/guides/prefix_caching`
- `https://api-docs.deepseek.com/api/create-completion`
