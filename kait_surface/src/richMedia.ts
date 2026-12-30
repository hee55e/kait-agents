/**
 * Parser for the `kait-media` wire contract.
 *
 * The constraints this enforces are declared in `richMediaContract.ts`. This file is the behaviour;
 * that file is the shape. Keep them apart: the prompt generator reads the declaration, so a
 * constraint written only here is invisible to the model that has to satisfy it.
 */
import {
  MAX_ITEMS,
  MAX_RICH_MEDIA_BYTES,
  RICH_MEDIA_BLOCK_TITLE_MAX_LENGTH,
  RICH_MEDIA_ITEM_FIELD_LIMITS,
  RICH_MEDIA_LAYOUT_DECLARATIONS,
  RICH_MEDIA_LAYOUT_ITEM_KEYS,
  RICH_MEDIA_LAYOUTS,
  RICH_MEDIA_META_LIMITS,
  RICH_MEDIA_POINT_LIMITS,
  RICH_MEDIA_RATIOS,
  RICH_MEDIA_SOURCE_KEYS,
  RICH_MEDIA_SPEC_LIMITS,
  RICH_MEDIA_V2_BLOCK_KEYS,
  URL_LIMIT,
  type RichMediaLayout,
  type RichMediaRatio,
} from './richMediaContract'

export { MAX_RICH_MEDIA_BYTES, RICH_MEDIA_LANGUAGE } from './richMediaContract'
export type { RichMediaLayout, RichMediaRatio } from './richMediaContract'

/** Persistable, provider-neutral rich-media wire contract. All text is plain text. */
export interface RichMediaSpec {
  k: string
  v: string
  accent?: boolean
}

export interface RichMediaPoint {
  x: number
  y: number
  n: number
  text: string
}

export interface RichMediaItem {
  /** Absent only where the layout declares `requiresItemImage: false` (a text-only table or a media card). */
  image?: string
  title?: string
  alt?: string
  description?: string
  meta?: string[]
  badge?: string
  source?: { label?: string; url: string }
  label?: string
  specs?: RichMediaSpec[]
  points?: RichMediaPoint[]
  /** Playable video reference. Set only on `video` layout items, which own the key. */
  video?: string
  /** Playable audio reference. Set only on `audio` layout items, which own the key. */
  audio?: string
}

export interface RichMediaBlock {
  version: 1 | 2
  layout: RichMediaLayout
  ratio?: RichMediaRatio
  divider?: boolean
  /** One-based position of the emphasized sequence item. */
  focus?: number
  title?: string
  items: RichMediaItem[]
}

function hasUnsafeUrlCharacters(value: string): boolean {
  for (let index = 0; index < value.length; index++) {
    const code = value.charCodeAt(index)
    // Space (32) is admitted for the same reason as in `attachSurface.ts`: the asset service builds
    // a key from the file's own workspace path, so a spaced reference is what it actually issues
    // (measured 2026-12-10 — raw and `%20` both return 200). Refusing it made the card fall back to
    // raw JSON. C0 controls, DEL and backslash stay refused; backslash is also rejected again after
    // decoding below, because a Windows separator has no canonical meaning in a URL.
    if (code < 32 || code === 127 || code === 92) return true
  }
  return false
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

function oneOf<T extends string>(value: unknown, choices: readonly T[]): value is T {
  return choices.some((choice) => choice === value)
}

function onlyKeys(value: Record<string, unknown>, allowed: readonly string[]): boolean {
  return Object.keys(value).every((key) => allowed.includes(key))
}

function boundedList(value: unknown, min = 1, max = MAX_ITEMS): value is unknown[] {
  return Array.isArray(value) && value.length >= min && value.length <= max
}

function isHttpUrl(value: string): boolean {
  if (!/^https?:\/\//i.test(value)) return false
  try {
    const parsed = new URL(value)
    return Boolean(parsed.hostname) && !parsed.username && !parsed.password
  } catch {
    return false
  }
}

/** What a reference is for. Each kind admits a different set of sources. */
type UrlKind = 'image' | 'media' | 'link'

// `assets://runtime/{kind}/{id}` is the only namespace that encodes what an asset *is*, so it is the
// only one that can disagree with the item it is used for. Every other namespace (`attachments/`,
// `assets/`, or a project namespace such as `nte-roster/`) is just a key under the files root: the
// backend turns `assets://<key>` into `/files/<key>` without reading a type out of it, so pinning
// those to a fixed allowlist only rejected refs the host could serve perfectly well.
const RUNTIME_ASSET_URI = /^assets:\/\/runtime\/([^/]+)\/(.+)$/
const NAMESPACED_ASSET_URI = /^assets:\/\/[^/]+\/.+$/

/** True when an `assets://` ref names an asset the item's kind is allowed to use. */
function assetUriMatchesKind(value: string, kind: UrlKind, playable?: 'video' | 'audio'): boolean {
  const runtime = RUNTIME_ASSET_URI.exec(value)
  if (!runtime) return NAMESPACED_ASSET_URI.test(value)
  const runtimeKind = runtime[1]
  return kind === 'image' ? runtimeKind === 'image' : runtimeKind === (playable ?? 'video')
}

function safeUrl(value: unknown, kind: UrlKind, playable?: 'video' | 'audio'): value is string {
  if (typeof value !== 'string' || !value || value.length > URL_LIMIT || hasUnsafeUrlCharacters(value)) return false
  if (isHttpUrl(value)) return true
  // A source link is a page the Owner may open, so it must be a real http(s) URL.
  if (kind === 'link') return false
  // A managed reference is only usable if the host can serve it: a `/files/` or `/api/v1/` path, or
  // an `assets://` ref in the namespace that matches what the item is.
  const isManagedPath = /^\/(?:files\/|api\/v1\/)/.test(value)
  const isAssetUri = /^assets:\/\//i.test(value) && assetUriMatchesKind(value, kind, playable)
  if (!isManagedPath && !isAssetUri) return false
  try {
    const path = decodeURIComponent(value.split(/[?#]/, 1)[0])
    return !path.split('/').some((segment) => segment === '.' || segment === '..') && !path.includes('\\')
  } catch {
    return false
  }
}

function parseItem(value: unknown, requiresImage: boolean): RichMediaItem | null {
  if (!record(value)) return null
  // A layout that declares no image still validates one when it is present: an unusable ref is
  // never forwarded just because the picture was optional.
  if ((requiresImage || value.image !== undefined) && !safeUrl(value.image, 'image')) return null
  const limits = RICH_MEDIA_ITEM_FIELD_LIMITS
  if (!optionalText(value.title, limits.title) || !optionalText(value.alt, limits.alt)
    || !optionalText(value.description, limits.description) || !optionalText(value.badge, limits.badge)) return null
  const meta = RICH_MEDIA_META_LIMITS
  if (value.meta !== undefined && (!Array.isArray(value.meta) || value.meta.length > meta.maxEntries
    || !value.meta.every((item) => typeof item === 'string' && item.length <= meta.maxLength))) return null
  if (value.source !== undefined && (!record(value.source) || !safeUrl(value.source.url, 'link')
    || !optionalText(value.source.label, limits.sourceLabel))) return null

  // Copy known fields only: CSS, HTML, handlers and prototype fields never reach a renderer.
  const item: RichMediaItem = {}
  if (typeof value.image === 'string') item.image = value.image
  for (const key of ['title', 'alt', 'description', 'badge'] as const) {
    if (typeof value[key] === 'string') item[key] = value[key]
  }
  if (Array.isArray(value.meta)) item.meta = [...value.meta] as string[]
  if (record(value.source)) {
    item.source = { url: value.source.url as string }
    if (typeof value.source.label === 'string') item.source.label = value.source.label
  }
  return item
}

function parseSpecs(value: unknown): RichMediaSpec[] | null {
  const limits = RICH_MEDIA_SPEC_LIMITS
  if (!boundedList(value, 1, limits.maxRows)) return null
  const specs: RichMediaSpec[] = []
  for (const row of value) {
    if (!record(row) || !onlyKeys(row, ['k', 'v', 'accent'])
      || !nonblank(row.k, limits.kMaxLength) || !nonblank(row.v, limits.vMaxLength)
      || (row.accent !== undefined && typeof row.accent !== 'boolean')) return null
    specs.push(row.accent === undefined ? { k: row.k, v: row.v } : { k: row.k, v: row.v, accent: row.accent })
  }
  return specs
}

function coordinate(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1
}

function parsePoints(value: unknown): RichMediaPoint[] | null {
  const limits = RICH_MEDIA_POINT_LIMITS
  if (!boundedList(value, 1, limits.maxPoints)) return null
  const points: RichMediaPoint[] = []
  const numbers = new Set<number>()
  for (const point of value) {
    if (!record(point) || !onlyKeys(point, ['x', 'y', 'n', 'text']) || !coordinate(point.x) || !coordinate(point.y)
      || !nonblank(point.text, limits.textMaxLength)) return null
    const n = point.n === undefined ? points.length + 1 : point.n
    if (typeof n !== 'number' || !Number.isInteger(n) || n < limits.nMin || n > limits.nMax || numbers.has(n)) return null
    numbers.add(n)
    points.push({ x: point.x, y: point.y, n, text: point.text })
  }
  return points
}

function parseV2Item(value: unknown, layout: RichMediaLayout): RichMediaItem | null {
  if (!record(value) || !onlyKeys(value, RICH_MEDIA_LAYOUT_ITEM_KEYS[layout])
    || (record(value.source) && !onlyKeys(value.source, RICH_MEDIA_SOURCE_KEYS))) return null
  const item = parseItem(value, RICH_MEDIA_LAYOUT_DECLARATIONS[layout].requiresItemImage)
  if (!item) return null
  const declaration = RICH_MEDIA_LAYOUT_DECLARATIONS[layout]
  if (declaration.requiresItemTitle && !nonblank(item.title, RICH_MEDIA_ITEM_FIELD_LIMITS.title)) return null
  switch (declaration.requiredItemField) {
    case 'label':
      if (!nonblank(value.label, RICH_MEDIA_ITEM_FIELD_LIMITS.label)) return null
      item.label = value.label
      break
    case 'specs': {
      const specs = parseSpecs(value.specs)
      if (!specs) return null
      item.specs = specs
      break
    }
    case 'points': {
      const points = parsePoints(value.points)
      if (!points) return null
      item.points = points
      break
    }
    case 'video':
      // A media field is the item's content, so it is validated like an image reference rather than
      // copied as text: an unusable ref would render a card that silently plays nothing.
      if (!safeUrl(value.video, 'media', 'video')) return null
      item.video = value.video
      break
    case 'audio':
      if (!safeUrl(value.audio, 'media', 'audio')) return null
      item.audio = value.audio
      break
    case null:
      break
  }
  return item
}

/** Parse the declared wire version without display compatibility (e.g. for Board evidence). */
export function parseRichMediaBlock(code: string): RichMediaBlock | null {
  return parseBlock(code, false)
}

/** Repair only a version marker on otherwise valid comparisons; do not change persisted text. */
export function parseRichMediaForDisplay(code: string): RichMediaBlock | null {
  return parseBlock(code, true)
}

/** Invalid or incomplete blocks stay inspectable as text; never infer a visual role. */
function parseBlock(code: string, repairCompareVersion: boolean): RichMediaBlock | null {
  // JS string length is a cheap first bound before allocating a UTF-8 buffer.
  if (!code || code.length > MAX_RICH_MEDIA_BYTES || new TextEncoder().encode(code).byteLength > MAX_RICH_MEDIA_BYTES) return null
  let value: unknown
  try {
    value = JSON.parse(code)
  } catch {
    return null
  }
  if (!record(value)) return null
  const { version: declaredVersion, layout, title, items } = value
  if ((declaredVersion !== 1 && declaredVersion !== 2) || !oneOf(layout, RICH_MEDIA_LAYOUTS)
    || !optionalText(title, RICH_MEDIA_BLOCK_TITLE_MAX_LENGTH) || !boundedList(items)) return null
  const version = repairCompareVersion && declaredVersion === 1 && layout === 'compare' ? 2 : declaredVersion
  const declaration = RICH_MEDIA_LAYOUT_DECLARATIONS[layout]
  if (version < declaration.introducedInVersion) return null
  if (items.length < declaration.minItems || items.length > declaration.maxItems) return null

  const block: RichMediaBlock = { version, layout, items: [] }
  if (title !== undefined) block.title = title
  if (version === 2) {
    if (!onlyKeys(value, RICH_MEDIA_V2_BLOCK_KEYS)) return null
    if (value.ratio !== undefined) {
      if (!declaration.allowsRatio || !oneOf(value.ratio, RICH_MEDIA_RATIOS)) return null
      block.ratio = value.ratio
    }
    if (value.focus !== undefined) {
      if (!declaration.allowsFocus || typeof value.focus !== 'number' || !Number.isInteger(value.focus)
        || value.focus < 1 || value.focus > items.length) return null
      block.focus = value.focus
    }
    if (declaration.allowsDivider) {
      if (value.divider !== undefined && typeof value.divider !== 'boolean') return null
      block.divider = value.divider ?? declaration.dividerDefault
    } else if (value.divider !== undefined) return null
  }
  for (const entry of items) {
    const item = version === 1 ? parseItem(entry, true) : parseV2Item(entry, layout)
    if (!item) return null
    block.items.push(item)
  }
  return block
}
