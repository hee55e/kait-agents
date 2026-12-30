import type { TranslationKey } from '../locales'
import { EFFECT_VALUES, type EffectMode } from './themeContract'

export interface EffectCatalogItem {
  id: EffectMode
  titleKey: TranslationKey
  descriptionKey: TranslationKey
  previewClass: string
  previewLabel: string
}

interface EffectVisualSpec {
  previewClass: string
  previewLabel: string
}

const EFFECT_VISUAL_SPECS: Readonly<Record<EffectMode, EffectVisualSpec>> = Object.freeze({
  none: {
    previewClass: 'border-ide-border/70 bg-ide-bg/70 text-ide-muted shadow-none',
    previewLabel: 'NO',
  },
  neobrutalism: {
    previewClass: 'border-2 border-ide-text bg-ide-bg text-ide-text shadow-[4px_4px_0_0_var(--text-primary)]',
    previewLabel: 'NB',
  },
  clay: {
    previewClass: 'border-transparent bg-ide-bg-secondary text-ide-text shadow-[8px_8px_16px_rgba(0,0,0,0.18),-6px_-6px_14px_rgba(255,255,255,0.08)]',
    previewLabel: 'CL',
  },
  blueprint: {
    previewClass: 'border-sky-400/60 bg-sky-950/50 text-sky-100 shadow-[3px_3px_0_0_rgba(125,211,252,0.38)]',
    previewLabel: 'BP',
  },
  spatial: {
    previewClass: 'border-ide-accent/35 bg-ide-accent/10 text-ide-accent shadow-[0_0_24px_rgba(59,130,246,0.34)]',
    previewLabel: 'SP',
  },
})

type EffectKeySuffix = 'Title' | 'Description'

const buildEffectTranslationKey = (effectId: EffectMode, suffix: EffectKeySuffix): TranslationKey => {
  return `userSettings.appearance.effect.${effectId}${suffix}` as TranslationKey
}

const effectCatalog = EFFECT_VALUES.map<EffectCatalogItem>((id) => {
  const visualSpec = EFFECT_VISUAL_SPECS[id]
  return {
    id,
    titleKey: buildEffectTranslationKey(id, 'Title'),
    descriptionKey: buildEffectTranslationKey(id, 'Description'),
    previewClass: visualSpec.previewClass,
    previewLabel: visualSpec.previewLabel,
  }
})

export const EFFECT_CATALOG: readonly EffectCatalogItem[] = Object.freeze(effectCatalog)
