import {
  INTELLIGENCE_CATEGORY,
  formatIntelligenceCategoryLabel,
  normalizeIntelligenceCategoryOrUncategorized,
  parseIntelligenceCategoryPath,
} from '../../api/intelligenceTaxonomy.contract'

export type IntelligenceCategoryVisualName = 'cyan' | 'violet' | 'emerald' | 'rose' | 'amber' | 'sky'

export interface IntelligenceCategoryVisual {
  name: IntelligenceCategoryVisualName
  stripeClass: string
  chipBgClass: string
  chipBorderClass: string
  chipTextClass: string
  iconBgClass: string
  iconTextClass: string
  hoverRingClass: string
  hoverShadowClass: string
}

export interface IntelligenceCategoryPresentation {
  normalizedCategory: string
  fullLabel: string
  rootKey: string
  rootLabel: string
  familyKey: string
  familyLabel: string
  familyLeafLabel: string
  branchKey: string | null
  branchLabel: string | null
  depth: number
  visual: IntelligenceCategoryVisual
}

const CATEGORY_CARD_HOVER_RING_CLASS = 'hover:ring-1 hover:ring-[color-mix(in_oklch,var(--edge-selected)_78%,transparent)]'
const CATEGORY_CARD_HOVER_SHADOW_CLASS = ''

const CATEGORY_VISUALS: IntelligenceCategoryVisual[] = [
  {
    name: 'cyan',
    stripeClass: 'bg-cyan-400/90',
    chipBgClass: 'bg-cyan-500/12',
    chipBorderClass: 'border-cyan-500/35',
    chipTextClass: 'text-cyan-200/90',
    iconBgClass: 'bg-cyan-500/15',
    iconTextClass: 'text-cyan-200/90',
    hoverRingClass: CATEGORY_CARD_HOVER_RING_CLASS,
    hoverShadowClass: CATEGORY_CARD_HOVER_SHADOW_CLASS,
  },
  {
    name: 'violet',
    stripeClass: 'bg-violet-400/90',
    chipBgClass: 'bg-violet-500/12',
    chipBorderClass: 'border-violet-500/35',
    chipTextClass: 'text-violet-200/90',
    iconBgClass: 'bg-violet-500/15',
    iconTextClass: 'text-violet-200/90',
    hoverRingClass: CATEGORY_CARD_HOVER_RING_CLASS,
    hoverShadowClass: CATEGORY_CARD_HOVER_SHADOW_CLASS,
  },
  {
    name: 'emerald',
    stripeClass: 'bg-emerald-400/90',
    chipBgClass: 'bg-emerald-500/12',
    chipBorderClass: 'border-emerald-500/35',
    chipTextClass: 'text-emerald-200/90',
    iconBgClass: 'bg-emerald-500/15',
    iconTextClass: 'text-emerald-200/90',
    hoverRingClass: CATEGORY_CARD_HOVER_RING_CLASS,
    hoverShadowClass: CATEGORY_CARD_HOVER_SHADOW_CLASS,
  },
  {
    name: 'rose',
    stripeClass: 'bg-rose-400/90',
    chipBgClass: 'bg-rose-500/12',
    chipBorderClass: 'border-rose-500/35',
    chipTextClass: 'text-rose-200/90',
    iconBgClass: 'bg-rose-500/15',
    iconTextClass: 'text-rose-200/90',
    hoverRingClass: CATEGORY_CARD_HOVER_RING_CLASS,
    hoverShadowClass: CATEGORY_CARD_HOVER_SHADOW_CLASS,
  },
  {
    name: 'amber',
    stripeClass: 'bg-amber-400/90',
    chipBgClass: 'bg-amber-500/12',
    chipBorderClass: 'border-amber-500/35',
    chipTextClass: 'text-amber-200/90',
    iconBgClass: 'bg-amber-500/15',
    iconTextClass: 'text-amber-200/90',
    hoverRingClass: CATEGORY_CARD_HOVER_RING_CLASS,
    hoverShadowClass: CATEGORY_CARD_HOVER_SHADOW_CLASS,
  },
  {
    name: 'sky',
    stripeClass: 'bg-sky-400/90',
    chipBgClass: 'bg-sky-500/12',
    chipBorderClass: 'border-sky-500/35',
    chipTextClass: 'text-sky-200/90',
    iconBgClass: 'bg-sky-500/15',
    iconTextClass: 'text-sky-200/90',
    hoverRingClass: CATEGORY_CARD_HOVER_RING_CLASS,
    hoverShadowClass: CATEGORY_CARD_HOVER_SHADOW_CLASS,
  },
]

const hashCategoryKey = (value: string): number => (
  [...value].reduce((acc, char, idx) => acc + char.charCodeAt(0) * (idx + 17), 0)
)

export function buildIntelligenceCategoryVisual(category: string): IntelligenceCategoryVisual {
  const normalizedCategory = normalizeIntelligenceCategoryOrUncategorized(category)
  const parts = parseIntelligenceCategoryPath(normalizedCategory)
  const familyKey = parts.length <= 4
    ? (parts.join('.') || INTELLIGENCE_CATEGORY.UNCATEGORIZED)
    : parts.slice(0, 4).join('.')
  const index = hashCategoryKey(familyKey) % CATEGORY_VISUALS.length
  return CATEGORY_VISUALS[index] || CATEGORY_VISUALS[0]
}

export function buildIntelligenceCategoryPresentation(category: unknown): IntelligenceCategoryPresentation {
  const normalizedCategory = normalizeIntelligenceCategoryOrUncategorized(category)
  const parts = parseIntelligenceCategoryPath(normalizedCategory)
  const rootKey = parts[0] || INTELLIGENCE_CATEGORY.UNCATEGORIZED
  const familyParts = parts.length <= 4 ? parts : parts.slice(0, 4)
  const familyKey = familyParts.join('.') || INTELLIGENCE_CATEGORY.UNCATEGORIZED
  const familyLeaf = familyParts[familyParts.length - 1] || rootKey
  const branchParts = parts.length > 1 ? parts.slice(1) : []
  const branchKey = branchParts.length > 0 ? `${rootKey}.${branchParts.join('.')}` : null
  return {
    normalizedCategory,
    fullLabel: formatIntelligenceCategoryLabel(normalizedCategory),
    rootKey,
    rootLabel: parts.length > 0 ? formatIntelligenceCategoryLabel(rootKey) : 'Uncategorized',
    familyKey,
    familyLabel: familyParts.length > 0 ? formatIntelligenceCategoryLabel(familyKey) : 'Uncategorized',
    familyLeafLabel: familyParts.length > 0 ? formatIntelligenceCategoryLabel(familyLeaf) : 'Uncategorized',
    branchKey,
    branchLabel: branchKey ? formatIntelligenceCategoryLabel(branchKey) : null,
    depth: parts.length,
    visual: buildIntelligenceCategoryVisual(normalizedCategory),
  }
}

export type IntelligenceCategoryAffinity = 'unknown' | 'same-branch' | 'same-family' | 'same-root' | 'cross-root'

export function compareIntelligenceCategoryAffinity(
  leftCategory?: string | null,
  rightCategory?: string | null,
): IntelligenceCategoryAffinity {
  const left = leftCategory ? buildIntelligenceCategoryPresentation(leftCategory) : null
  const right = rightCategory ? buildIntelligenceCategoryPresentation(rightCategory) : null
  if (!left || !right) return 'unknown'
  if (left.normalizedCategory === INTELLIGENCE_CATEGORY.UNCATEGORIZED || right.normalizedCategory === INTELLIGENCE_CATEGORY.UNCATEGORIZED) {
    return 'unknown'
  }
  if (left.normalizedCategory === right.normalizedCategory) return 'same-branch'
  if (left.familyKey === right.familyKey) return 'same-family'
  if (left.rootKey === right.rootKey) return 'same-root'
  return 'cross-root'
}
