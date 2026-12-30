# Moonshot AI Kimi Direct Provider

This directory owns Kimi-specific request and response normalization for Moonshot AI's OpenAI-compatible Chat Completions API.

## Endpoint and authentication

- Default base URL: `https://api.moonshot.ai/v1`
- Preferred environment variable: `MOONSHOT_API_KEY`
- Compatibility environment variable: `KIMI_API_KEY`

## Organization, project, and network boundary

Kimi organization administration is a console/control-plane concern, not a Chat Completions request contract. KAIT Direct consumes the project-issued API Key as an opaque bearer credential and does not send `organization_id`, `project_id`, member identity, project budget, or IP-whitelist configuration in model requests.

- Complete organization verification in Kimi Open Platform before relying on organization administration features. The organization ID is an operator-facing identifier shown on the verification page; it is not a Kimi Chat request parameter.
- Create API Keys inside projects and prefer one key per project member. Project-key usage is attributed to that project by Kimi; removing a member invalidates the keys created by that member.
- All projects share the organization's account balance and organization-level rate limits. Daily/monthly project budgets and project TPM limits are configured in the Kimi console, and budget enforcement may lag by about 10 minutes. KAIT must not duplicate those counters as Direct truth.
- Organization balance alerts are console-managed. The separate `GET /v1/users/me/balance` API can read balance with the same bearer secret, but Kimi LLM Direct does not poll it before each generation or treat a preflight balance read as authoritative admission.
- The organization IP whitelist is also console-managed. It accepts at most 20 public IPv4 addresses or IPv4 CIDR ranges; IPv6, private, loopback, link-local, carrier-grade NAT, multicast, and reserved ranges are rejected. Saving replaces the existing list, while saving an empty list disables source-IP restriction.
- Before enabling the whitelist, deploy KAIT behind a fixed public IPv4 egress and register the actual NAT, proxy, gateway, or corporate-network egress address. A provider `403 permission_denied_error` stating that the IP is not allowed requires an organization administrator to update the console allowlist; changing prompts or adding request fields cannot fix it.
- Kimi returns both transient and permanent conditions under HTTP 429. `engine_overloaded_error` and `rate_limit_reached_error` remain retryable within the bounded transport policy; `exceeded_current_quota_error` requires balance/billing or project-budget remediation and is projected by the provider runner as non-retryable.

## Current model families

- `kimi-k3`: 1M context, native image/video understanding, always-on reasoning, and OpenAI-compatible top-level `reasoning_effort`. Supported values are `"low"`, `"high"`, and `"max"`; omitted or invalid values use the documented `"max"` default. `max_completion_tokens` defaults to 131072 with a 1048576 maximum.
- `kimi-k2.7-code` and `kimi-k2.7-code-highspeed`: 256K coding models with always-on thinking and Preserved Thinking; the provider omits the optional `thinking` request object for these models.
- `kimi-k2.6`: 256K general model with configurable `thinking.type` and optional `thinking.keep="all"`.
- `kimi-k2.5` and the six `moonshot-v1-*` text/vision IDs retired from the public API on August 31, 2026; the vendor documents HTTP 404 for these IDs. They live in auth-scoped `retired_models`, not the selectable catalog. Existing parameter/replay code remains for historical compatibility; registry construction rejects these saved API selections explicitly, without substituting another model.

The discontinued Kimi K2 preview/thinking slugs are not advertised by the manifest.

## Multi-turn ownership boundary

The Kimi API is stateless. Each request must receive the chronological conversation context that the caller wants the model to use, including user and assistant turns. In KAIT, that does **not** make this Direct provider the owner of a mutable `messages` list:

- `ContextManager` assembles the leading system prompt, model-visible durable history, and latest user input.
- `ChatHistoryFilter` and `HistoryMessageConverter` load persisted session history and preserve complete assistant/tool-call turns.
- `TokenBudgetManager` and session compaction own token-aware history trimming and summarized replacement; KAIT does not hard-code the documentation example's latest-20-message policy here.
- Conversation persistence and session admission own durable per-session storage, user isolation, and concurrent turn identity.

This provider only serializes the already assembled `Message` list into Kimi's OpenAI-compatible `messages` request and restores provider-specific `reasoning_content` where the selected Kimi model requires it.

## Provider-owned normalization

`provider.py` uses one request builder for streaming and non-streaming calls. It:

1. Maps `max_completion_tokens`, legacy `max_tokens`, and `max_output_tokens` inputs to the current `max_completion_tokens` request field.
2. Omits fixed sampling parameters for K3 and K2.x while retaining configurable sampling for Moonshot V1.
3. Applies K3 top-level `reasoning_effort` (`low` / `high` / `max`, default `max`), removes K2.x `thinking` configuration from K3 requests, and applies model-specific `tool_choice` restrictions.
4. Replays complete structured assistant history for K3 and K2.7, including both `reasoning_content` and `tool_calls`; K2.6 preserves all history only with `thinking.keep="all"`, while default K2.6 replay is limited to the active tool-call loop after the latest user message.
5. Accepts Kimi vision inputs only as base64 data or Moonshot `ms://<file-id>` references, rejects public image URLs, and normalizes uploaded videos to `video_url: {"url": "ms://<file-id>"}`.
6. Leaves Kimi context caching automatic for every model request without synthesizing cache IDs or TTLs. Because switching K3 `reasoning_effort` levels invalidates prefix-cache hits, applications should choose `low`, `high`, or `max` before a conversation and avoid switching it mid-session.
7. Passes global `tools` and `response_format` through the OpenAI SDK boundary, projects K3 message-level dynamic tool declarations in place, rejects deprecated `functions`/`function_call` compatibility fields, and builds KAIT response schemas as `response_format.json_schema` with `strict: true` by default.

## Automatic Context Caching

Kimi automatically identifies and reuses repeated initial request context. Direct therefore sends the normal chronological `messages` and tool definitions; it does not create caches, retain a cache ID, manage a TTL, or make a preliminary cache API call.

- The upper context assembly should keep large fixed prefixes stable and at the beginning. Kimi specifically recommends placing fixed large knowledge context before the system message, then appending user and assistant turns. Direct preserves whatever chronological order the upper context owner supplies instead of silently reordering messages for cache optimization.
- Automatic caching applies to every model request advertised by this provider. It is not a model invocation mode and requires no manifest configuration toggle.
- The Chat Completions API separately accepts an optional `prompt_cache_key` as a stable agent/session optimization hint. KAIT passes it only when an upper caller explicitly supplies one; its absence does not disable automatic context caching, and it is not treated as a manually managed cache ID.
- Context Caching and RAG solve different problems. Repeated fixed context can benefit from automatic caching, while extremely large corpora with variable query directions remain an upper RAG/retrieval architecture decision rather than a responsibility of Kimi Direct.
- Cache-hit billing and latency are provider-side outcomes. KAIT preserves reported `cached_tokens` usage when Kimi returns it but does not claim a hit before observing provider usage metadata.

## Dynamically Loaded Tools

Kimi K3 can load function definitions at a specific point in the conversation by inserting a canonical `Message.system(tools=[...])`. Direct serializes that message as `{"role": "system", "tools": [...]}` and deliberately omits `content`.

```python
dynamic = Message.system(
    tools=[
        {
            "type": "function",
            "function": {
                "name": "Calculator",
                "description": "Evaluate one arithmetic expression",
                "parameters": {
                    "type": "object",
                    "properties": {"expr": {"type": "string"}},
                    "required": ["expr"],
                },
            },
        }
    ]
)
result = await provider.ainvoke(
    [Message.user("Help me compute 23 * 47."), dynamic]
)
```

- The declaration is position-sensitive and becomes available from that system message onward. Direct preserves the caller-supplied message order.
- Every injected entry must be a complete OpenAI-format function definition with `name`, `description`, and `parameters`; a name-only reference to a global tool fails fast.
- Message-level tools coexist with top-level global tools configured on the provider. Direct does not merge, deduplicate, or replace either declaration set.
- The contract is K3-only. If a message-level declaration is sent to K2.7, K2.6, K2.5, or Moonshot V1, Direct fails before the provider can return the documented tokenization error.
- A dynamic-tool system message cannot carry content. Canonical `content=None` is represented internally as an empty content list, then omitted at the provider boundary; any real content fails fast.
- Declarations are request-scoped. The upper application decides whether to include the message again on a later request; Direct does not retain a server-side or provider-local tool registry.
- Kimi exposes no dedicated tool-search API. A `search_tools` function, catalog lookup, candidate selection, and subsequent message insertion belong to upper application/tool orchestration rather than Kimi Direct.

## Legacy provider-native web search

The provider manifest catalogs one fixed native tool, `web_search`, so Studio can expose it through the standard native-tools panel. The Studio toggle persists `use_web_search=true`; Kimi Direct normalizes that flag to the existing exact declaration `{"type":"builtin_function","function":{"name":"$web_search"}}` and reuses the established arguments-echo continuation path.

- Explicit callers may still place the exact builtin declaration in `tools`; the toggle path deduplicates it rather than adding a second declaration.
- Formula tools are not projected as this fixed catalog entry because their declarations are loaded dynamically from configured Formula URIs and execute through request-scoped UTCP/Fiber.
- K3 dynamically loaded tools are also separate: they are message-level function declarations, not selectable provider builtins.
- Moonshot's legacy web-search documentation is marked as being updated/outdated, so this surface is compatibility support rather than an availability, stability, or pricing guarantee.

## Official Formula tools

KAIT can bind official Moonshot Formula tools when the processor config includes `formula_uris`, for example `['moonshot/convert:latest', 'moonshot/date:latest']`.

- `ToolBindingManager` fetches each declaration from `/formulas/{formula_uri}/tools` during binding and validates ordinary OpenAI-format function definitions.
- Formula function names must be unique across configured formulas and must not collide with existing request/system tools. The exact official function name is registered in request-scoped UTCP; no `custom_` alias is synthesized.
- The UTCP manual uses provider type `kimi_formula`. Its manifest-backed handler POSTs the original function name and JSON-encoded arguments to `/formulas/{formula_uri}/fibers`.
- A succeeded Fiber returns `context.output`, or opaque `context.encrypted_output` when output is protected. Non-succeeded statuses fail closed with Fiber status/id/error detail.
- Formula tools are distinct from legacy provider-native `$web_search`; they are not routed through the arguments-echo shortcut.
- Credentials remain in the normal Kimi/Moonshot runtime secret path (`MOONSHOT_API_KEY`, with `KIMI_API_KEY` compatibility fallback). Formula manuals do not persist secrets.
- Official `web-search` is currently documented as being updated/outdated; KAIT does not promise stability, price, availability, or freedom from temporary rate limits.

## Tool Choice

Kimi treats `tool_choice` as a request-scoped selection constraint over the callable tools declared for that generation:

- Omitting the field is equivalent to `"auto"`; the model decides whether the turn needs a tool.
- `"none"` forbids tool calls for the current request.
- `"required"` forces at least one tool call and therefore fails fast unless at least one callable tool is declared. K3 supports this together with its always-on thinking; K2.7 Code and K2.6 retain their documented lack of `required` support, and K2.5 rejects it while thinking is enabled.
- A specific function uses `{"type":"function","function":{"name":"..."}}`. Direct validates that the named function exists in the current top-level tool declarations. Kimi returns HTTP 400 when a specific function is forced while thinking is enabled, so Direct rejects that combination before transport rather than silently changing caller intent.
- `tool_choice` changes do not invalidate Kimi's prefix cache. Upper orchestration may therefore use the documented tool-search sequence—`required` for a first `search_tools` turn, then `auto` after candidate tools are loaded—without treating the selection mode as a cache-key boundary.
- Invalid or unsupported force modes fail closed. Direct no longer drops them and falls back to provider-default `auto`, because that could bypass mandatory retrieval or database workflows.

The manifest exposes the enum selector on the directly evidenced K3 surface. Programmatic callers may still use the model-specific runtime forms described above; named-function objects remain a raw request configuration rather than a select option.

## Tool Calls complete-flow boundary

- Top-level tools use OpenAI-format `tools` entries. Kimi may return zero, one, or multiple `tool_calls`; Direct preserves every call together with any non-empty assistant explanation content.
- Each tool call's serialized JSON arguments are parsed into canonical `args`. Malformed JSON or a non-object JSON value is preserved as `invalid_tool_arguments` so the upper ToolExecutor can fail closed instead of executing an empty request silently.
- The upper recursion/orchestration layer executes tools, appends the assistant message containing the original `tool_calls`, and then appends one matching `role="tool"` message per `tool_call.id`. Direct only serializes and parses this history; it does not run the documented while-loop itself.
- Streaming calls are accumulated independently by `index`. Assistant content may arrive before `delta.tool_calls`; function names/IDs can appear in the first fragment while arguments continue across later fragments.
- KAIT uses `tools`/`tool_calls` only. Deprecated `functions` and `function_call` fields are not forwarded through Kimi `extra_body`.
- Moonshot validates function `parameters` against its MFJS subset, which supports `anyOf` but not `oneOf`/`allOf` and requires every union branch to be self-contained. Kimi Direct first applies the shared model-facing sanitizer, then recursively distributes parent constraints and multiple combiners into provider-local `anyOf` branches, including unions nested under array `items`. It fails closed if expansion would exceed Moonshot's 10-branch request limit; the shared cross-provider schema remains unchanged. Exact target/update validation remains owned by the runtime tool handler.

## JSON Mode and Structured Output

Kimi exposes two distinct `response_format` contracts, and this provider keeps them separate:

- **JSON Mode** uses `{"type": "json_object"}`. The system or user prompt must define the expected object fields and types; a concrete object example plus field explanations is the recommended prompt shape. Kimi documents object output only, so callers must not request a top-level JSON array or another non-object JSON value.
- **Structured Output** uses `{"type": "json_schema", "json_schema": ...}`. When KAIT supplies `response_schema`, it remains the higher-precedence owner and the provider builds this strict schema form instead of JSON Mode.
- In either mode, Kimi's raw `message.content` is a serialized string. Direct preserves that text rather than calling `json.loads`; the application that requested structured data owns parsing and domain validation.
- `finish_reason="length"` means the output hit its token limit. In JSON Mode the string can therefore be truncated and unparseable even though the transport request itself succeeded. KAIT normalizes this to `response_status="incomplete"` with `incomplete_details.reason="max_output_tokens"`; callers must check completion metadata before parsing and should budget `max_completion_tokens` for the expected object size.
The manifest exposes prompt-guided JSON Mode separately from schema-constrained Structured Output for active `kimi-k3` and `kimi-k2.6`. The guide's `kimi-k2.5` example is historical following its August 31, 2026 retirement; it does not restore catalog admission. Broader model support is not inferred here.

## Partial Mode

Kimi Partial Mode continues generation from a caller-supplied assistant prefix. KAIT exposes it as a provider-local message serialization contract rather than a processor-wide mutable conversation mode:

```python
prefix = Message.assistant(
    "Dear customer, hello,",
    metadata={"kimi_partial": True},
)
result = await provider.ainvoke([Message.user("Hello?"), prefix])
complete_reply = "Dear customer, hello," + extract_text(result.content)
```

- Exactly one partial message is allowed, and it must be the final message with `role="assistant"`.
- Direct serializes its canonical text parts as one prefix string and sends `partial: true`. Unsupported multimodal/tool parts fail fast instead of being silently dropped.
- `Message.name` is preserved on that final message. An empty text prefix plus `name` can reinforce a role-play character identity.
- Kimi returns only the newly generated suffix. The caller owns concatenating the original prefix with the returned content; Direct does not duplicate the prefix in the canonical response.
- To continue a response whose finish metadata is `length`, create the final partial assistant message from the already generated visible text. If thinking was enabled, preserve the previous reasoning as a canonical `thinking` content part or as `metadata["reasoning_content"]`; the provider sends it beside the prefix even when ordinary K2.6 historical Preserved Thinking is not enabled.
- K3 thinking consumes the output budget before visible content. If truncation occurs while the visible prefix is still empty, continuation has no visible point to resume and can effectively restart; choose a large enough `max_completion_tokens` for the content phase.

The manifest advertises Partial Mode for the active, directly evidenced `kimi-k3` and `kimi-k2.6` models. K2.5's retained serialization contract is historical, not active admission. K2.7 Code and Moonshot V1 support are not inferred.

## Automatic Reconnection

The official reconnection guide is an application-level **non-streaming whole-request retry example**: it rebuilds the same stateless Chat Completions request, catches an exception, waits one second, and tries again. KAIT maps that intent to the existing OpenAI SDK transport retry owner instead of adding a second unconditional `except Exception` loop inside Kimi Direct.

- `max_retries` is the bounded retry count after the initial request. The default is `2`, matching the SDK transport default; `0` disables retry, and `99` corresponds to at most 100 total attempts as in the guide's `max_attempts=100` loop.
- The transport retries connection failures, request timeouts, HTTP 408/409, HTTP 429, and HTTP 5xx responses. It honors a reasonable `Retry-After` value and otherwise applies bounded exponential backoff with jitter.
- Kimi's documented retryable situations include transient concurrency/rate-limit errors such as `engine_overloaded_error` and `rate_limit_reached_error`, plus 500/503 server failures. The same HTTP 429 family can also represent insufficient quota, so retries remain bounded and terminal errors still escape to the upper runtime.
- Invalid requests, authentication/permission failures, and missing resources are not converted into provider-local retry loops. Cancellation also propagates rather than being swallowed.
- Retry policy participates in the pooled-client key. Two Kimi provider instances using the same credential/endpoint but different retry budgets therefore cannot silently share the wrong transport policy.
- This setting is transport-level and model-independent; it does not alter messages, reasoning parameters, tool state, or prefix-cache identity.

Streaming safety is stricter: SDK retry may recover failures while opening the HTTP response, before any model delta is visible. Once KAIT has emitted a reasoning/content/tool-call delta, Kimi Direct never replays the request automatically. A later EOF without `data: [DONE]` remains an incomplete-stream error, because replay could duplicate visible text, tool calls, cost, or side effects. An upper owner may start a new explicit turn or use Partial Mode with a caller-controlled prefix, but Direct does not silently splice two generations together.

## Streaming transport contract

Kimi streaming is SSE (`Content-Type: text/event-stream`). The provider uses the raw OpenAI SDK streaming response boundary because the SDK's high-level iterator stops on both `data: [DONE]` and a clean EOF without exposing which terminal condition occurred.

- `data: [DONE]` is the only successful transport-completion authority. A `finish_reason` chunk is retained as response metadata but is not emitted as completed until `[DONE]` has arrived.
- If the connection ends without `[DONE]`, the provider raises an incomplete-stream error instead of silently accepting the partial assistant message.
- The final Kimi chunk's `choices[0].usage` is normalized to KAIT's `usage_metadata` event. The OpenAI-style top-level `usage` shape shown on the general Chat API page is accepted as a compatibility fallback.
- Early consumer cancellation closes/discards the remaining HTTP stream; the provider does not replay or duplicate already emitted output.
- K3, K2.7 Code, and K2.6 do not support multiple choices (`n > 1`). KAIT already omits fixed sampling parameters, including `n`, for current Kimi models.

The provider does not automatically invoke the token-estimation endpoint after an interrupted stream. Exact billing usage is unavailable without the terminal usage chunk; accounting/retry policy belongs to the upper runtime rather than silently issuing a second provider request from this transport loop.

## Deliberate exclusions

Formula execution remains outside the Kimi Chat transport: the dedicated `KimiFormulaService` and manifest-backed `kimi_formula` handler own `/tools` declaration loading and `/fibers` execution. Partial Mode is intentionally limited to the provider-local final-message contract described above; Direct does not automatically retry every `length` response or mutate/persist the caller's conversation history.

## Official references

- `https://platform.kimi.ai/docs/overview`
- `https://platform.kimi.ai/docs/guide/org-best-practice`
- `https://platform.kimi.ai/docs/api/balance`
- `https://platform.kimi.ai/docs/api/chat`
- `https://platform.kimi.ai/docs/guide/multi-turn-chat`
- `https://platform.kimi.ai/docs/guide/utilize-the-streaming-output-feature-of-kimi-api`
- `https://platform.kimi.ai/docs/guide/auto-reconnect`
- `https://platform.kimi.ai/docs/api/errors`
- `https://platform.kimi.ai/docs/guide/migrating-from-openai-to-kimi`
- `https://platform.kimi.ai/docs/api/models-overview`
- `https://platform.kimi.ai/docs/guide/use-kimi-k2-thinking-model`
- `https://platform.kimi.ai/docs/guide/use-thinking-effort`
- `https://platform.kimi.ai/docs/guide/kimi-k3-tool-calling-best-practice`
- `https://platform.kimi.ai/docs/guide/use-kimi-api-to-complete-tool-calls`
- `https://platform.kimi.ai/docs/guide/use-tool-choice`
- `https://platform.kimi.ai/docs/guide/use-kimi-vision-model`
- `https://platform.kimi.ai/docs/guide/response_format`

- `https://platform.kimi.ai/docs/guide/use-json-mode-feature-of-kimi-api`
- `https://platform.kimi.ai/docs/guide/use-partial-mode-feature-of-kimi-api`
- `https://platform.kimi.ai/docs/guide/use-context-caching-feature-of-kimi-api`

- `https://platform.kimi.ai/docs/guide/use-dynamic-tool-loading`