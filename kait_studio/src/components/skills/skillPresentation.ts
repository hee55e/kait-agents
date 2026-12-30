import { translate, useLocaleStore, type TranslationKey } from '../../locales'
import type { AvailableSkillCatalogItem } from '../../resources/skillDiscoveryResource'

export interface SkillSourceVisual {
  label: string
  chipClass: string
  dotClass: string
  rowClass: string
}

const NEUTRAL_SOURCE_CHIP = 'bg-ide-panel/80 text-ide-muted ring-ide-border/60'
const NEUTRAL_SOURCE_DOT = 'bg-ide-muted/70'
const ENABLED_ROW_TINT = 'bg-[color:var(--status-success-surface)]/22'

const SOURCE_VISUALS: Record<string, Omit<SkillSourceVisual, 'label'> & { label: TranslationKey }> = {
  system: {
    label: 'skills.source.system',
    chipClass: NEUTRAL_SOURCE_CHIP,
    dotClass: NEUTRAL_SOURCE_DOT,
    rowClass: ENABLED_ROW_TINT,
  },
  user: {
    label: 'skills.source.user',
    chipClass: NEUTRAL_SOURCE_CHIP,
    dotClass: NEUTRAL_SOURCE_DOT,
    rowClass: ENABLED_ROW_TINT,
  },
  project: {
    label: 'skills.source.project',
    chipClass: NEUTRAL_SOURCE_CHIP,
    dotClass: NEUTRAL_SOURCE_DOT,
    rowClass: ENABLED_ROW_TINT,
  },
  mcp: {
    label: 'skills.source.mcp',
    chipClass: NEUTRAL_SOURCE_CHIP,
    dotClass: NEUTRAL_SOURCE_DOT,
    rowClass: ENABLED_ROW_TINT,
  },
  managed: {
    label: 'skills.source.managed',
    chipClass: NEUTRAL_SOURCE_CHIP,
    dotClass: NEUTRAL_SOURCE_DOT,
    rowClass: ENABLED_ROW_TINT,
  },
}

const DEFAULT_SOURCE_VISUAL: Omit<SkillSourceVisual, 'label'> & { label: TranslationKey } = {
  label: 'skills.source.fallback',
  chipClass: NEUTRAL_SOURCE_CHIP,
  dotClass: NEUTRAL_SOURCE_DOT,
  rowClass: ENABLED_ROW_TINT,
}

export function getSkillSourceVisual(source: unknown): SkillSourceVisual {
  const key = String(source || '').trim().toLowerCase()
  const visual = SOURCE_VISUALS[key] || DEFAULT_SOURCE_VISUAL
  return {
    ...visual,
    label: SOURCE_VISUALS[key] || !key || key === 'skill'
      ? translate(visual.label, useLocaleStore.getState().locale)
      : key.replace(/[-_]/g, ' '),
  }
}

export function getSkillModeLabel(mode?: string | null): string {
  const value = String(mode || 'inline').trim()
  return value ? value.toUpperCase() : 'INLINE'
}

export function getSkillArgumentLabel(skill: AvailableSkillCatalogItem): string {
  if (skill.argumentHint && skill.argumentHint.trim()) return skill.argumentHint.trim()
  if (skill.arguments && skill.arguments.length > 0) return skill.arguments.join(', ')
  return ''
}

export const UNKNOWN_SKILL_CREATOR_KEY = '__unknown_creator__'

export function getSkillCreatorLabel(skill: AvailableSkillCatalogItem): string {
  return skill.creator?.displayName || translate('skills.creator.unknown', useLocaleStore.getState().locale)
}

export function getSkillCreatorFilterKey(skill: AvailableSkillCatalogItem): string {
  return skill.creator?.key || UNKNOWN_SKILL_CREATOR_KEY
}

export function getSkillCreatorKindLabel(skill: AvailableSkillCatalogItem): string {
  const kind = String(skill.creator?.kind || 'unknown').trim().toLowerCase()
  const labels: Record<string, TranslationKey> = {
    ai: 'skills.creatorKind.ai',
    owner_user: 'skills.creatorKind.owner_user',
    system: 'skills.creatorKind.system',
    external: 'skills.creatorKind.external',
    unknown: 'skills.creatorKind.unknown',
  }
  return labels[kind] ? translate(labels[kind], useLocaleStore.getState().locale) : kind.replace(/[-_]/g, ' ')
}


export function getSkillCategoryLabel(category?: string | null): string {
  const value = String(category || 'uncategorized').trim()
  return value || 'uncategorized'
}

/**
 * skill_browser.css의 --sk-hue 팔레트와 동기.
 * 리터럴 배열이어야 한다 — 템플릿 리터럴로 조립하면 Tailwind가
 * @layer components의 해당 룰을 퍼지한다.
 */
const SKILL_HUE_CLASSES = [
  'sk-hue-0',
  'sk-hue-1',
  'sk-hue-2',
  'sk-hue-3',
  'sk-hue-4',
  'sk-hue-5',
  'sk-hue-6',
  'sk-hue-7',
] as const

/**
 * 카테고리 → 결정적 휴 클래스 (`sk-hue-N`).
 * 카테고리 루트("design.frontend" → "design")를 해시해 고정 팔레트에 매핑하므로
 * 같은 계열 카테고리는 세션·정렬과 무관하게 항상 같은 색을 가진다.
 */
export function getSkillCategoryHueClass(category?: string | null): string {
  const root = getSkillCategoryLabel(category).split('.')[0].toLowerCase()
  let hash = 0
  for (let i = 0; i < root.length; i++) {
    hash = (hash * 31 + root.charCodeAt(i)) | 0
  }
  return SKILL_HUE_CLASSES[Math.abs(hash) % SKILL_HUE_CLASSES.length]
}

export function getSkillSearchText(skill: AvailableSkillCatalogItem): string {
  return [
    skill.name,
    skill.displayName,
    skill.description,
    skill.category,
    skill.sourceKind,
    skill.mode,
    getSkillCreatorLabel(skill),
    skill.creator?.kind,
    skill.creationOrigin,
    ...(skill.workDomains || []),
    ...(skill.tags || []),
    getSkillArgumentLabel(skill),
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase()
}
