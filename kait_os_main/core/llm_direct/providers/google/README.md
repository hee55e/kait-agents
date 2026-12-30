# Gemini Provider

`providers/google/` is the official Google Gen AI SDK runtime path for Gemini
inside `llm_direct`.

Code is SSOT. This file is a maintenance map only.

## Current Surface

- `provider.py`
  Non-streaming and streaming `generate_content` execution, response parsing,
  usage extraction, grounding/url-context metadata, tool event conversion.
- `modules/config_tools.py`
  GenerateConfig assembly, model gates, native tool config, structured output,
  thinking, media resolution, explicit cached content, optional safety
  settings.
- `modules/prompt.py`
  Prompt/history conversion, cacheable file ref extraction, Gemini part
  contracts.
- `modules/interaction.py`
  Interactions API / Deep Research request and stream handling.
- `cache_manager.py`
  Explicit cache create/reuse for system prompt and file refs.
- `manifest.json`
  Provider UI/schema SSOT for models, config options, and native tools.

## Implemented Contracts

- Native Gemini tools:
  `google_search`, `url_context`, `google_maps`, `code_execution`,
  `file_search` (model-gated).
- Multimodal input:
  inline data, Gemini file URI, external HTTP(S) file URL forwarding, PDF
  native file parts, code execution parts, thought signature round-trip.
- Gemini controls:
  structured output, thinking, media resolution, explicit caching, optional
  `safety_settings`.
- Metadata:
  grounding metadata, URL context metadata, token usage fields including
  thoughts/cached/tool-use prompt tokens.

## Defaults

- Safety settings are not injected unless explicitly configured.
- If `safety_settings` is configured through the provider config, category
  defaults should stay `OFF`.
- Native tool support must stay model-gated through `manifest.json` plus
  runtime checks.

## Family Boundary

The LLM Direct catalog only advertises models with a real GoogleProvider
invocation/result path through the normalized LLM message and event contract.
It intentionally excludes family-external models even when Google lists them on
the common Gemini models page:

- Embeddings (`gemini-embedding-*`) belong to `embedding_direct` and require
  `embedContent`, not LLM `generateContent`/Interactions invocation.
- Live voice models belong to `realtime_direct` and require a stateful Live API
  WebSocket session.
- TTS, Imagen, Veo, and non-realtime Lyria generation are exposed through the
  Generate Direct native dependency handlers (`google_tts`, `google_images`,
  `google_veo`, `google_lyria`).
- Lyria RealTime belongs to `music_generation_direct`.

Gemini native image models remain advertised here because GoogleProvider has a
concrete conversational invocation and normalized image-result event path for
them.

## Intentionally Not Advertised Yet

- Exact Gemini `count_tokens` / `models.get` runtime surface.
- Batch API runtime surface.
- Generic `computer_use` support on the base Google provider.
- Files API CRUD / GCS registration runtime surface.
- Cache `list/get/update/delete` runtime surface.
- `google_gemini_cli_oauth` parity. That path is separate from this provider.

## Change Rules

When editing this provider, update all affected layers together:

1. `manifest.json`
2. `modules/config_tools.py` / `modules/prompt.py` / `provider.py`
3. `formatters/google/formatter.py` if request or response part shape changes
4. contract tests under `tests/test_google_*` and manifest sync tests

Do not advertise a capability in `manifest.json` before a real runtime entry
point exists.
