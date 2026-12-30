/**
 * Rich-media wire contract: a typed view over the language-neutral declaration.
 *
 * The declaration itself lives in `kait_os_main/contracts/rich_media_surface.json`, because two
 * runtimes must agree on it: this parser (TypeScript) and the system-prompt projection (Python).
 * Neither language can read the other's source, so the shape lives in a format both can read.
 *
 * This file adds no constraints of its own. It narrows the JSON into types and fails loudly at load
 * if the JSON and the declared unions disagree — a silent mismatch here is exactly how the prompt
 * and the parser drift apart.
 */
import raw from '../../kait_os_main/contracts/rich_media_surface.json'

export const RICH_MEDIA_LANGUAGE: string = raw.language
export const MAX_RICH_MEDIA_BYTES: number = raw.maxPayloadBytes
export const URL_LIMIT: number = raw.urlMaxLength
export const MAX_ITEMS: number = raw.maxItems
export const RICH_MEDIA_BLOCK_TITLE_MAX_LENGTH: number = raw.blockTitleMaxLength
export const RICH_MEDIA_ITEM_FIELD_LIMITS = raw.itemFieldLimits
export const RICH_MEDIA_META_LIMITS = raw.metaLimits
export const RICH_MEDIA_SPEC_LIMITS = raw.specLimits
export const RICH_MEDIA_POINT_LIMITS = raw.pointLimits
export const RICH_MEDIA_ITEM_KEYS: readonly string[] = raw.itemKeys
export const RICH_MEDIA_SOURCE_KEYS: readonly string[] = raw.sourceKeys
export const RICH_MEDIA_V2_BLOCK_KEYS: readonly string[] = raw.v2BlockKeys

/**
 * Layout names are declared here as a type only. A TypeScript union cannot be read from JSON, so
 * the names appear once as types; `assertContractMatchesJson` below rejects a JSON that disagrees.
 */
export type RichMediaLegacyLayout = 'list' | 'gallery' | 'figure'
export type RichMediaLayout = RichMediaLegacyLayout | 'compare' | 'sequence' | 'spec' | 'annotate' | 'video' | 'audio'
export type RichMediaRatio = '1:1' | '3:4' | '4:3' | '16:9' | '9:16' | '3:2' | '2:3'

export const RICH_MEDIA_LEGACY_LAYOUTS: readonly RichMediaLegacyLayout[] = ['list', 'gallery', 'figure']
export const RICH_MEDIA_LAYOUTS: readonly RichMediaLayout[] = [
  'list', 'gallery', 'figure', 'compare', 'sequence', 'spec', 'annotate', 'video', 'audio',
]
export const RICH_MEDIA_RATIOS: readonly RichMediaRatio[] = [
  '1:1', '3:4', '4:3', '16:9', '9:16', '3:2', '2:3',
]

export interface RichMediaLayoutDeclaration {
  readonly layout: RichMediaLayout
  /** What the layout means on screen. This is the sentence a prompt reuses. */
  readonly purpose: string
  /** Lowest block `version` that may use this layout. */
  readonly introducedInVersion: 1 | 2
  readonly minItems: number
  readonly maxItems: number
  /** Item keys beyond `RICH_MEDIA_ITEM_KEYS`. */
  readonly extraItemKeys: readonly string[]
  /** Item field that must be present and non-blank, beyond `image`. */
  readonly requiredItemField: 'label' | 'specs' | 'points' | 'video' | 'audio' | null
  /** Whether every item must carry a usable `image`. A text-only table needs none. */
  readonly requiresItemImage: boolean
  /** Whether every item must carry a non-blank `title`. */
  readonly requiresItemTitle: boolean
  /** Whether the block may set `ratio`. */
  readonly allowsRatio: boolean
  /** Whether the block may set `focus`. */
  readonly allowsFocus: boolean
  /** Whether the block may set `divider`. */
  readonly allowsDivider: boolean
  /** Value `divider` takes when the block omits it. Only read when `allowsDivider`. */
  readonly dividerDefault: boolean
}

const REQUIRED_ITEM_FIELDS = ['label', 'specs', 'points', 'video', 'audio'] as const

/** Narrow a JSON string to the item fields the parser can enforce. */
function isRequiredItemField(value: unknown): value is 'label' | 'specs' | 'points' | 'video' | 'audio' {
  return REQUIRED_ITEM_FIELDS.some((field) => field === value)
}

/** Narrow one JSON layout entry, rejecting a value the parser could not honour. */
function readDeclaration(layout: RichMediaLayout): RichMediaLayoutDeclaration {
  const entry = raw.layouts.find((candidate) => candidate.layout === layout)
  if (!entry) throw new Error(`rich_media_surface.json: layout ${layout} is not declared`)
  const { introducedInVersion, requiredItemField, requiresItemImage } = entry
  if (introducedInVersion !== 1 && introducedInVersion !== 2) {
    throw new Error(`rich_media_surface.json: ${layout} has unsupported introducedInVersion`)
  }
  if (typeof requiresItemImage !== 'boolean') {
    throw new Error(`rich_media_surface.json: ${layout} must declare requiresItemImage`)
  }
  if (requiredItemField !== null && !isRequiredItemField(requiredItemField)) {
    throw new Error(`rich_media_surface.json: ${layout} has unknown requiredItemField ${requiredItemField}`)
  }
  // `entry.layout` is a plain string in JSON, so the narrowed parameter is what carries the union.
  return { ...entry, layout, introducedInVersion, requiredItemField, requiresItemImage }
}

/** Reject a JSON that declares a layout this build does not know, or omits one it does. */
function assertContractMatchesJson(): void {
  for (const entry of raw.layouts) {
    if (!RICH_MEDIA_LAYOUTS.some((layout) => layout === entry.layout)) {
      throw new Error(`rich_media_surface.json: unknown layout ${entry.layout}`)
    }
  }
  if (raw.layouts.length !== RICH_MEDIA_LAYOUTS.length) {
    throw new Error('rich_media_surface.json: layout count does not match the declared union')
  }
  for (const ratio of raw.ratios) {
    if (!RICH_MEDIA_RATIOS.some((known) => known === ratio)) {
      throw new Error(`rich_media_surface.json: unknown ratio ${ratio}`)
    }
  }
}

assertContractMatchesJson()

/**
 * One declaration per layout. The parser reads item counts, allowed keys, required fields and the
 * ratio/focus/divider permissions from here instead of encoding them as scattered conditionals.
 *
 * Keys are spelled out rather than mapped so a layout added to the union without a JSON entry is a
 * compile error, not a silent fallback.
 */
export const RICH_MEDIA_LAYOUT_DECLARATIONS: Readonly<
  Record<RichMediaLayout, RichMediaLayoutDeclaration>
> = {
  list: readDeclaration('list'),
  gallery: readDeclaration('gallery'),
  figure: readDeclaration('figure'),
  compare: readDeclaration('compare'),
  sequence: readDeclaration('sequence'),
  spec: readDeclaration('spec'),
  annotate: readDeclaration('annotate'),
  video: readDeclaration('video'),
  audio: readDeclaration('audio'),
}

/** Item keys per layout, resolved once so parsing does not rebuild the list on every call. */
export const RICH_MEDIA_LAYOUT_ITEM_KEYS: Readonly<Record<RichMediaLayout, readonly string[]>> = {
  list: [...RICH_MEDIA_ITEM_KEYS, ...RICH_MEDIA_LAYOUT_DECLARATIONS.list.extraItemKeys],
  gallery: [...RICH_MEDIA_ITEM_KEYS, ...RICH_MEDIA_LAYOUT_DECLARATIONS.gallery.extraItemKeys],
  figure: [...RICH_MEDIA_ITEM_KEYS, ...RICH_MEDIA_LAYOUT_DECLARATIONS.figure.extraItemKeys],
  compare: [...RICH_MEDIA_ITEM_KEYS, ...RICH_MEDIA_LAYOUT_DECLARATIONS.compare.extraItemKeys],
  sequence: [...RICH_MEDIA_ITEM_KEYS, ...RICH_MEDIA_LAYOUT_DECLARATIONS.sequence.extraItemKeys],
  spec: [...RICH_MEDIA_ITEM_KEYS, ...RICH_MEDIA_LAYOUT_DECLARATIONS.spec.extraItemKeys],
  annotate: [...RICH_MEDIA_ITEM_KEYS, ...RICH_MEDIA_LAYOUT_DECLARATIONS.annotate.extraItemKeys],
  video: [...RICH_MEDIA_ITEM_KEYS, ...RICH_MEDIA_LAYOUT_DECLARATIONS.video.extraItemKeys],
  audio: [...RICH_MEDIA_ITEM_KEYS, ...RICH_MEDIA_LAYOUT_DECLARATIONS.audio.extraItemKeys],
}
