import type { CSSProperties } from 'react'
import type { TranslationKey } from '../locales'
import { FONT_STACKS, FONT_VALUES, type FontMode } from './themeContract'

export interface FontCatalogItem {
  id: FontMode
  titleKey: TranslationKey
  descriptionKey: TranslationKey
  previewLabel: string
  previewText: string
  previewStyle: CSSProperties
}

interface FontVisualSpec {
  previewLabel: string
  previewText: string
}

const FONT_VISUAL_SPECS: Readonly<Record<FontMode, FontVisualSpec>> = Object.freeze({
  inter: {
    previewLabel: 'IN',
    previewText: 'Inter Aa 123',
  },
  pretendard: {
    previewLabel: 'PD',
    previewText: 'Pretendard 가나다라마바사',
  },
  noto: {
    previewLabel: 'NT',
    previewText: 'Noto Sans KR 가나다라마바사',
  },
  system: {
    previewLabel: 'SY',
    previewText: 'System UI 가나다라마바사',
  },
  humanistSerif: {
    previewLabel: 'HS',
    previewText: 'Humanist Serif Aa 123',
  },
  aegeanSans: {
    previewLabel: 'AE',
    previewText: 'Aegean Sans Αβγ 123',
  },
})

type FontKeySuffix = 'Title' | 'Description'

const buildFontTranslationKey = (fontId: FontMode, suffix: FontKeySuffix): TranslationKey => {
  return `userSettings.appearance.font.${fontId}${suffix}` as TranslationKey
}

const fontCatalog = FONT_VALUES.map<FontCatalogItem>((id) => {
  const visualSpec = FONT_VISUAL_SPECS[id]
  return {
    id,
    titleKey: buildFontTranslationKey(id, 'Title'),
    descriptionKey: buildFontTranslationKey(id, 'Description'),
    previewLabel: visualSpec.previewLabel,
    previewText: visualSpec.previewText,
    previewStyle: {
      fontFamily: FONT_STACKS[id],
    },
  }
})

export const FONT_CATALOG: readonly FontCatalogItem[] = Object.freeze(fontCatalog)
