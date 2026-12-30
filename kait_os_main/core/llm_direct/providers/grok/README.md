# Grok Provider

This provider is the xAI-specific overlay on top of the shared OpenAI-compatible
Responses runtime. Keep Grok-specific contract handling here, and keep generic
transport logic in the shared OpenAI modules.

## File Map

- `manifest.json`
  Declarative SSOT for Grok models, config options, and native tools exposed to
  Studio and schema consumers.
- `provider.py`
  Grok-specific transport assembly, xAI request normalization, image endpoint
  branching, native tool config shaping, and xAI metadata normalization.
- `../openai/modules/responses.py`
  Shared Responses API request/result normalization used by Grok.
- `../openai/modules/invocation_parts/execution/non_stream.py`
  Shared non-stream Responses execution path.
- `../openai/modules/invocation_parts/execution/responses_stream.py`
  Shared streaming Responses execution path.

## Current Runtime Surface

KAIT currently treats Grok as two provider surfaces:

- Responses API models
  `grok-4.7`, `grok-4.6`, `grok-4.5`, `grok-4.3`, `grok-build-0.1`, `grok-4.20-0309-reasoning`,
  `grok-4.20-0309-non-reasoning`, `grok-4.20-multi-agent-0309`
- xAI image API models
  `grok-imagine-image-2.0` (canonical default), `grok-imagine-image`,
  `grok-imagine-image-quality`

Current invariants:

- Text/reasoning/tool models go through the shared OpenAI-compatible Responses
  stack.
- Retired public slugs (`grok-4-1-fast-*`, `grok-4-fast-*`, `grok-4-0709`,
  `grok-code-fast-1`, `grok-3`, `grok-imagine-image-pro`) are intentionally not
  offered in the manifest (`test_grok_manifest_active_models_contract`
  enforces this). Upstream, xAI redirects them after 2026-05-15 12:00 PT —
  reasoning slugs to `grok-4.3` `low`, non-reasoning slugs to `grok-4.3`
  `none`, `grok-code-fast-1` to `grok-build-0.1`, `grok-imagine-image-pro` to
  `grok-imagine-image-quality` — billed at the target model's pricing.
- `grok-imagine-image-2.0`, `grok-imagine-image`, and
  `grok-imagine-image-quality` use xAI JSON image endpoints directly instead of
  the Responses API.
- Grok defaults to a 3600s timeout unless overridden by config.

## Responses Contract

Supported request-level Grok behavior:

- `service_tier` (`default`/`priority`) for xAI Priority Processing. `default`
  is equivalent to omitting the field, so KAIT only sends `priority`. The
  served tier echoed by the response is surfaced as `service_tier` in
  assistant metadata — the priority premium is billed only when the response
  confirms `priority`, so log that field rather than the request setting.
- `responses.store`
- `responses.max_turns`
- `responses.prompt_cache_key` for the xAI Responses API body field
  `prompt_cache_key`; current Grok Responses requests intentionally do not use
  the Chat Completions `x-grok-conv-id` header
- `previous_response_id` reuse only when server-side history is safe to use
- xAI include alias normalization:
  `web_search_call_output -> web_search_call.action.sources`
  `code_execution_call_output -> code_interpreter_call.outputs`
  `collections_search_call_output -> file_search_call.results`
- `system_fingerprint`, `citations`, `annotations`, normalized usage including
  prompt-cache hit counters, and `server_side_tool_usage` are preserved in
  response metadata

Current invariants:

- Image inputs force `store=false` and disable `previous_response_id`.
- xAI accepts only `jpg/jpeg`/`png` image inputs (max 20MiB each). Base64
  inputs already satisfy this because the shared formatter normalizes
  non-JPEG payloads to provider-safe JPEG; provider-fetchable URL inputs and
  per-image size limits are not validated client-side.
- `logprobs`/`top_logprobs` are silently ignored upstream on `grok-4.20` and
  newer models; the provider does not need to strip them.
- `instructions` is dropped because xAI Responses does not accept it.
- Grok response metadata should preserve xAI-specific fields rather than hiding
  them in transport logs.
- `x-grok-conv-id` is reserved for a future Grok Chat Completions/gRPC transport
  surface; do not send it on the current Responses path.

## Reasoning Contract

Current support:

- All Grok reasoning-capable models are treated as reasoning models for request
  shaping and usage accounting.
- `grok-4.7` exposes `reasoning.effort` with `low`, `medium`, `high`, and
  `xhigh`; the official default is `high` and KAIT sends it explicitly when
  unset. Reasoning cannot be disabled, so a configured `none` is clamped to
  `low` with a warning; other invalid values fall back to `high`. It has a 500K
  context window, May 2026 knowledge cutoff, and no published text-output
  limit. No unsupported `grok-4.7-latest` alias is invented. Grok 4.7 Fast is
  Cursor/Grok Build only and is not a public xAI API Direct model.
- `grok-4.6` exposes `reasoning.effort` with `low`, `medium`, `high`, and
  `xhigh`; the official default is `high` and KAIT sends it explicitly when
  unset. Reasoning cannot be disabled, so a configured `none` is clamped to
  `low` with a warning; other invalid values fall back to `high`. It has a 500K
  context window and no published text-output limit. No unsupported
  `grok-4.6-latest` alias is invented.
- `grok-4.5` exposes `reasoning.effort` with `low`, `medium`, and `high`; the
  official default is `high` and KAIT sends it explicitly when unset. `none`
  is not supported upstream, so a configured `none` is clamped to `low` (the
  nearest supported intent) with a warning; other invalid values fall back to
  the `high` default.
- `grok-4.3` exposes `reasoning.effort` with `none`, `low`, `medium`, and
  `high`.
- xAI strongly recommends setting `responses.prompt_cache_key` for
  `grok-4.7`, `grok-4.6`, and `grok-4.5` conversations.
- `grok-4.20-multi-agent-0309` uses `reasoning.effort` as the multi-agent
  breadth selector (`low`, `medium`, `high`, `xhigh`), not generic thinking
  depth.
- Grok 4.7 Responses always return encrypted reasoning content even when
  `include` does not list `reasoning.encrypted_content`. KAIT parses and
  replays those reasoning items unchanged; it does not invent an include
  request unless `use_encrypted_content` is set. Other Grok 4 reasoning
  models can still request encrypted reasoning with
  `include=["reasoning.encrypted_content"]`.
- Grok 4.20 non-multi-agent reasoning models and `grok-build-0.1` stay on
  summarized reasoning metadata, not full exposed traces.

Current invariants:

- Reject xAI-documented unsupported params for reasoning models instead of
  silently stripping an explicit sampling request. A non-zero
  `presence_penalty` / `frequency_penalty`, or a non-empty `stop`, fails fast
  on reasoning models. A zero penalty or empty stop is an inherited no-op
  default from another provider form and is dropped before the request.
  `reasoning.effort` must fail fast outside `grok-4.7`, `grok-4.6`,
  `grok-4.5`, `grok-4.3`, and the Grok 4.20 multi-agent family.
- Do not send Grok 4.3 / multi-agent reasoning controls to Grok Build or Grok
  4.20 non-multi-agent models.
- For reasoning models that do not expose full visible traces, preserve
  summarized reasoning and `reasoning_tokens`, and only claim encrypted
  reasoning continuity where xAI supports it.

## WebSocket Mode Contract

xAI exposes the Responses API over a long-lived WebSocket
(`wss://api.x.ai/v1/responses`) with a per-connection response cache. KAIT does
not expose this transport; the Grok provider remains an HTTP
`responses.create` / `responses.stream` wrapper, mirroring the OpenAI
WebSocket stance. The adoption decision (Grok is slice 1, opt-in first,
default flip only with latency receipts) and the `store=false` relaxation
conditions are recorded in
`KAIT DOCS/0. 아키텍처/Transport_Reliability_SSOT.md` §8.

Current invariants:

- `previous_response_id` continuation over HTTP behaves per the shared
  Responses contract. The xAI stale-continuation failure
  (`previous_response_not_found`, HTTP 400) is already recovered by the shared
  context-miss retry: one retry with full input history and no
  `previous_response_id`.
- `store=false` suppresses automatic `previous_response_id` optimization here,
  because the connection-local cache that makes stateless continuation safe is
  WebSocket-only and this provider does not own a socket.

Current non-support:

- WebSocket `response.create` transport and session lifecycle
- `generate: false` warmup requests (WebSocket-only)
- Connection-local continuation semantics where `store=false`/ZDR can still
  resume from the socket cache
- Connection-level policies: serial in-flight turn queueing, the 25-minute
  connection cap (`websocket_connection_limit_reached`), and reconnect flows

## Context Compaction Contract

xAI exposes an explicit compaction surface: `POST /v1/responses/compact`
returns a single opaque `compaction` item that stands in for the prior
conversation.

Current runtime support:

- Raw `{"type": "compaction", "id", "encrypted_content"}` input items pass
  through the shared Responses formatter verbatim (message-level and
  content-part-level), with `encrypted_content` required and never parsed or
  modified. New turns must come after the compaction item.

Current invariants:

- KAIT's own session compaction (`session_compaction_manager` /
  `canonical_turn_transcript` projection) remains the SSOT for KAIT-managed
  history. The xAI compaction blob is an application-managed continuation
  artifact, mirroring the OpenAI stance on `/responses/compact`.

Current non-support:

- The standalone `POST /v1/responses/compact` endpoint is not wrapped in
  `llm_direct`. Applications that manage raw Responses conversations call it
  themselves and replay the returned item through the passthrough above.

## Native Tools Contract

Supported native tools:

- `web_search`
- `x_search`
- `code_execution` internally, `code_interpreter` on xAI wire
- `collections_search`
- OpenAI-compatible alias `file_search`
- Remote `mcp`

Additional compatibility:

- `input_file` attachments are preserved and `attachment_search` is normalized as
  file-search-style metadata on the way back.
- `collections_search` keeps xAI SDK canonical shape while also accepting the
  OpenAI-compatible `file_search(vector_store_ids)` alias.

Current invariants:

- Keep Grok-native tool config normalization in `provider.py`.
- Keep generic Responses output parsing in the shared OpenAI modules.
- Do not reintroduce legacy XML tool call prompting when native tools already
  exist.

## Image Contract

`grok-imagine-image-2.0`, `grok-imagine-image`, and
`grok-imagine-image-quality` are not normal Responses models.

Current support:

- text-to-image via `/images/generations`
- image edit via `/images/edits`
- local KAIT asset URLs resolved to data URLs before xAI upload
- `response_format`, `aspect_ratio`, `resolution`, `n`
- `quality=low|medium|auto` for `grok-imagine-image-2.0` generation and editing;
  explicit `auto` is preserved. KAIT retains its intentional `medium` default,
  distinct from the vendor's omission default `auto`; older image models omit quality.
- Image 2 alone additionally accepts `21:9`/`5:2` and up to five edit sources,
  including history fallback. Older image models retain their three-input cap.
- On November 2, 2026, `grok-imagine-image-quality` redirects to Image 2 at
  quality `low` and continues resolving; it is not removed as a hard shutdown.
  Image 1.0 is unaffected.
- Files API inputs: image parts carrying an xAI `file_id` (and no URL) are sent
  as `{"file_id": ...}` entries; `url` and `file_id` entries can be mixed in
  one multi-image edit
- Files API outputs: `storage_options.{filename, expires_after, public_url}`
  request passthrough (filename required; expiries validated to 3600..2592000s;
  `public_url` as bool or `{expires_after}` object), and the response
  `file_output` (file_id/filename/expires_at/public_url/...) is preserved per
  image in `image_generation.images[].file_output` metadata

Current invariants:

- No SSE streaming path for image generation.
- Default `response_format` is `b64_json`.
- Single-image edits ignore `aspect_ratio` because xAI derives it from input.
- `storage_options` without a filename is dropped with a warning instead of
  sending an invalid request; `response_format` does not affect storage (the
  ephemeral generation URL is always returned alongside `file_output`).
- `public_url_error` in `file_output` is surfaced in metadata and logged; file
  persistence itself may still have succeeded.
- Files upload/list/delete lifecycle stays outside `llm_direct` (application
  layer), same as the OpenAI Files posture. This provider only references
  existing `file_id`s and forwards `storage_options`.

## Intentionally Out Of Scope

These are not part of the current Grok `llm_direct` provider surface:

- Voice Agent / realtime WebSocket API
- Batch API
- Deferred chat completions
- Files API lifecycle and Collections CRUD/search management APIs
- Video generation runtime
- External editor setup guidance (Cursor, Cline, Windsurf, etc.)
- Prompt-engineering advice that does not change transport/runtime contracts

If one of these becomes real product scope, add a separate runtime/resource
surface instead of forcing it into `ainvoke` / `astream`.
