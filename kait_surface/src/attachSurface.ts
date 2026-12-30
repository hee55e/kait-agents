/**
 * Parser for the `kait-attach` wire contract.
 *
 * The constraints this enforces are declared in `attachSurfaceContract.ts`. This file is the
 * behaviour; that file is the shape. Keep them apart: the prompt generator reads the declaration,
 * so a constraint written only here is invisible to the model that has to satisfy it.
 *
 * The one design decision worth naming: `asset` is validated as a *managed reference*, not as an
 * arbitrary URL. An attachment is a file the backend already owns — it was ingested, hashed and
 * given a durable `assets://attachments/<path>` identity by `services.assets`. Accepting an http(s)
 * URL here would let a payload point at a file the host cannot serve, which renders a card whose
 * open and download buttons both fail. The card would look like a model error instead of a wiring
 * error, so the reference is restricted to the namespaces the host can actually resolve.
 */
import {
  ATTACH_BLOCK_KEYS,
  ATTACH_BYTES_MIN,
  ATTACH_DEFAULT_KIND,
  ATTACH_EXTENSION_KINDS,
  ATTACH_ITEM_KEYS,
  ATTACH_KINDS,
  ATTACH_LIMITS,
  ATTACH_PAGES_MIN,
  ATTACH_URL_LIMIT,
  ATTACH_WIRE_VERSION,
  MAX_ATTACH_BYTES,
  MAX_ATTACH_ITEMS,
  type AttachKind,
} from './attachSurfaceContract'

export { ATTACH_SURFACE_LANGUAGE, MAX_ATTACH_BYTES } from './attachSurfaceContract'
export type { AttachKind } from './attachSurfaceContract'

/** One file the model hands to the Owner. All text is plain text. */
export interface AttachItem {
  /** Durable managed reference: `assets://…`, `/files/…` or `/api/v1/…`. */
  asset: string
  /** The file's own name, including its extension. This is what the Owner recognises it by. */
  name: string
  /** Resolved from `name`'s extension when the payload omits it. */
  kind: AttachKind
  /** Size in bytes. Absent when the payload does not know it. */
  bytes?: number
  /** Page count, for a paginated document. Absent for anything else. */
  pages?: number
  title?: string
  description?: string
  meta?: string[]
  badge?: string
}

export interface AttachBlock {
  version: 1
  title?: string
  items: AttachItem[]
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function optionalText(value: unknown, maxLength: number): value is string | undefined {
  return value === undefined || (typeof value === 'string' && value.length <= maxLength)
}

function nonblank(value: unknown, maxLength: number): value is string {
  return typeof value === 'string' && value.length <= maxLength && value.trim().length > 0
}

function onlyKeys(value: Record<string, unknown>, allowed: readonly string[]): boolean {
  return Object.keys(value).every((key) => allowed.includes(key))
}

function hasUnsafeCharacters(value: string): boolean {
  for (let index = 0; index < value.length; index++) {
    const code = value.charCodeAt(index)
    // Space (32) is allowed on purpose, and this is the one character worth arguing about.
    //
    // The asset service builds a reference from the file's own workspace path, so its key carries
    // whatever the path carries — and our output directory is literally `KAIT DOCS`. Measured
    // 2026-12-10: `/files/assets/imported/space probe file.md` (raw) and its `%20` form both return
    // 200, so the host serves a spaced key either way. An earlier `code <= 32` therefore refused a
    // reference the host had just issued: the payload was rejected, the card fell back to raw JSON,
    // and the file the model meant to hand over became unreadable text.
    //
    // Everything else stays refused. C0 controls (0-31) and DEL (127) cannot appear in a key the
    // host issued and are the characters that break a URL or a log line. Backslash (92) is refused
    // for a different reason: it is a path separator on Windows, so a reference containing one has
    // two possible meanings and no canonical form.
    if (code < 32 || code === 127 || code === 92) return true
  }
  return false
}

/**
 * True when the reference names something the host can serve.
 *
 * Deliberately narrower than the media parser's `safeUrl`: an http(s) URL is refused here even
 * though a media card accepts one, because an attachment's whole purpose is to be opened and saved
 * locally, and a remote URL cannot be. The two surfaces have different jobs, so they have different
 * reference policies.
 */
function managedReference(value: unknown): value is string {
  if (typeof value !== 'string' || !value) return false
  if (value.length > ATTACH_URL_LIMIT || hasUnsafeCharacters(value)) return false
  const isManagedPath = /^\/(?:files\/|api\/v1\/)/.test(value)
  const isAssetUri = /^assets:\/\/[^/]+\/.+$/i.test(value)
  if (!isManagedPath && !isAssetUri) return false
  try {
    const path = decodeURIComponent(value.split(/[?#]/, 1)[0])
    return !path.split('/').some((segment) => segment === '.' || segment === '..')
  } catch {
    return false
  }
}

/** The kind a filename implies, or null when the extension is unknown. */
export function kindFromName(name: string): AttachKind | null {
  const match = /\.([a-z0-9]+)$/i.exec(name.trim())
  if (!match) return null
  return ATTACH_EXTENSION_KINDS[match[1].toLowerCase()] ?? null
}

/**
 * The kind to draw for one item.
 *
 * A declared kind wins, because a payload may know something the extension does not say. Otherwise
 * the name decides, and `other` is the honest answer when neither knows — guessing `doc` for an
 * unrecognised extension would draw a document icon over something that is not a document.
 */
function resolveKind(declared: unknown, name: string): AttachKind {
  if (typeof declared === 'string' && ATTACH_KINDS.some((kind) => kind === declared)) {
    return declared as AttachKind
  }
  return kindFromName(name) ?? ATTACH_DEFAULT_KIND
}

function parseItem(value: unknown): AttachItem | null {
  if (!record(value) || !onlyKeys(value, ATTACH_ITEM_KEYS)) return null
  const limits = ATTACH_LIMITS
  if (!managedReference(value.asset)) return null
  if (!nonblank(value.name, limits.name)) return null
  if (!optionalText(value.title, limits.title) || !optionalText(value.description, limits.description)
    || !optionalText(value.badge, limits.badge)) return null
  if (value.meta !== undefined && (!Array.isArray(value.meta)
    || value.meta.length > limits.metaMaxEntries
    || !value.meta.every((entry) => typeof entry === 'string' && entry.length <= limits.metaMaxLength))) {
    return null
  }
  if (value.bytes !== undefined && (typeof value.bytes !== 'number' || !Number.isInteger(value.bytes)
    || value.bytes < ATTACH_BYTES_MIN)) return null
  if (value.pages !== undefined && (typeof value.pages !== 'number' || !Number.isInteger(value.pages)
    || value.pages < ATTACH_PAGES_MIN)) return null

  // Copy known fields only: CSS, HTML, handlers and prototype fields never reach a renderer.
  const item: AttachItem = {
    asset: value.asset,
    name: value.name,
    kind: resolveKind(value.kind, value.name),
  }
  if (typeof value.title === 'string') item.title = value.title
  if (typeof value.description === 'string') item.description = value.description
  if (typeof value.badge === 'string') item.badge = value.badge
  if (Array.isArray(value.meta)) item.meta = [...value.meta] as string[]
  if (typeof value.bytes === 'number') item.bytes = value.bytes
  if (typeof value.pages === 'number') item.pages = value.pages
  return item
}

/**
 * Parse one `kait-attach` payload.
 *
 * Null means the payload is not a valid attachment card. The caller keeps the source text visible in
 * that case: an attachment card that silently drew nothing would hide the file the model meant to
 * hand over, and the human would have no way to tell a broken payload from an empty one.
 */
export function parseAttachBlock(code: string): AttachBlock | null {
  if (!code || code.length > MAX_ATTACH_BYTES) return null
  if (new TextEncoder().encode(code).byteLength > MAX_ATTACH_BYTES) return null
  let value: unknown
  try {
    value = JSON.parse(code)
  } catch {
    return null
  }
  if (!record(value) || !onlyKeys(value, ATTACH_BLOCK_KEYS)) return null
  if (value.version !== ATTACH_WIRE_VERSION) return null
  if (!optionalText(value.title, ATTACH_LIMITS.title)) return null
  const items = value.items
  if (!Array.isArray(items) || items.length < 1 || items.length > MAX_ATTACH_ITEMS) return null

  const block: AttachBlock = { version: 1, items: [] }
  if (typeof value.title === 'string') block.title = value.title
  for (const entry of items) {
    const item = parseItem(entry)
    if (!item) return null
    block.items.push(item)
  }
  return block
}

/**
 * The one-line file facts a card shows under the name: `10페이지 · 16.9MB · pdf`.
 *
 * Shared rather than written per app, because this line *is* the attachment's identity on screen.
 * Two front ends formatting it differently would make the same file look like two files.
 */
export function attachFacts(item: AttachItem, options: { readonly ko: boolean }): string[] {
  const facts: string[] = []
  if (item.pages !== undefined) {
    facts.push(options.ko ? `${item.pages}페이지` : `${item.pages} ${item.pages === 1 ? 'page' : 'pages'}`)
  }
  if (item.bytes !== undefined) facts.push(formatBytes(item.bytes))
  facts.push(item.kind)
  return facts
}

/** Human-sized byte count. Binary units, because that is what a file manager reports. */
export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes}B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let value = bytes / 1024
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  // One decimal below 100, none above. The Owner's reference reads `16.9MB`, which is what a file
  // manager shows for that file; rounding it to `17MB` would be a different number than the one the
  // human can check against the file on disk. An earlier version rounded at 10 and lost that.
  const rounded = value >= 100 ? Math.round(value) : Math.round(value * 10) / 10
  return `${rounded}${units[unit]}`
}
