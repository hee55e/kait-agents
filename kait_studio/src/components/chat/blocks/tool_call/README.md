# Tool Call Style SSOT

`tool_call/` is the SSOT surface for UTCP tool result rendering.

The reference implementation is [AIProfileStyle.tsx](./AIProfileStyle.tsx).
It is the preferred pattern because live streaming and refresh/history restoration render from the same block contract.

## Standard

- A `tool_call` style must render from `block` only.
- The only stable inputs are `block.toolName`, `block.status`, `block.completed`, `block.result`, and explicit block fields derived from the same payload.
- Summary and expanded detail must come from the same parsed `block.result`.
- A style must not depend on `message_metadata`, `tool_logs`, transcript text summaries, or other live-only side channels to decide what the result means.
- If the structured result exists, the style must render that structure. It must not replace it with generic completion copy such as `Search completed`.
- Streaming and completed/refresh states must preserve the same semantic payload. Different visual density is allowed, different meaning is not.

## Reference Pattern

Use the `AIProfileStyle.tsx` pattern when building or reviewing a tool style:

1. Parse `block.result` once into a typed payload.
2. Derive compact summary from that parsed payload.
3. Derive detail markdown from that same parsed payload.
4. Use `block.status` / `block.completed` only for execution state, not for payload meaning.
5. Keep all UI branches semantically equivalent between live and restored renders.

## Live Argument Projection

While a provider streams tool arguments, the block carries `partialArguments`
(a growing, unparseable JSON string). This arrives for **every** tool — it is
attached generically in `core/streaming/toolEvents.ts`, not per tool.

Decoding is owned by [`../../utils/liveToolArguments.ts`](../../utils/liveToolArguments.ts).
A style declares a `LiveArgumentSpec` — which fields are its identity
(`headerKeys`) and which field carries its body (`bodyKeys`) — and calls
`projectLiveArguments`. The decoder owns decoding; the spec owns meaning.

Not every tool streams a single text body. `file_ops` edit streams an `edits`
array and batch_edit streams a `files` array of those, so those are decoded as
*structure* via `parsePartialArguments` / `parsePartialJson` — a tolerant
partial-JSON reader that closes open containers and drops half-written tokens.
Values already complete are exact; only the value still being written is
truncated.

Rendering a draft:

| face | file | used by |
|---|---|---|
| growing text body | [`LiveDraftStrip.tsx`](./LiveDraftStrip.tsx) | shared shell |
| write | [`LiveWriteDraftPreview.tsx`](./LiveWriteDraftPreview.tsx) | `file_ops` write |
| edit / batch_edit | [`LiveEditDraftPreview.tsx`](./LiveEditDraftPreview.tsx) | `file_ops` edit, batch_edit |

Per-tool faces supply only the label and meter. Do not hand-roll another
scrolling `<pre>`.

Current specs: `WRITE_DRAFT_SPEC` (liveWriteDraft.ts), `liveEditDraft.ts`
(structured), `ARTIFACT_LIVE_ARGUMENT_SPEC` (ArtifactStyle.tsx),
`APP_LIVE_ARGUMENT_SPEC` (AppStyle.tsx), `CORPUS_LIVE_ARGUMENT_SPEC`
(CorpusStyle.tsx), `GENERATE_LIVE_ARGUMENT_SPEC` (GenerateStyle.tsx),
`DELEGATION_LIVE_ARGUMENT_SPEC` (DelegationBaseStyle.tsx).

Field names come from the tool's UTCP manifest, not from guesswork — `edit` uses
`edits[{op, oldText, newText, anchor, content, line}]`, delegation uses
`instruction`, generate uses `prompt`.

### Live `+/-` vs Diff Review

These are two different surfaces and the distinction is easy to lose:

| | live edit preview | Diff Review |
|---|---|---|
| owner | streamed arguments | canonical `file_diff` result |
| means | what the model **asked for** | what actually **landed** |
| reached by | `LiveEditDraftPreview` while running | `diff` template from `block.result` |

Rendering `+`/`-` in the live preview is allowed: an edit's arguments already
*are* two operands ("replace THIS with THAT"), so marking them is presentation,
not derivation. What stays forbidden is unchanged — `resolveTemplateName` must
never route to the `diff` template from arguments, and `normalizeDiffBlock` must
never build a canonical diff payload from them (routing.test.ts,
liveEditDiffStreaming.test.ts).

Keep the two visually distinct. An edit can fail to match or be a `dry_run`, so
the live preview must not read as an applied result: no line numbers, no hunk
headers, no `data-diff-row`, and it stays inside the draft chrome.

Counting rule: `oldText` is removed (`-`), `newText`/`content` is added (`+`),
and an insert's `anchor` is **neither** — it is a location, and counting it
would overstate the change.

Rules:

- Do not write another private partial-JSON regex. Declare a spec instead.
- A projected draft is a **preview**, never a result. It must not be promoted to
  a canonical diff payload or to canonical `content`, and must not be used for
  identity that binds durable state (e.g. viewport binding).
- A style that renders during streaming must show running state. Rendering a
  completion receipt while arguments are still arriving is a defect.

### Live visual preview

`ArtifactStyle` also paints the draft into its preview iframe while the model
writes, so an app appears to build in place. Constraints that must hold:

- **Tolerant types only** (`LIVE_PREVIEW_TYPES`: `html`, `svg`). React/app need
  a complete compile and mermaid throws on a partial graph, so those stay
  preview-on-completion.
- **Throttled** (`LIVE_PREVIEW_THROTTLE_MS`). Swapping `srcDoc` reparses the
  whole document; one repaint per interval reads as building, one per token is
  a reload storm.
- **Sandbox stays `allow-scripts`.** Never add `allow-same-origin` alongside it
  — combined, generated content can remove its own sandbox.
- A build failure on a half-written document must degrade to no preview, never
  take the card down.

## Anti-patterns

These are incorrect and must not be introduced:

- A per-tool summary layer that says only `completed`, `done`, `Search completed`, or similar when a structured result exists.
- Re-parsing a different source for refresh than for live rendering.
- A style that looks correct during streaming but falls back to generic text after history rebuild.
- A tool-specific style file whose only purpose is to summarize or restate generic result data that the default `tool_call` renderer can already render.

## Review Rule

If a tool style renders differently between:

- live streaming
- completed terminal patch
- refresh/history rebuild

then that style is wrong until the difference is removed at the `tool_call` contract level.

## Boundary Rule

- `tool_call/` owns UTCP tool-call rendering.
- A tool-specific renderer belongs here only when it adds real structured semantics that cannot be expressed cleanly by the generic `tool_call` renderer.
- If a renderer is only a summary veneer over `block.result`, remove it and extend the generic renderer instead.

## Current Guidance

- Prefer extending [DefaultStyle.tsx](./DefaultStyle.tsx) and [resultRender.ts](./resultRender.ts).
- Treat [AIProfileStyle.tsx](./AIProfileStyle.tsx) as the canonical example for a stable specialized tool renderer.
- Do not introduce a `SearchStyle`-like veneer that restates search payloads differently from the generic `tool_call` renderer.
- Search-shaped UTCP tool results should be rendered by the generic `tool_call` renderer unless there is a truly distinct block contract.
