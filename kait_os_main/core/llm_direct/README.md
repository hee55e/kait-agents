# LLM Direct

`core/llm_direct` is the provider-facing runtime for direct LLM calls. It owns
provider manifests, protocol formatters, provider-specific invocation code, and
shared request/runtime utilities.

This directory is not a catch-all. Keep these boundaries stable:

- `base.py`
  Provider runtime base class. Manifest loading, formatter resolution, and
  capability lookup start here.
- `message.py`
  Internal request/response message contract for provider calls.
- `credential_boundary.py`
  `DirectLLM.ainvoke` and `astream` apply the same mandatory, copy-on-change
  projection to message content and historical call arguments. It screens
  recognized credential values, labels and URLs; it does not inspect arbitrary
  private prose, media bytes, opaque replay data, provider auth or tool schemas.
  Treat signatures in prose as credentials. Use resolved media rather than
  handing a provider a bearer link. Do not edit signed assistant text: stop
  before sending if projection would invalidate the signature. Unchanged
  history, call/result identity and ordering stay intact. See
  `tests/test_llm_direct_credential_boundary_contract.py`.
- `providers/`
  Provider implementations plus provider manifests. Provider manifests are the
  UI/schema SSOT for supported models, auth, config options, and native tools.
- `formatters/`
  Protocol-shape serializers only. Formatters should not own auth, transport,
  or model capability logic.
- `schemas/`
  Shared schema registry/helpers used by providers and runtime surfaces.
- `utils/`
  Cross-provider helpers. Keep runtime/auth helpers here only when they are
  genuinely provider-agnostic.

## Structure Rules

- Provider manifest changes are not enough on their own.
  If runtime behavior changes, update the provider code and add a contract test.
- Formatter changes belong under `formatters/`, not inside provider transport
  modules, unless the API shape is provider-specific and cannot be shared.
- Model capability normalization belongs in provider compatibility layers.
  Do not spread model-ID branching across invocation code.
- Native tool support is a three-part contract:
  1. provider manifest declaration
  2. runtime builder/normalizer
  3. response/event conversion plus tests
- If a provider-native tool introduces non-message Responses items
  (for example apply-patch call/output items, tool search call/output items,
  file search call items, MCP approval/list/call items, shell call/output
  items, code-interpreter call reference items, image generation call
  reference items, or computer call/output items), update the formatter and
  response-stream parser together. If the tool also adds message annotations
  (for example container-file citations), update final-response metadata
  parsing and tests in the same change. Do not patch only the manifest.
- When a provider consumes semantic SSE events, keep official lifecycle and
  alias event names (`*.delta`, `*.done`, annotation-added, created/completed,
  error) normalized inside the provider stream parser. Do not leak SDK-version
  naming drift upward as a second contract.
- Transport-specific APIs such as OpenAI Responses WebSocket mode are separate
  runtime entrypoints, not drop-in `ainvoke` / `astream` variants. Do not
  advertise or partially passthrough them until a real transport loop exists.
- Webhook receivers, signature verification, and callback HTTP endpoints belong
  in application/router/services layers, not provider invocation mixins.
  Providers may expose request knobs that create async jobs, but inbound event
  delivery is a separate runtime surface.
- Do not reintroduce deprecated legacy tool surfaces when a standard tool
  already exists.
  For OpenAI local execution, normalize on `shell` with
  `environment.type="local"` instead of reviving the older `local_shell`
  contract.

## Provider Change Map

- Add or update a model:
  Touch `providers/<provider>/manifest.json`, the provider compatibility layer,
  and model capability tests.
- Add a provider-native tool:
  Touch `providers/<provider>/manifest.json`, the native tool builder, and any
  response conversion code required for tool events.
- Add a retrieval or vector-store API:
  Prefer `core/rag_direct/` unless the capability exists only as an in-call
  model-native tool payload.
- Add a new provider:
  Create `providers/<name>/manifest.json`, `provider.py`, and reuse an existing
  formatter when protocol-compatible. Add a new formatter only when the message
  protocol truly differs.

## OpenAI Notes

OpenAI is split more finely than most providers because it has separate
Responses/Chat surfaces, model-family compatibility rules, and native tools.
Use [providers/openai/README.md](providers/openai/README.md)
as the maintenance map before editing that provider.

## Grok Notes

Grok reuses the shared OpenAI-compatible Responses runtime and keeps only
xAI-specific contract differences in the provider overlay. Use
[providers/grok/README.md](providers/grok/README.md)
as the maintenance map before editing that provider.

## Gemini Notes

Gemini provider-specific request/config/tool contracts now live in
[providers/google/README.md](providers/google/README.md).
Use that file as the maintenance map before editing the Google provider.

## Anthropic Notes

Anthropic request rules should stay centralized in
`providers/anthropic/modules/request_contract.py`.

- Behavioral prompting belongs in upstream context/system prompt builders, not
  provider transport code. Keep provider code focused on protocol contracts.
- Anthropic effort-capable models (Opus 4.6, Sonnet 4.6, Opus 4.5) use
  `output_config.effort`.
- `output_config.effort=max` is Opus 4.6 only. Cap Sonnet 4.6 `xhigh` inputs to
  `high`, and cap Opus 4.5 `xhigh` to `high`, instead of forwarding an invalid
  `max`.
- Anthropic structured outputs belong under `output_config.format`, and only
  Opus 4.6, Sonnet 4.6, Opus 4.5, Sonnet 4.5, and Haiku 4.5 should advertise
  that capability.
- Anthropic citations are request-level source annotations, not a new text
  transport. Preserve `citations` on assistant text blocks instead of dropping
  them during block serialization.
- Anthropic search results are first-class request blocks. Preserve
  `search_result` / `request_search_result` as-is in top-level user content and
  nested `tool_result.content`; do not coerce RAG results into document
  workarounds.
- Anthropic vision already supports direct `image` blocks with `source.type`
  `base64` / `url` / `file`. Preserve those blocks as-is when they already
  match Anthropic shape; only normalize foreign wrappers like `image_url`.
- Anthropic citations and `output_config.format` are mutually exclusive. Fail
  fast before sending that combination instead of relying on a downstream 400.
- Citation enablement is all-or-none per request for Anthropic citable source
  blocks. Validate mixed `citations.enabled` settings before sending, including
  search results nested under `tool_result.content`.
- If any Anthropic request block uses `source.type=file`, add the
  `files-api-2025-04-14` beta header automatically instead of requiring callers
  to remember a transport-only toggle.
- Treat Anthropic file-backed `document` / `image` blocks and
  `container_upload` blocks as transport contracts. Preserve caller-provided
  `file_id` blocks as-is instead of wrapping them in local upload abstractions.
- Anthropic Files API lifecycle should stay an explicit provider helper surface
  (`aupload_file`, `alist_files`, `aretrieve_file_metadata`, `adelete_file`,
  `adownload_file`), not an `ainvoke`/`astream` model capability.
- Do not advertise `files`, `files_api`, or `file_lifecycle` as generic
  Anthropic model capabilities. Files are a workspace-scoped beta resource, and
  anthropic-compatible alternate endpoints may not implement them even if the
  Messages surface does.
- Anthropic Message Batches are a separate workspace-scoped async API surface,
  not an `ainvoke`/`astream` variant. Do not advertise `batch_processing` /
  `batches` / `message_batches` as model capabilities until `llm_direct`
  exposes a real batch runtime entrypoint.
- Anthropic stream parsing should key off `content_block_delta.delta.type`.
  Do not rely on legacy top-level thinking events or on stop events carrying a
  fully-hydrated tool input object.
- Preserve Anthropic tool-level `eager_input_streaming` when forwarding UTCP
  tools so fine-grained input JSON streaming can reach the API.
- Do not coerce malformed Anthropic fine-grained tool input into `{}`. Preserve
  the raw partial JSON on the emitted `tool_call`, and bounce it back as a
  wrapped error payload (`{"INVALID_JSON": ...}`) instead of executing the
  tool with corrupted args.
- Preserve top-level tool `strict: true` only for Anthropic models that support
  structured outputs. Do not silently claim strict mode on older Claude 4
  models.
- Claude Sonnet 4.6 still supports manual extended thinking; expose that
  choice explicitly instead of baking it into stream transport code.
- `supported_models` must contain only callable models. Keep retired models in
  separate metadata instead of leaving them selectable in the main list.
- Do not synthesize assistant prefills or placeholder text for empty Anthropic
  assistant turns. Drop empty turns instead of mutating history with fake text.
- Keep Anthropic `tool_result` batches pure. Do not append explanatory text
  blocks after `tool_result` items in the same user turn.
- When thinking is enabled or adaptive, forced tool choice (`any` / named tool)
  is invalid. Normalize those requests back to `auto` instead of sending an
  API-error combination.
- Manual extended thinking should add the interleaved-thinking beta header only
  for Anthropic models that still require it. Do not send it to Opus 4.6.
- Long-context prompt shaping should keep retrieved/reference material before
  the final user query. Current context assembly already appends `user_prompt`
  after system/history context; preserve that ordering.
- Anthropic 1M context is a transport-only beta header
  (`context-1m-2025-08-07`), not a second compaction runtime. Auto-add it only
  for Opus 4.6 / Sonnet 4.6 / Sonnet 4.5 / Sonnet 4 when callers explicitly
  opt in (`context_1m=true`) or request an input/context budget above 200K.
  Fail fast on unsupported models instead of silently pretending 1M is active.
- Anthropic context awareness is model-side behavior. Do not synthesize
  `<budget:token_budget>` or token-usage system warnings inside provider
  prompts.
- Anthropic server-side compaction is a transport contract on
  `context_management.edits` with `type=compact_20260112`, not KAIT's local
  session compaction runtime. Auto-add `compact-2026-01-12` only for Opus 4.6
  / Sonnet 4.6, and fail fast on older Claude models.
- Preserve Anthropic `compaction` blocks verbatim in assistant history. Do not
  rewrite them into `session_compaction` markers or local summaries; the API
  itself drops all earlier blocks before the returned `compaction` block on the
  next request.
- When Anthropic compaction exposes billing details through `usage.iterations`,
  preserve them as metadata details instead of collapsing everything into the
  top-level `usage` totals.
- Surface Anthropic `stop_reason`/`stop_sequence` through response metadata
  instead of hiding them inside transport-only logs.
- `pause_turn` is a runtime continuation signal for server tools, not a normal
  final turn. Preserve the assistant blocks and continue the same history.
- Only keep beta headers that still change behavior. Remove GA headers from
  request assembly.
- Anthropic native `web_search` should stay on `web_search_20260209`, but
  dynamic filtering is available only when `code_execution` is also enabled on
  Claude Opus 4.6 / Sonnet 4.6. Do not auto-insert `code_execution` just
  because `web_search` is enabled.
- Anthropic native `web_search` config surface is limited to request-shape
  fields the API actually accepts: `max_uses`, `allowed_domains`,
  `blocked_domains`, `user_location`, and `allowed_callers`. Reject
  `allowed_domains + blocked_domains` before sending the request.
- Surface `web_search_tool_result_error` as native tool result metadata instead
  of silently dropping it during streaming.
- Anthropic native `web_fetch` should stay on `web_fetch_20260209`, but
  dynamic filtering is available only when `code_execution` is also enabled on
  Claude Opus 4.6 / Sonnet 4.6. Do not auto-insert `code_execution` just
  because `web_fetch` is enabled.
- Anthropic native `web_fetch` config surface is limited to request-shape
  fields the API actually accepts: `max_uses`, `allowed_domains`,
  `blocked_domains`, `citations`, `max_content_tokens`, and
  `allowed_callers`. Reject `allowed_domains + blocked_domains` before sending
  the request.
- Surface `web_fetch_tool_error` and preserve fetched document metadata during
  streaming instead of collapsing every fetch result to a bare URL.
- Anthropic native `code_execution` is model-gated now: use
  `code_execution_20260120` for Opus 4.6 / Sonnet 4.6 / Opus 4.5 / Sonnet 4.5,
  and keep `code_execution_20250825` for the remaining supported Claude 4
  models. Request-level `container` reuse should pass through unchanged
  instead of being rewrapped as tool config.
- Anthropic programmatic tool calling is a request-contract concern, not a new
  runtime path. Only allow it when a custom tool declares
  `allowed_callers=["code_execution_20260120"]` and the request also includes
  `code_execution_20260120`.
- Reject `strict=true` tools and `disable_parallel_tool_use=true` when
  programmatic tool calling is active, and do not allow `tool_choice` to force
  a programmatic-only tool.
- Preserve the Anthropic `caller` payload on `tool_use` blocks and surface the
  response `container.{id,expires_at}` metadata so callers can resume the same
  code-execution session before expiry.
- Treat Anthropic `container_upload` blocks the same as file-backed image
  blocks for transport: preserve them verbatim and auto-add the
  `files-api-2025-04-14` beta header when they are present.
- Anthropic native `memory` should stay on `memory_20250818`. It is a
  client-side typed tool, so keep it on the normal `tool_use` path instead of
  reclassifying it as a server tool.
- Anthropic native `bash` should stay on `bash_20250124`. It is also a
  client-side schema-less typed tool, so send the typed tool descriptor as-is
  and keep execution/session persistence in the client tool loop.
- Anthropic native `tool_search` should stay on the official server tool
  surface. Default to `tool_search_tool_regex_20251119`, and allow
  `tool_search.variant=bm25` to switch to `tool_search_tool_bm25_20251119`.
- Turning on `tool_search` alone is not enough. Searchable custom tools must
  preserve `defer_loading=true`, or Claude has nothing to discover.
- Raw Anthropic `mcp_servers` and `mcp_toolset` payloads should pass through
  unchanged. When either is present, add `mcp-client-2025-11-20`
  automatically at the request boundary.
- Surface `tool_search_tool_result` and `tool_search_tool_result_error` as
  `tool_search` native tool metadata during streaming instead of dropping the
  loaded `tool_reference` list.
- Anthropic native `text_editor` is also a client-side typed tool. Default to
  `text_editor_20250728` + `str_replace_based_edit_tool`, and only downgrade to
  `text_editor_20250124` + `str_replace_editor` when the caller explicitly pins
  Sonnet 3.7.
- `text_editor.max_characters` is valid only on `text_editor_20250728`-compatible
  models. Reject it on legacy Sonnet 3.7 instead of silently sending an
  unsupported field.
- Anthropic native `computer` is also a client-side schema-less typed tool.
  Auto-select `computer_20251124` + `computer-use-2025-11-24` for Opus 4.6 /
  Sonnet 4.6 / Opus 4.5, and `computer_20250124` +
  `computer-use-2025-01-24` for the remaining supported models.
- `computer` requires explicit display dimensions. Reject missing
  `display_width_px` / `display_height_px` before request send, and reject
  `enable_zoom` on legacy computer tool versions.
- Anthropic prompt caching is GA. Do not route requests through deprecated beta
  headers or beta SDK namespaces just to enable caching.
- Automatic Anthropic prompt caching should use request-level `cache_control`,
  not synthetic cache checkpoints injected into old messages. Legacy
  `prompt_cache_retention` may map to that top-level object, but the transport
  SSOT is still `cache_control`.
- Preserve explicit block-level `cache_control` on tools and message content.
  Do not strip or rewrite caller-provided cache breakpoints during Anthropic
  formatting.
- Surface Anthropic `cache_creation_input_tokens` as
  `usage.cache_creation_tokens`, and preserve nested `usage.cache_creation`
  details in `usage_details` when present.
- Anthropic hosted token counting should stay an explicit provider helper
  (`provider.acount_input_tokens(messages, **overrides)`), not a replacement
  for KAIT's local prompt-budget estimator SSOT.
- Reuse the normal Anthropic formatter/request contract for token counting, then
  strip create-only fields like `max_tokens` and `temperature`. Keep
  request-level `cache_control` and `context_management` in `extra_body`
  because the installed SDK's typed `messages.count_tokens` surface is narrower
  than the transport contract.
- Do not advertise `count_tokens` / `token_counting` as a generic Anthropic
  manifest capability until KAIT defines a shared cross-provider token-count
  runtime port.
- Anthropic Claude Agent SDK (formerly Claude Code SDK) is an external
  application/runtime surface above the Messages API, not an Anthropic model
  capability. Do not advertise `agent_sdk`, `claude_agent_sdk`, or
  `claude_code` on the provider manifest; if KAIT ever integrates it, keep
  that adapter in a higher SDK/application layer instead of `llm_direct`.
- Request-level `context_management` should pass through unchanged and add the
  `context-management-2025-06-27` beta header automatically when present.
- Anthropic server-side context editing (`clear_thinking_20251015`,
  `clear_tool_uses_20250919`) is a transport contract, not KAIT local history
  mutation. Keep the full local transcript unchanged.
- When Anthropic context editing combines `clear_thinking_20251015` with
  `clear_tool_uses_20250919`, preserve Anthropic's ordering contract and reject
  requests that place `clear_tool_uses` first.
- Preserve Anthropic `context_management.applied_edits` response metadata in
  both non-streaming and streaming final metadata instead of dropping which
  edits the API actually applied.
