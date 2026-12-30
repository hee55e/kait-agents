/**
 * Attach wire contract: a typed view over the language-neutral declaration.
 *
 * The declaration lives in `kait_os_main/contracts/attach_surface.json` for the same reason
 * `richMediaContract.ts` does: two runtimes must agree on it — this parser (TypeScript) and the
 * system-prompt projection (Python) — and neither language can read the other's source.
 *
 * What this surface *is*: a file the model hands to the Owner. That is a different object from
 * `kait-media`. A media card is content the Owner looks at, identified by its pixels and its layout.
 * An attachment is an object the Owner receives, identified by its name, its type, its size and its
 * page count, and it exists so it can be opened, downloaded or saved. The reference the Owner shared
 * shows the difference plainly: a PDF card reads `gunpo_youth_cheatkey50 / 10페이지 · 16.9MB · pdf`.
 * Those are file attributes, not a picture.
 *
 * This file adds no constraints of its own. It narrows the JSON into types and fails loudly at load
 * if the JSON and the declared unions disagree — a silent mismatch here is exactly how the prompt
 * and the parser drift apart.
 */
import raw from '../../kait_os_main/contracts/attach_surface.json'

export const ATTACH_SURFACE_LANGUAGE: string = raw.language
export const ATTACH_WIRE_VERSION: number = raw.wireVersion
export const MAX_ATTACH_BYTES: number = raw.maxPayloadBytes
export const ATTACH_URL_LIMIT: number = raw.urlMaxLength
export const MAX_ATTACH_ITEMS: number = raw.maxItems
export const ATTACH_BLOCK_KEYS: readonly string[] = raw.blockKeys
export const ATTACH_ITEM_KEYS: readonly string[] = raw.itemKeys
export const ATTACH_LIMITS = raw.limits
export const ATTACH_BYTES_MIN: number = raw.bytesMin
export const ATTACH_PAGES_MIN: number = raw.pagesMin

/**
 * File kinds are declared here as a type only. A TypeScript union cannot be read from JSON, so the
 * names appear once as types; `assertContractMatchesJson` below rejects a JSON that disagrees.
 */
export type AttachKind =
  | 'pdf'
  | 'video'
  | 'audio'
  | 'image'
  | 'doc'
  | 'sheet'
  | 'slide'
  | 'archive'
  | 'text'
  | 'other'

export const ATTACH_KINDS: readonly AttachKind[] = [
  'pdf', 'video', 'audio', 'image', 'doc', 'sheet', 'slide', 'archive', 'text', 'other',
]

export const ATTACH_DEFAULT_KIND: AttachKind = 'other'

/**
 * Extension to kind, so a payload that omits `kind` still draws the right icon.
 *
 * This is a lookup, not an inference the model has to make: the file's own name carries the answer,
 * and asking the model to repeat it invites the two to disagree.
 */
export const ATTACH_EXTENSION_KINDS: Readonly<Record<string, AttachKind>> = Object.freeze(
  Object.fromEntries(
    Object.entries(raw.extensionKinds).map(([extension, kind]) => [extension, kind as AttachKind]),
  ),
)

/** Reject a JSON that declares a kind this build does not know, or omits one it does. */
function assertContractMatchesJson(): void {
  for (const kind of raw.kinds) {
    if (!ATTACH_KINDS.some((known) => known === kind)) {
      throw new Error(`attach_surface.json: unknown kind ${kind}`)
    }
  }
  if (raw.kinds.length !== ATTACH_KINDS.length) {
    throw new Error('attach_surface.json: kind count does not match the declared union')
  }
  if (!ATTACH_KINDS.some((known) => known === raw.defaultKind)) {
    throw new Error(`attach_surface.json: unknown defaultKind ${raw.defaultKind}`)
  }
  for (const [extension, kind] of Object.entries(raw.extensionKinds)) {
    if (!ATTACH_KINDS.some((known) => known === kind)) {
      throw new Error(`attach_surface.json: extension ${extension} maps to unknown kind ${kind}`)
    }
  }
}

assertContractMatchesJson()
