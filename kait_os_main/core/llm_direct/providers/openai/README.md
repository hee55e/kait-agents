# OpenAI Provider

This provider is split by responsibility. Follow the file boundary before
editing anything.

## File Map

- `manifest.json`
  Declarative SSOT for supported models, auth methods, config options, and
  provider-native tools shown to Studio/API schema consumers.
- `provider.py`
  Provider assembly only. Client creation, formatter bootstrapping, and mixin
  composition live here.
- `compatibility.py`
  Model-family normalization SSOT. Reasoning defaults, sampling restrictions,
  token-param mapping, and capability quirks belong here.
- `modules/tools.py`
  Native tool building, tool-choice mapping, tool schema strictness, and
  OpenAI tool validation.
- `modules/responses.py`
  Responses API request shaping and response-mode specific transformations.
- `modules/invocation.py`
  Entry mixin that routes invocation to execution helpers.
- `modules/invocation_parts/runtime/shared.py`
  Shared request-kwargs assembly used by both streaming and non-streaming
  execution.
- `modules/invocation_parts/execution/*`
  Actual transport loops for chat/responses streaming and non-stream calls.

## Maintenance Rules

- If a model is added to `manifest.json`, verify whether
  `compatibility.py` also needs updated reasoning or token rules.
- If a native tool is added to `manifest.json`, `modules/tools.py` must know how
  to build and validate it.
- If a new OpenAI response item type appears, update the formatter or response
  converter instead of burying ad-hoc conversions inside execution code.
- `openai_codex_oauth` is an auth/profile variant, not a separate protocol.
  Keep OpenAI request-shape logic in this provider and let the OAuth profile
  override only auth-specific behavior.

## Web Search Contract

KAIT currently exposes OpenAI web search through the Responses API native tool
path only.

Supported processor config input:

```json
{
  "web_search": {
    "enabled": true,
    "search_context_size": "low",
    "user_location": {
      "type": "approximate",
      "country": "US"
    },
    "filters": {
      "allowed_domains": ["openai.com", "developers.openai.com"]
    },
    "external_web_access": true
  }
}
```

Current runtime support:

- `search_context_size` (KAIT default/recommended value: `low`)
- `user_location` (not supported for Deep Research models)
- `filters.allowed_domains` with normalization to host allow-lists (maximum
  100 domains; over-limit input fails before request emission)
- `filters.blocked_domains` with normalization to host block-lists (maximum
  100 domains; over-limit input fails before request emission)
- `external_web_access` for cache-only mode when set to `false`
- `include_sources` defaults to `true`; when web search is enabled KAIT automatically requests `web_search_call.action.sources` so source URLs can be rendered/debugged. Set it to `false` to opt out.
- `tool_choice="auto"` only makes search available to the model. Use
  `tool_choice="required"` when a web-search/tool call must run.
- Grouped `web_search.{enabled,...}` is the canonical write shape, but the runtime still reads legacy persisted configs.
- Unsupported OpenAI combinations fail before request emission: `gpt-5` with
  `reasoning.effort="minimal"`, `gpt-4.1-nano`, Deep Research with
  `user_location`, and domain filters above 100 entries.

Current non-support:

- Search-only Chat Completions model path (`gpt-5-search-api`,
  `gpt-4o-search-preview`, `gpt-4o-mini-search-preview`)
  The current direct provider does not wire that API surface yet. Do not point
  users to that path from runtime errors unless support is actually implemented.

## Conversation State Contract

KAIT supports the OpenAI Responses conversation-state surfaces that fit inside
the LLM request path. This stays deliberately narrower than the full
Conversations API object lifecycle.

Supported config shapes:

```json
{
  "store": true,
  "conversation": "conv_123",
  "context_management": [
    {
      "type": "compaction",
      "compact_threshold": 200000
    }
  ],
  "compact_threshold": 200000
}
```

Preferred grouped shape:

```json
{
  "responses": {
    "mode": "responses",
    "store": true,
    "conversation": "conv_123",
    "context_management": [
      {
        "type": "compaction",
        "compact_threshold": 200000
      }
    ],
    "compact_threshold": 200000,
    "include": ["file_search_call.results"]
  }
}
```

`compact_threshold` is a **token count**, not a ratio. A decimal value is
rejected by the server, so `0.8` fails the request outright instead of
compacting more eagerly:

`400 Invalid type for 'context_management[0].compact_threshold': expected an
integer, but got a decimal number instead.`

The installed SDK types the field as `Optional[int]` and every official example
is an integer. Measured against the Codex backend; the public API is unverified
because no `OPENAI_API_KEY` is configured.

Current runtime support:

- Default transport is OpenAI Responses API. Set `responses.mode=chat` only for
  explicit compatibility fallback.
- `responses.mode=auto` preserves the older heuristic path where chat models
  stay on Chat Completions until the request shape requires Responses.
- Manual conversation-state replay by formatting prior Responses output items
  back into `input`
- `previous_response_id` continuation, still opt-in via
  `enable_previous_response_id_optimization=true`
- Request-level passthrough for `store`, `conversation`,
  `context_management`, `compact_threshold`, and `include`
- Auto-add `OpenAI-Beta: context-management-2025-06-27` when
  `context_management` is present, including list-shaped server-side
  compaction configs
- `compact_threshold` is carried on the wire, never as an SDK call kwarg
  (see the invariant below)

Current invariants:

- Explicit request kwargs win over config defaults.
- `compact_threshold` is a real wire field but **not** an `responses.create()`
  parameter in the installed SDK, so it must never stay in the call kwargs.
  Leaving it there raised
  `TypeError: got an unexpected keyword argument 'compact_threshold'` and the
  request never left the process. `_normalize_compact_threshold_wire_shape`
  moves it: when a `context_management` list already holds a `compaction` entry
  the value is folded into that entry (`compact_threshold` on the entry, which
  is the documented grouped shape); otherwise it is passed through verbatim via
  `extra_body`. KAIT does not synthesize a `context_management` entry, because
  that would silently enable server-side compaction the operator never asked
  for. An explicit per-entry threshold outranks the request-level default.
  `test_openai_prepared_responses_kwargs_bind_to_real_sdk_signature_contract`
  binds the prepared kwargs to the installed SDK signature so a self-consistent
  internal assertion cannot reintroduce this.
- Measured caveat (2026-12-12): the Codex backend rejects a top-level
  `compact_threshold` with `400 Unsupported parameter: compact_threshold`, so
  only the grouped entry shape is confirmed to work there. The `extra_body`
  fallback above stays until the public API is verified with a real key.
- Server-side compaction output is a durable part, not a transient event.
  A `compaction` output item carries an opaque `encrypted_content` blob that is
  the whole point of the feature: it is the only thing that lets the next
  request resume from a compacted context. `_build_compaction_content_part`
  promotes it to a durable assistant part with `type="compaction"` and stores
  the blob verbatim (no parse, no rewrite, no truncation). The stored shape is
  deliberately identical to the Responses **input** contract enforced by
  `_normalize_compaction_input` (`encrypted_content` required, `id` optional),
  so with `store=false` the part replays as an ordinary direct input item with
  no extra conversion step. An item without `encrypted_content` is dropped with
  a warning rather than fabricated, because it cannot be replayed.
  Chat Completions has no compaction item and rejects the whole request when it
  receives one, so the formatter drops the part on that path and preserves it
  only on the Responses intermediate path.
  `test_compaction_durable_part_replays_through_sdk_wire_contract` binds the
  round trip (output item -> durable part -> SDK wire input item) to the real
  installed SDK, and
  `test_stream_final_content_filters_preserve_compaction_part_contract` proves
  the stream reconciliation filters do not silently drop the blob.
- When `conversation` is active, KAIT suppresses `previous_response_id`
  optimization instead of mixing two server-side state mechanisms.
- When `store=false`, KAIT also suppresses `previous_response_id`
  optimization and falls back to explicit/manual state passing only.
- When `store=false` on reasoning-capable Responses models, KAIT auto-adds
  `include=["reasoning.encrypted_content"]` (merging with any existing
  `include`) so manual replay can preserve encrypted reasoning items.
- Missing or stale `previous_response_id` server context still retries once
  with full input history, including `previous_response_not_found` style
  continuation misses and orphan tool-output linkage failures.

Current non-support:

- Conversations API create/list/delete/item lifecycle
  Keep conversation object provisioning and management in the application layer.
- Standalone `/responses/compact`
  `llm_direct` only forwards request-level server-side compaction knobs on
  `responses.create` / `responses.stream`. Explicit compact-window lifecycle is
  still an application-layer concern.
- Opaque compaction output items as first-class parsed metadata
  Preserve them through normal Responses input/output chaining, but do not
  invent provider-specific interpretation without an exact runtime schema.
  Raw `{"type": "compaction", "encrypted_content"}` input items do pass
  through the formatter verbatim for application-managed replay (also used by
  the xAI compaction surface).

## Token Counting Contract

KAIT exposes OpenAI hosted token counting as an explicit provider helper, not
as a replacement for the runtime's local prompt-budget estimator.

Supported runtime surface:

- `provider.acount_input_tokens(messages, **overrides)`
- Uses the same Responses input formatter as `responses.create`, so direct
  `input_image`, `input_file`, tool definitions, and structured-output
  `text.format` are counted in the same request shape the server will see.
- Reuses OpenAI native tool builders and reasoning/text normalization before
  calling `/v1/responses/input_tokens`.

Current invariants:

- Request shaping is fail-closed to the endpoint's supported fields only.
- `background`, `store`, `context_management`, `compact_threshold`, `include`,
  temperature, and output-token params are stripped instead of being forwarded
  to the counting endpoint.
- `conversation` and `previous_response_id` follow the same suppression rule as
  normal Responses requests: if conversation state is active, KAIT does not mix
  `previous_response_id` into the same count request.

Current non-support:

- Automatic replacement of `core/llm_direct/utils/runtime/token_counter.py`
  or Layer-1 prompt-budget enforcement
  Budget trimming and compaction triggers still use the local estimator SSOT.
- Generic cross-provider token-count port
  This helper is OpenAI-specific until a real shared runtime contract exists.

## Prompt Caching Contract

KAIT treats OpenAI prompt caching as a request-shaping concern, not a separate
runtime cache subsystem.

Supported config inputs:

```json
{
  "prompt_cache_key": "tenant:shared-prefix:v1",
  "prompt_cache_retention": "in-memory",
  "prompt_cache_options": {
    "mode": "explicit",
    "ttl": "24h"
  }
}
```

Current runtime support:

- `prompt_cache_key` passthrough on both Responses and Chat Completions
  request paths
- `prompt_cache_retention` passthrough with spelling normalization:
  `in_memory` and `in-memory` are both accepted and sent upstream as
  `in-memory`
- `prompt_cache_options` passthrough for the GPT-5.6 explicit prompt caching
  contract: `mode` is restricted to `implicit`/`explicit`, `ttl` is forwarded
  as given (currently `30m` is the only supported and default value; it is a
  minimum lifetime, not a max-retention policy)
- `prompt_cache_breakpoint: {"mode": "explicit"}` markers on content parts
  survive Responses formatting on the supported block types (`input_text`,
  `input_image`, `input_file`); raw `input_text` parts also pass markers
  through unchanged
- `cached_tokens` and GPT-5.6 `cache_write_tokens` extraction from usage
  metadata in non-stream, stream, and Chat Completions paths remains the SSOT
  for observing cache reads/writes

Current invariants:

- Prompt caching remains automatic (implicit) even when these fields are
  absent.
- On GPT-5.6 models, legacy `prompt_cache_retention` is deprecated and dropped
  with a warning. Its values (`in-memory`/`24h`) are not valid
  `prompt_cache_options.ttl` values, so no value translation is performed.
- On older models, `prompt_cache_breakpoint` markers are stripped with a
  warning before request emission, because those models reject the field with
  `400 invalid_request_error`. Invalid marker shapes (any `mode` other than
  `explicit`) are also dropped instead of being forwarded.
- GPT-5.6 reliable cache matching (implicit and explicit) requires
  `prompt_cache_key`; KAIT logs an advisory when `prompt_cache_options` is set
  without one. Keep per-key traffic near 15 requests/minute and partition
  keys for higher volume.
- GPT-5.6 bills cache writes at 1.25× the uncached input rate; track
  `cached_tokens` / `cache_write_tokens` at the application layer to judge net
  cost.
- Only request-shaping fields are handled here; KAIT does not emulate prefix
  hashing, routing, retention windows, or the per-request write-slot limits
  (up to 4 new writes, up to 50 breakpoints considered for reads) locally.
- `responses/input_tokens` currently strips prompt-cache fields (including
  `prompt_cache_options`) because the installed SDK contract for that endpoint
  does not accept them.
- `openai_codex_oauth` strips prompt-cache knobs because the ChatGPT Codex
  backend contract is narrower than the public OpenAI Responses API.

Current non-support:

- Provider-side validation of which exact models support `24h` retention or
  future `ttl` values
  The provider normalizes and forwards the fields but does not freeze a
  potentially stale model allow-list into runtime behavior (note: upstream,
  `gpt-5.5`/`gpt-5.5-pro` accept only `24h` through `prompt_cache_retention`).
- Deciding where breakpoints go
  Marking which prefixes to cache is prompt/request authoring, owned by the
  application layer; KAIT only preserves and gates the markers.
- Chat Completions breakpoint blocks (`text`, `image_url`, `input_audio`,
  `file`, `refusal`)
  The default transport is Responses; the chat path does not yet re-emit
  markers.
- Prompt-cache analytics beyond OpenAI's returned usage fields
  Build product-specific hit-rate dashboards outside `llm_direct`.

## GPT-6.3 Astra Contract

Exact ID `gpt-6.3-astra` is admitted through public API keys, OpenAI
OAuth/device-code selection, and the `openai-codex` profile. The model card
specifies 1,050,000 context, 922,000 maximum input and 128,000 maximum output;
input is text/image/audio and output is text, not Realtime or fine-tuning.
There is no `gpt-6.3-sol`: the official model index still lists `gpt-6.2-sol`
as the Sol flagship, so do not register or infer one.

6.3 is **not** a capability superset of 6.2. The divergences below are the
reason this admission is not a copy of the 6.2 entry:

- **No Pro mode.** The model card and migration guide state that 6.3 does not
  support Pro mode, and the reasoning guide does not list it. KAIT drops
  `reasoning.mode=pro` with a warning instead of sending a rejected field.
- **No Ultrafast.** The card says it "supports Fast mode but doesn't support
  Ultrafast mode"; the migration guide says to switch to `fast` or omit the
  tier. `service_tier=ultrafast` converges to Standard (the field is omitted)
  with a warning. `fast` still maps to `priority`.
- **No `reasoning.context`.** The reasoning guide enumerates `all_turns` for the
  GPT-5.6 family and GPT-6.1 Sol only, so 6.3 drops `reasoning.context`.
- **`max` effort is kept.** The card publishes `low|medium|high|xhigh|max`, so
  `max` remains valid even though Pro mode does not.
- **Multi-agent stays on.** The multi-agent beta guide lists GPT-6.3 Astra among
  supported models, so the existing `supports_gpt56_api_capabilities` path is
  correct here and must not be narrowed.
- **Fast/Codex Fast.** API Fast is supported. The Codex Fast credit multiplier
  for 6.3 is not documented, so `codex_fast_mode` applies but no multiplier is
  asserted and 6.2's 2x is not inherited as a claim.

Transport status for the card's new multimodal surface — declared only to the
extent it is implemented:

- **Audio understanding is implemented** and declared as `audio`. It is an input
  *content part* (`input_audio`), never an `input_file`. The transport accepts a
  Files API `file_id` or an inline data URL, and resolves media types through an
  audio-only extension table (`.wav`/`.mp3`/`.m4a`/`.webm`/`.ogg`/`.pcm`) kept
  separate from the generic file resolver, because `audio/*` is rejected on the
  `input_file` path. A `format` object (`type` + `sample_rate`) is attached only
  for raw PCM (`audio/pcm`), where the sample rate is clamped into 8000–48000 Hz
  with a 16000 default; container formats carry their own header and must not
  send one. Inline bytes are preferred over a bare `file_id` when both are
  present: a local attachment ID is not a verified provider file ID. A payload over 50 MiB (prefix and base64 included), a non-inline
  URL or runtime path, and an unresolved media type are preserved as a metadata
  block instead of being sent as a request the provider would reject.
- **Hosted video** (server execution): use only with a supporting Responses
  endpoint, no app handoff tools. The request needs
  `tools:[{"type":"video_read","execution":"server"}]` plus a user content
  part `{"type":"input_video_reference","execution":"server","file_id":...}`.
  The tool is admitted on the Responses path and removed from Chat Completions,
  where it does not exist. A hosted reference requires a Files API `file_id`
  (`purpose=user_data`), so the transport owns that upload:
  `invocation_parts/runtime/video_upload.py` uploads inline video bytes through
  `client.files.create` before the request is assembled and attaches the
  returned id to the part. Two orderings are load-bearing and pinned by
  `test_openai_video_upload_contract.py`. First, the upload must run *before*
  request formatting: the formatter demotes a video part that has no `file_id`
  to a metadata block, so uploading afterwards is too late. Second, the part
  keeps its `inline_data` shape with the id added. The Responses-only intermediate
  pass now preserves typed user attachments too; actual Chat remains guarded.
  Uploads are content-addressed by SHA-256 and capped at 64 entries, so the same
  clip is not re-uploaded every turn; a clip over 100 MiB, an upload failure, or
  a client without a Files API leaves the attachment as a metadata block instead
  of sending a reference the provider cannot resolve. The cache key is
  `<credential scope>:<digest>`, never the digest alone: a Files API id belongs to
  the credential that uploaded it, and clients are pooled per credential, so a
  content-only key would let one account's request carry another account's file
  id. The upload is also gated on the model declaring `video_read`; uploading for
  a model that cannot read the clip would spend the owner's quota to send a
  reference no tool can address. `video_read` is admitted only when a reference
  survived *and* the model declares the capability. The
  upload never mutates the session's own `Message`: only the request copy carries
  the provider id. The uploader requests 1h expiry, reuses an ID for 30m and
  best-effort deletes older expired entries on cache maintenance.
- **Client video**: enable `use_video_read` and set `video_read.execution=client`.
  The foreground Responses path pairs the tool with registered `video_id` values
  from owned direct uploads or successful assets files. No Files upload. The
  registry is per invocation (4 clips, 100 MiB total). Both execution paths
  satisfy completed metadata/read requests in order on the same model and tools.
  Stored responses use previous ID + results, stateless responses replay full
  output including encrypted reasoning and compression. Reads are bounded by
  eight rounds, 24 calls, 64 MiB of inline URLs (32 MiB audio), and decoder limits.
  Parallel tools are disabled; an unsolicited mixed app/video handoff fails closed.
  No Conversations, background, multi-agent or input-token counting for this path.
- **Separate API-key video question**: `openai_video_read` is an opt-in KAIT
  tool, not the provider's `use_video_read` flag. The parent can stay on OAuth.
  `action=check` checks the owner's encrypted key shape and local decoder (and
  an optional source) without a provider request. `action=read` needs one owned
  attachment or video-library reference and a `question`. It sends a separate,
  billable `gpt-6.3-astra` Responses request in stateless client mode. No original
  upload, chat history, application tools, OAuth fallback or automatic retries.
  Only the answer, actual sample receipts and token counts return to chat. No
  media returned to the model, or no final answer, is an error, not a viewing.
  See `test_openai_video_tool_contract.py` and the [video guide](https://developers.openai.com/api/docs/guides/tools-video-understanding).
- **Application video selection**: Codex OAuth rejected native video tools. When
  `assets` is bound, call `perceive` with one `source` and `video_window` (use
  `{"mode":"metadata"}` first or `{}` for the opening six seconds). Request
  `start_seconds`, `end_seconds`, `mode`, `fps`, optional source-pixel `crop`.
  `video_read_unsupported_by_codex_oauth` means the transport cannot declare
  the native tool in either mode; `video_read_unavailable_for_request` is a
  generic omission. Neither is an observation. Use the attachment `reference`
  as the source. The whole original must fit the connector (default 25 MiB per
  source), explicit limits and decoder (100 MiB). Shortening the window only
  reduces samples: up to 24 frames in 30s, half-open intervals. FFmpeg and FFprobe
  must be on PATH. The selected frames are timestamped tool evidence; on an
  audio-capable route the WAV joins a media-only user input after all parallel
  tool outputs. A track flag alone is not audio evidence. No tool text gains user authority.
  The request copy re-expands up to four recent selections within 16 MiB after
  checking source integrity. A missing or changed source is not an observation.
  This route is not a native video call. `test_openai_media_input_contract.py`
  exercises local media and real SDK serialization with a mock HTTP transport;
  that does not establish public API access.
- **Persistent reasoning is implemented** (beta) and owned by
  `persistent_reasoning.py`: `reasoning.experimental.persistent.deadline="24h"`
  with the hosted `clock` tool and no `reasoning.effort`/`summary`.
  `compatibility.py` builds the payload, `modules/responses.py` injects
  `{"type": "clock"}` into the request tools and enables `background` unless the
  operator set it, and `execution/responses_stream.py` handles the timing items
  and deadline renewal. Conversations API, `truncation` and multi-agent are
  rejected with a ValueError rather than sent. The manifest option
  `reasoning.persistent` defaults to false and is scoped to `gpt-6.3-astra`.
  Observed upstream limit (2026-12-20): a request carrying the documented shape
  was rejected with HTTP 400 `Unsupported tool type: clock`, so the hosted tool
  is not admitted on every auth path; the option stays opt-in.

Not covered by the transport and deliberately left unenforced: the 20-minute
per-recording limit (duration cannot be known without decoding) and the 64 MiB
per-request decoded-audio budget across earlier turns and tool results.

Pricing is identical to 6.2 Astra and is pinned to its own card: input $8,
cached $0.40, cache write $10, output $40 per million; above 272,000 input
tokens the whole request moves to $16/$0.80/$60 with $20 (30m) and $40 (12h)
writes. Batch is half Standard, Fast is double. 6.3 has no Ultrafast mode, so
its provenance entry deliberately omits the `ultrafast_pacific_effective_date`
condition that 6.2 carries; inheriting it would certify a rule that cannot
apply. Its own reason codes are `gpt63_extended_pricing_conditions_unpreserved`
and `gpt63_pricing_conditions_not_preserved`.

Registration is not proof of account entitlement, a deployed Python reload or a
live paid-provider canary. Codex OAuth backend support for 6.3 is unverified.

Verified official sources (2026-12-12):
`https://developers.openai.com/api/docs/models/gpt-6.3-astra.md`,
`https://developers.openai.com/api/docs/guides/latest-model/gpt-6.3-astra.md`,
`https://developers.openai.com/api/docs/guides/reasoning.md`,
`https://developers.openai.com/api/docs/guides/responses-multi-agent.md`, and
`https://developers.openai.com/api/docs/guides/persistent-reasoning.md`.
Pricing snapshot hash lives in the L1 rate-card provenance owner.

## GPT-6.2 Astra / Sol Contract

Exact IDs `gpt-6.2-astra` and `gpt-6.2-sol` are admitted through public API keys,
OpenAI OAuth/device-code selection, and the `openai-codex` profile. Both model
cards specify 1,050,000 context, 922,000 maximum input and 128,000 maximum output;
input is text/image and output is text, not audio/video or Realtime.

- Reuse the existing frontier normalization and native-tool dispatch. `auto`
  selects Responses; explicit Chat Completions remains available without tools,
  but **all tool calling requires Responses**, including token-count preparation.
- KAIT explicitly sends `medium` by default following the migration recommendation;
  this is not a newly certified omitted-effort server default or exhaustive
  model-specific effort enumeration. `none`/`minimal` and reasoning OFF become
  `low`. Unsupported sampling/logprob controls and output-logprob include are removed.
- Public API `reasoning.mode=pro`, reasoning context, multi-agent beta and
  programmatic tools reuse the implemented frontier contracts. Existing transport
  boundaries remain: Codex OAuth strips pro/cache request controls and rejects
  multi-agent rather than claiming API feature parity.
- Modern cache TTLs are `30m` (default) and `12h`. Legacy retention is dropped,
  not converted. Keep stable guidance in the leading input `developer` message;
  top-level `instructions` is per-request guidance appended after input by 6.2.
  Direct preserves supplied item order and encrypted reasoning, without relocating
  instructions or rewriting prior messages. It cannot prevent upper-layer prefix
  edits, organization/end-user changes or incompatible model switches from losing reasoning.
- API Fast accepts `fast` as the alias for `priority`; Ultrafast is explicitly
  selected, access-gated and never enabled by default. Codex Fast is independently
  opt-in through `codex_fast_mode`, supports both 6.2 IDs and uses 2x credits.
  API USD pricing is not Codex credit accounting. Codex client defaults of 272K
  (Astra) and 500K (Sol) are not API capacity limits; KAIT continues to use only
  explicitly configured transport ceilings, not inferred CLI defaults.
- Async tool pending-work ownership, public Responses WebSocket steering,
  `configuration_update`, and discounted background completion-window lifecycle
  are not newly implemented by this admission. Do not expose them as completed
  just because upstream documents them. Existing non-stream background request
  handling is unchanged.
- L1 owns exact Standard rate cards, modern whole-request long-context rules and
  conservative estimates. Mixed-TTL write attribution, discounted background and
  Pacific-date Ultrafast pricing are not preserved end-to-end, so GPT-6.2 costs
  remain conditional; monetary estimated-pricing admission policy is unchanged.
- Registration is not proof of account entitlement, a deployed Python reload or
  a live paid-provider canary. Existing processor models/credentials are not migrated.

Verified official sources (2026-11-18):
`https://developers.openai.com/api/docs/models/gpt-6.2-astra.md`,
`https://developers.openai.com/api/docs/models/gpt-6.2-sol.md`,
`https://developers.openai.com/api/docs/guides/latest-model/gpt-6.2-astra.md`,
`https://developers.openai.com/api/docs/guides/reasoning.md`,
`https://developers.openai.com/api/docs/guides/prompt-caching.md`, and official
Codex models/pricing/speed documentation. Pricing snapshot hashes live in the
L1 rate-card provenance owner.

## GPT-6 Astra Contract

`gpt-6-astra` is admitted on both the public OpenAI API-key path and the
ChatGPT Codex OAuth/device-code path. KAIT routes `responses_mode=auto` to the
Responses API for Astra and reuses the existing
frontier Responses contracts for reasoning, persisted reasoning replay,
programmatic tool calling, multi-agent beta, prompt-cache breakpoints, and the
native tools listed in `manifest.json`.

Current request normalization:

- Official efforts are `low`, `medium`, `high`, `xhigh`, and `max`. Explicit
  `none` / `minimal` values and reasoning toggle OFF are migrated to `low`.
- KAIT retains its local default effort of `medium`; this is not documented as
  the upstream API default.
- `temperature`, `top_p`, `top_logprobs`, and `logprobs` are removed. Responses
  `include` also strips `message.output_text.logprobs`.
- Legacy `prompt_cache_retention` is dropped; use
  `prompt_cache_options.ttl="30m"` when migrating from GPT-5.5 or earlier.
- `reasoning.mode=pro`, `reasoning.context`, stateless
  `reasoning.encrypted_content` replay, and `max_output_tokens` reuse the
  existing GPT-5.6-capability implementation.
- The manifest records a 1,050,000-token context window, 922,000 maximum input,
  128,000 maximum output, text/image input, and text output. Audio/video I/O
  and Realtime are not advertised.

Current boundaries:

- GPT-6 Astra is admitted to ChatGPT Codex OAuth/device-code after the
  August 31–September 4, 2026 Codex rollout. Availability still depends on the
  account rollout, sign-in method, client, plan, and workspace policy.
- Astra tool calling requires the Responses API. Default and `auto` transport
  select Responses, while an explicitly forced `responses_mode="chat"` remains
  caller-owned and is not silently rewritten.
- Codex OAuth Fast mode is supported for Astra. KAIT keeps it opt-in through
  `codex_fast_mode=true`, which maps to the Codex transport priority tier; the
  documented ChatGPT credit rate is 2.5x Standard where Fast mode is available.
- Public API-only request contracts remain transport-gated: Codex OAuth rejects
  `multi_agent`, removes `reasoning.mode`, and strips public prompt-cache request
  options before sending the request.
- EU data residency must use Standard processing. KAIT has no authoritative
  residency config, so it does not infer region from `base_url` or rewrite
  `service_tier` automatically.
- The upstream API documents async tool calls, public Responses WebSocket
  mid-turn steering, and `configuration_update`. KAIT's public OpenAI provider
  does not yet own the pending-work/continuation/socket lifecycle needed for
  those features, so they are not exposed as implemented surfaces here.
- Model admission does not imply account entitlement during staged rollout.

## GPT-5.6 Reasoning Contract

GPT-5.6 (`gpt-5.6` alias → `gpt-5.6-sol`, plus `gpt-5.6-terra` / `gpt-5.6-luna`)
extends the shared reasoning payload with model-gated fields. Ownership stays in
`compatibility.py`.

Supported config shape:

```json
{
  "reasoning": {
    "effort": "high",
    "mode": "pro",
    "context": "all_turns",
    "show_reasoning": true
  }
}
```

Current runtime support:

- `effort`: `none` / `low` / `medium` / `high` / `xhigh` / `max`; the default is
  `medium` in both standard and pro modes
- `mode="pro"`: forwarded as `reasoning.mode` on GPT-5.6 models only; there is
  no separate Pro model slug
- `context`: `auto` / `all_turns` / `current_turn`; `auto` is the model default
  and is not sent explicitly
- Effective-mode confirmation: the response's `reasoning.context` field (the
  mode the server actually used) is surfaced as `openai_reasoning_context` in
  assistant metadata on both non-stream and stream final metadata
- Token-budget diagnostics: when `status="incomplete"`, the
  `incomplete_details.reason` (for example `max_output_tokens`, which can fire
  during reasoning before any visible output) is surfaced as
  `incomplete_details` in the same metadata surfaces

Current invariants:

- `max` effort and `mode=pro` / `context` are rejected (dropped with a warning)
  on non-GPT-5.6 models instead of being forwarded blind. This mirrors the
  Anthropic raw `effort=max` gating rule in `L5_Direct_Providers.md`.
- Reasoning toggle OFF (`show_reasoning=false`) still forces the lowest
  supported effort (`none` on GPT-5.6).
- Sampling params (`temperature`, `top_p`, `logprobs`) follow the GPT-5.5 rule:
  allowed only when the effective effort is `none`.
- Persisted reasoning replay reuses the existing conversation-state contract:
  `previous_response_id` continuation, or manual replay with
  `include=["reasoning.encrypted_content"]` when `store=false` (already
  auto-added for reasoning-capable models).

Current non-support:

- Pro-mode-specific retry/latency policy
  Pro mode increases latency by contract; timeouts and retry budgets stay at
  the application layer.

## Programmatic Tool Calling Contract

KAIT exposes GPT-5.6 Programmatic Tool Calling through the Responses API native
tool path.

Supported raw JSON shape:

```json
{
  "programmatic_tool_calling": {
    "enabled": true
  }
}
```

Eligible tools opt in per tool definition. `allowed_callers` values are
`"direct"` and/or `"programmatic"` (omitted means direct-only), and
`output_schema` describes the JSON object encoded in the tool's
`function_call_output.output` string:

```json
{
  "type": "function",
  "name": "get_inventory",
  "parameters": {
    "type": "object",
    "properties": {"sku": {"type": "string"}},
    "required": ["sku"]
  },
  "output_schema": {
    "type": "object",
    "properties": {
      "sku": {"type": "string"},
      "available_units": {"type": "number"}
    },
    "required": ["sku", "available_units"]
  },
  "allowed_callers": ["programmatic"]
}
```

Current runtime support:

- Built-in `programmatic_tool_calling` tool enablement (no provider-level
  parameters beyond enablement)
- `allowed_callers` passthrough on `function`, `custom`, `mcp`, `shell`,
  `code_interpreter`, and `apply_patch` definitions — the documented
  programmatic-eligible tool set — normalized to the official
  `direct`/`programmatic` values (unknown values are dropped with a warning)
- `output_schema` passthrough on function tool definitions
- Non-stream and stream translation of `program` / `program_output` output
  items into KAIT native tool events with raw payload passthrough
  (`code`, `fingerprint`, `result`, `status`, `call_id`)
- `caller` linkage (`{"type": "program", "caller_id": ...}`) preservation on
  program-issued `function_call` items in both non-stream parsing and stream
  events
- `caller` round-trip on replay: the formatter copies `caller` onto
  `function_call` items and onto the paired `function_call_output` items —
  from an explicit tool-message `caller`, tool-message metadata, or the
  matching `function_call`'s `call_id`
- Raw `program` input items (`{"type": "program", "call_id", "code",
  "fingerprint", ...}`) as direct Responses input for application-managed
  stateless continuation, mirroring the `code_interpreter_call` replay path

Current invariants:

- Grouped `programmatic_tool_calling.{enabled}` is the canonical write shape.
- Turning on the built-in tool alone is not enough; eligible tools must also
  carry `allowed_callers` including `"programmatic"`.
- Tool search runs as a top-level tool, not from inside generated JavaScript.
  Deferred (`defer_loading=true`) tools must be loaded by the model before a
  program that needs them starts; an already-running program cannot invoke
  tool search.
- `program_output.status` is `completed` or `incomplete`, and its `result` is
  a JSON string owned by your prompt's program-result-shape instructions; the
  surrounding item shape is the API contract. These are separate contracts.
- The local pinned OpenAI SDK does not expose typed program item models yet, so
  this provider uses permissive raw Responses payload passthrough, mirroring
  the tool_search / apply_patch approach.

Current non-support:

- Fully stateless replay of KAIT-owned history for paused programs
  KAIT does not yet materialize `program` items into completed history content,
  so a `store=false` continuation rebuilt purely from KAIT messages lacks the
  program item. Use Responses server-side state (`store=true` or
  `previous_response_id`) for program continuation, or replay raw `program`
  items at the application layer via the direct input path above.
- Program-level approval orchestration
  MCP `require_approval` pauses still surface as `mcp_approval_request`
  events; approving remains the application's responsibility.

## Multi-agent Contract (Beta)

KAIT exposes GPT-5.6 Multi-agent as a Responses request mode, gated to GPT-5.6
models.

Supported raw JSON shape:

```json
{
  "multi_agent": {
    "enabled": true,
    "max_concurrent_subagents": 3
  }
}
```

Current runtime support:

- `multi_agent.{enabled, max_concurrent_subagents}` request shaping, sent via
  `extra_body` with the `OpenAI-Beta: responses_multi_agent=v1` header (the
  documented raw-HTTP contract; the local pinned SDK has no `beta.responses`
  surface)
- Official limitation enforcement when enabled: `reasoning.summary` and
  `max_tool_calls` are dropped from the request with a warning
- Non-stream and stream translation of `multi_agent_call`,
  `multi_agent_call_output`, and `agent_message` items into KAIT native tool
  events (`tool_name="multi_agent"`) with raw payload passthrough (`action`,
  `arguments`, `output`, `agent_name`, `author`, `recipient`); these hosted
  actions are never surfaced as executable function calls
- Agent attribution: `/root` owns final assistant content. A message explicitly
  labeled `phase="commentary"` remains user-visible intermediate assistant text
  regardless of agent attribution. Other non-root message items are skipped in
  non-stream parsing, and their streamed text deltas are routed to the thinking
  channel with an `agent_name` tag instead of the content stream
- `function_call` items from any agent in the tree keep flowing through the
  normal tool-call path; the application executes them and returns
  `function_call_output` as usual (HTTP continuation loop)

Current invariants:

- `multi_agent` is dropped with a warning on non-GPT-5.6 models.
- Enabling Multi-agent implicitly enables server-side auto compaction per
  agent; an explicit `context_management.compact_threshold` still overrides
  the threshold and keeps the existing beta header behavior.
- The default and recommended `max_concurrent_subagents` is `3`; the API has
  no fixed upper bound, tree-depth, or total-subagent limit.
- Item schemas may change while Multi-agent is in beta; translation is
  permissive raw payload passthrough, mirroring the PTC approach.
- `openai_codex_oauth` rejects `multi_agent` with a clear ValueError instead
  of silently degrading to single-agent (behavioral options fail fast;
  optimization knobs like prompt-cache fields are silently stripped per the
  narrower ChatGPT backend contract). Its transport boundary also strips
  per-request `extra_headers`/`extra_query` so the WebSocket body serializer
  never sees HTTP-option keys. Multi-agent requires the public OpenAI API via
  `auth_mode="api_key"`, and the manifest scopes the option to that auth mode
  (`applies_to_auth_modes`).

Current non-support:

- WebSocket mode and `response.inject`
  This provider remains an HTTP `responses.create` / `responses.stream`
  wrapper (see WebSocket Mode Contract). Tool outputs resume paused agents via
  the HTTP continuation loop, not mid-response injection.
- `/responses/compact` with Multi-agent (unsupported upstream); explicit
  compact-window lifecycle stays at the application layer either way.
- Developer-message routing policy for when the root should spawn subagents
  is prompt authoring, owned by the application/processor layer.

## WebSocket Mode Contract

KAIT does not currently expose the Responses WebSocket transport inside
`llm_direct`. The OpenAI provider remains an HTTP `responses.create` /
`responses.stream` wrapper. The adoption decision, ordering, and the
conditions for relaxing the `store=false` continuation suppression are
recorded in `KAIT DOCS/0. 아키텍처/Transport_Reliability_SSOT.md` §8
(OpenAI public API is slice 2; `response.inject` is not adopted).

Current invariants:

- `ainvoke` maps to HTTP `responses.create`
- `astream` maps to HTTP SSE via `responses.stream`
- HTTP continuation recovery retries once with full input history when
  `previous_response_id` server state is stale or missing
- `store=false` still suppresses automatic `previous_response_id` optimization
  here, because this provider does not own the WebSocket connection-local cache
  path

Current non-support:

- WebSocket `response.create` transport/session lifecycle
- WebSocket-only `generate=false` warmup requests
- Connection-local continuation semantics where `store=false` can still resume
  from the most recent socket-cached response
- Connection-level policies such as one in-flight response per socket,
  reconnect-after-60-minutes, or websocket-specific error recovery

## Priority Processing Contract

OpenAI Priority processing is a request scheduling tier for latency-sensitive,
user-facing traffic. KAIT exposes it as provider config `service_tier` for both
Responses and Chat Completions transports.

Supported config:

```json
{
  "service_tier": "priority"
}
```

Grouped Responses config is also accepted:

```json
{
  "responses": {
    "service_tier": "priority"
  }
}
```

Current runtime support:

- `service_tier=priority` request passthrough for Responses and Chat Completions
- `service_tier=project_default` (the manifest default) omits the request field so
  the OpenAI Project Service Tier setting remains authoritative
- Explicit `service_tier=default` passthrough for Standard/default processing
- Served tier surfaced as assistant/stream `response_metadata.service_tier`
- The response field, not request intent, is the authoritative observation when
  Priority traffic is downgraded to Standard/default

Operational guardrails:

- Use Priority for regular, high-value user-facing traffic where latency matters.
- Do not use it for ETL, batch processing, evaluations, or erratic traffic.
- Standard and Priority share model rate-limit accounting and normal retry/backoff.
- Cache discounts still apply. Model availability, premium pricing, ramp-rate
  thresholds, and unsupported categories remain OpenAI-owned current policy.

## Webhooks / Background Contract

KAIT only supports the request-side half of this flow inside `llm_direct`:
creating OpenAI Responses requests that return a background response handle.
Webhook delivery, signature verification, dedupe, and callback routing stay in
the application layer.

Supported config shapes:

```json
{
  "background": true
}
```

Preferred grouped shape:

```json
{
  "responses": {
    "background": true
  }
}
```

Current runtime support:

- Request-level passthrough for `background=true` on non-stream Responses calls
- Non-stream assistant metadata now carries `openai_response_id` and
  `response_status`, so the application layer can correlate follow-up polling
  or webhook events

Current invariants:

- Background mode is non-streaming only in this provider.
- `astream` with `background=true` fails fast instead of sending an invalid
  mixed transport contract downstream.
- OpenAI webhook verification helpers (`webhooks.unwrap`,
  `InvalidWebhookSignatureError`) are not wrapped here.

Current non-support:

- Dashboard webhook provisioning and event subscription lifecycle
- Inbound webhook HTTP endpoints, Standard Webhooks signature verification,
  dedupe via `webhook-id`, and background worker dispatch
- `responses.retrieve` / polling wrappers for background jobs

## Streaming Contract

KAIT normalizes OpenAI Responses SSE into the existing stream event contract
instead of exposing raw SDK event classes upstream.

Current runtime support:

- Text streaming via `response.output_text.delta`
- Fallback text emission via `response.output_text.done` when no prior delta was
  emitted for the same content part
- Refusal streaming via `response.refusal.delta` / `response.refusal.done`
- Annotation updates via `response.output_text.annotation.added`, surfaced as
  incremental `response_metadata` events
- Lifecycle absorption for `response.created`, `response.in_progress`,
  `response.completed`, and `response.failed`
- SSE `error` / `response.error` converted into KAIT `error` events instead of
  crashing the stream parser

Current invariants:

- Output-item parsing remains the SSOT for tool lifecycle translation.
- Final `response_metadata` still comes from the parsed final response, but it
  now carries `response_status` and falls back to streamed annotations when the
  final payload does not.
- Stream refusal text is treated as user-visible content, not hidden metadata.

## File Inputs Contract

KAIT supports OpenAI Responses `input_file` request parts through the formatter
path. This is request-shape support only; file upload/retrieval lifecycle stays
outside the provider.

Supported user/tool content shapes:

```json
{
  "type": "input_file",
  "file_id": "file_123",
  "filename": "spec.pdf"
}
```

```json
{
  "type": "input_file",
  "file_url": "https://example.com/spec.pdf",
  "filename": "spec.pdf"
}
```

```json
{
  "type": "input_file",
  "file_data": "data:application/pdf;base64,....",
  "filename": "spec.pdf"
}
```

Current runtime support:

- `input_file` and legacy `file` parts in user messages
- `file_id`, `file_url`, or base64 `file_data`
- Tool outputs that contain file parts, normalized back into Responses
  `function_call_output.output`
- Assistant/history file parts downgraded to text placeholders, because
  Responses assistant messages do not carry input-file parts directly

Current invariants:

- `file_url` is limited to absolute `http` / `https` URLs.
- Data URLs in `file_data` are accepted and normalized down to raw base64.
- The provider does not emulate OpenAI server-side PDF, document, or
  spreadsheet augmentation behavior; it only preserves the request contract.

Current non-support:

- Files API upload/retrieve/delete lifecycle and `purpose=user_data`
  provisioning
- Request-size enforcement for the documented 50 MB aggregate limit
- MIME/extension allowlist enforcement beyond basic `input_file` field
  normalization

## File Search Contract

KAIT exposes OpenAI file search through the Responses API native tool path.

Supported raw JSON shape:

```json
{
  "file_search": {
    "enabled": true,
    "vector_store_ids": ["vs_123"],
    "max_num_results": 5,
    "filters": {
      "type": "eq",
      "key": "team",
      "value": "docs"
    },
    "ranking_options": {
      "ranker": "auto",
      "score_threshold": 0.4
    }
  }
}
```

Current runtime support:

- `vector_store_ids`
- `vector_store_id` single-string alias, normalized to `vector_store_ids`
- `max_num_results`
- `filters`
- `ranking_options`
- Non-stream and stream translation of `file_search_call` into KAIT native tool
  events, including `queries` and optional `results`

Current invariants:

- `vector_store_ids` is required when the tool is enabled. These are OpenAI Vector Store IDs (`vs_*`) created by the OpenAI Dashboard/API after files are uploaded and indexed.
- Grouped `file_search.{enabled,...}` is the canonical write shape, but the runtime still reads legacy persisted flat configs. A single `vector_store_id` string is accepted as an ergonomic alias.
- `max_num_results` is capped to the documented tool limit of 50.

Current non-support:

- The Responses request-level `include` knob for returning raw search results is
  not exposed as a first-class provider config flag yet. If you need that path,
  wire it at the application/request layer together with downstream parsing.
- Retrieval API / vector-store CRUD/search lifecycle
  Those are not wrapped in this OpenAI LLM provider. Create the Vector Store and attach files through OpenAI Dashboard/API or keep that lifecycle in `core/rag_direct` / application code until an actual `rag_direct/providers/openai` provider exists.

## Tool Search Contract

KAIT exposes OpenAI tool search through the Responses API native tool path.

Supported raw JSON shape:

```json
{
  "tool_search": {
    "enabled": true,
    "execution": "client",
    "input_schema": {
      "type": "object",
      "properties": {
        "surface": {
          "type": "string"
        }
      }
    }
  }
}
```

Preferred raw JSON shape:

```json
{
  "tool_search": {
    "enabled": true,
    "execution": "client",
    "input_schema": {
      "type": "object",
      "properties": {
        "surface": {
          "type": "string"
        }
      }
    }
  }
}
```

Current runtime support:

- Hosted and client-executed `tool_search` tool config passthrough
- `tool_search_output` input items for client-mode follow-up turns
- Non-stream and stream translation of `tool_search_call` and
  `tool_search_output` into KAIT native tool events/metadata
- `defer_loading` passthrough on deferred function tools
- Raw `namespace` tool passthrough with recursive child tool normalization
- `defer_loading` passthrough on MCP server definitions

Current invariants:

- Turning on `tool_search` alone is not enough; searchable functions,
  namespaces, or MCP servers must also carry `defer_loading=true`.
- Grouped `tool_search.{enabled,...}` is the canonical write shape, but the runtime still reads legacy persisted configs.
- Namespace support currently lives in raw tool payloads (`config.tools`), not
  in the provider manifest UI.
- Client-mode `tool_search_output` requires `call_id` and a `tools` array.

Current non-support:

- The local pinned OpenAI SDK does not expose typed `tool_search` request/output
  models yet. This provider intentionally uses raw Responses payload passthrough
  and contract tests instead of inventing a second local schema.

## MCP / Connectors Contract

KAIT exposes OpenAI remote MCP servers and OpenAI-managed connectors through the
same built-in `mcp` tool.

Supported raw JSON shape:

```json
{
  "mcp": {
    "enabled": true,
    "server_label": "Dropbox",
    "connector_id": "connector_dropbox",
    "authorization": "<oauth access token>",
    "require_approval": "never"
  }
}
```

Current runtime support:

- Remote MCP servers via `server_url`
- OpenAI connectors via `connector_id`
- `allowed_tools`
- `require_approval`
- `defer_loading`
- `mcp_approval_response` input items for approval loops
- Non-stream and stream translation of `mcp_list_tools`, `mcp_call`, and
  `mcp_approval_request` into KAIT native tool events/metadata

Current invariants:

- At least one of `server_url` or `connector_id` must be present.
- Grouped `mcp.{enabled,...}` is the canonical write shape, but the runtime still reads legacy persisted configs.
- `connector_id` currently requires `authorization`.
- `server_label` is auto-derived from `connector_id` or `server_url` host when
  omitted, but explicit labels are preferred for stable traces.

## Code Interpreter Contract

KAIT exposes OpenAI code interpreter through the Responses API native tool path.

Supported raw JSON shape:

```json
{
  "code_interpreter": {
    "enabled": true,
    "container": {
      "type": "auto",
      "memory_limit": "4g",
      "file_ids": ["file_123"]
    }
  }
}
```

Current runtime support:

- `container` as either a string container id, string `"auto"`, or an auto-container object
- Auto-container normalization for `memory_limit` and `file_ids`
- Raw `code_interpreter_call` input items for manual conversation-state /
  auto-container reuse flows
- Non-stream and stream translation of `code_interpreter_call` into KAIT native
  tool metadata/events under `tool_name="code_execution"`
- Preservation of assistant `output_text.annotations`, including
  `container_file_citation`, in response metadata

Current invariants:

- If `code_interpreter.enabled=true` and `container` is omitted, KAIT sends the minimal hosted auto-container `{"type":"auto"}` instead of removing the tool.
- Grouped `code_interpreter.{enabled,...}` is the canonical write shape, but the runtime still reads legacy persisted configs.
- Auto-container objects currently normalize only `type="auto"`,
  `memory_limit`, and `file_ids`.
- If you are not using `previous_response_id`, keep prior
  `code_interpreter_call` items in context when you want OpenAI auto-container
  reuse to continue across turns.

Current non-support:

- OpenAI Containers create/retrieve/files lifecycle APIs are not wrapped by
  `llm_direct`. Provision containers and download artifacts in the application
  layer, then pass the resulting container id or auto-container config through
  the provider.

## Computer Use Contract

KAIT exposes OpenAI computer use through the Responses API native tool path.

Supported raw JSON shape:

```json
{
  "computer": {
    "enabled": true,
    "display_width": 1600,
    "display_height": 900,
    "environment": "browser"
  }
}
```

Preferred raw JSON shape:

```json
{
  "computer": {
    "enabled": true,
    "display_width": 1600,
    "display_height": 900,
    "environment": "browser"
  }
}
```

Current runtime support:

- Built-in OpenAI `computer` tool config normalization
- Raw `computer_call_output` input items for screenshot-return loops
- Non-stream and stream translation of `computer_call` into KAIT native tool
  events
- Both GA-style `actions[]` payloads and current SDK-style singular `action`
  payloads

Current invariants:

- `display_width`, `display_height`, and `environment` are required by OpenAI. If omitted, KAIT applies a default browser viewport: `1024x768`, `environment="browser"`.
- Grouped `computer.{enabled,...}` is the canonical write shape, but the runtime still reads legacy persisted configs.
- GA-capable models use the exact `{"type":"computer"}` wire shape. The dedicated `computer-use-preview` model keeps the legacy preview wire type and its viewport/environment fields.
- Requests using `computer_use_preview` get `truncation="auto"` unless the caller explicitly set a truncation policy. Explicit `type="computer"` does not get forced truncation.
- Harness execution, screenshot capture, coordinate remapping, and confirmation policy stay outside `llm_direct`; this provider only forwards the tool contract and normalizes returned `computer_call` events.

## Shell / Skills Contract

KAIT exposes OpenAI shell through the Responses API native tool path.

Supported raw JSON shape:

```json
{
  "shell": {
    "enabled": true,
    "environment": {
      "type": "container_auto",
      "network_policy": {
        "type": "allowlist",
        "allowed_domains": ["pypi.org", "files.pythonhosted.org"]
      },
      "skills": [
        {
          "type": "skill_reference",
          "skill_id": "<skill_id>",
          "version": "latest"
        }
      ]
    }
  }
}
```

Preferred raw JSON shape:

```json
{
  "shell": {
    "enabled": true,
    "environment": {
      "type": "container_reference",
      "container_id": "cntr_123",
      "network_policy": {
        "type": "allowlist",
        "allowed_domains": ["httpbin.org"],
        "domain_secrets": [
          {
            "domain": "httpbin.org",
            "name": "API_KEY",
            "value": "debug-secret-123"
          }
        ]
      }
    }
  }
}
```

Current runtime support:

- Hosted shell environment passthrough via `environment.type`
- `container_auto` and `container_reference` with `container_id`
- `network_policy.allowed_domains`
- `network_policy.domain_secrets`
- Hosted skills via `skill_reference`
- Local skills via `name` + `path`
- Raw `shell_call_output` input items for local shell continuation loops
- Non-stream and stream translation of `shell_call` and `shell_call_output`
  into KAIT native tool events

Current invariants:

- `environment.type` is required when `shell.environment` is present.
- Grouped `shell.{enabled,...}` is the canonical write shape, but the runtime still reads legacy persisted configs.
- `network_policy.allowed_domains` is normalized to host allow-lists.
- `domain_secrets` are kept only when `domain`/`name`/`value` are complete, and
  when the secret domain stays inside the normalized allow-list.
- Hosted shell and local shell skill shapes are both normalized, but the
  provider intentionally stays permissive on extra fields to avoid SDK/docs skew
  hard-failing at the KAIT layer.
- This provider only normalizes and forwards shell environment payloads. Actual
  hosted-shell availability still depends on the deployed OpenAI endpoint and
  SDK/runtime combination.

Current non-support:

- OpenAI Containers create/files lifecycle APIs are not wrapped by `llm_direct`.
  If you need container provisioning or artifact download, handle those APIs in
  your application layer and pass `container_reference` into the provider.
- Deprecated `local_shell` / `local_shell_call_output`
  This provider intentionally does not implement the older codex-only local
  shell surface. It fails fast and directs callers to the standard `shell`
  tool with `environment.type="local"` instead.

## Apply Patch Contract

KAIT exposes OpenAI apply patch through the Responses API native tool path.

Supported raw JSON shape:

```json
{
  "apply_patch": {
    "enabled": true
  }
}
```

Current runtime support:

- Built-in OpenAI `apply_patch` tool enablement
- Raw `apply_patch_call_output` input items for patch-harness follow-up turns
- Non-stream and stream translation of `apply_patch_call` into KAIT native tool
  events, including raw `operation` payload passthrough

Current invariants:

- `apply_patch` itself has no provider-level parameters beyond enablement.
- Your application still owns the actual patch harness, filesystem safety, and
  reporting one `apply_patch_call_output` per `call_id`.
- `apply_patch_call_output` currently requires `call_id` and `status`, with an
  optional human-readable `output` string.

Current non-support:

- The local pinned OpenAI SDK does not expose typed `apply_patch` request/output
  models yet. This provider intentionally normalizes raw Responses payloads
  instead of inventing a second local schema.

## Image Generation Contract

KAIT exposes OpenAI image generation through the Responses API native tool path.

Supported raw JSON shape:

```json
{
  "image_generation": {
    "enabled": true,
    "quality": "high",
    "size": "1536x1024",
    "background": "transparent",
    "action": "edit",
    "format": "webp",
    "compression": 80,
    "partial_images": 2,
    "model": "gpt-image-1.5"
  }
}
```

Current runtime support:

- Built-in OpenAI `image_generation` tool config normalization
- `format` -> `output_format`, `compression` -> `output_compression`
- `quality`, `size`, `background`, `action`, `partial_images`, `model`,
  `input_fidelity`, `moderation`, `input_image_mask`
- Raw `image_generation_call` input items for image-id follow-up turns
- Non-stream translation of `image_generation_call` into KAIT native tool
  metadata, including `revised_prompt` and returned `action`
- Stream translation of `image_generation_call` plus typed partial-image events

Current invariants:

- Grouped `image_generation.{enabled,...}` is the canonical write shape, but the runtime still reads legacy persisted configs.
- `partial_images` is normalized to the documented 0..3 range.
- `image_generation_call` follow-up input currently requires `id`.
- Previous assistant-generated images remain transcript/segment-owned history artifacts by default and are not re-authored as a later user turn's `input_image`. Explicit `history_carryover=true` (or `always`) opts into the legacy/stateless local bridge when native continuity is unavailable.
- Conversational edit continuity also uses OpenAI Responses state when available: transient `previous_response_id` extracted from history metadata or explicit `image_generation_call` item replay, with `image_generation.action` left at `auto` unless the application explicitly forces `generate` or `edit`.
- `image_generation` requests default to `store=true` when `responses.store` is unset, because multi-turn editing can rely on persisted Responses items. Explicit `responses.store=false` is still respected and disables server-side item continuity; resolved history images are supplied only when the legacy `history_carryover=true` bridge is explicitly enabled.
- A current-turn user image part is still forwarded as `input_image`. Arbitrary external assistant images are not promoted as generated-image edit inputs; the bridge is limited to KAIT generated-image references or resolved data URLs from generated-image history.

Current non-support:

- Streaming partial-image controls exposed by the separate Images API
  (`images.generate(stream=true)`) are outside this provider.
- Tool forcing for image generation stays at the request/application layer via
  `tool_choice`; it is not promoted to a provider config flag here.
