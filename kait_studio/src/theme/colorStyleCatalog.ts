import type { TranslationKey } from '../locales'
import type { ThemeMode } from './themeContract'
import { COLOR_STYLE_VALUES, type ColorStyleMode } from './colorStyleContract'

export interface ColorStyleCatalogItem {
  id: ColorStyleMode
  titleKey: TranslationKey
  descriptionKey: TranslationKey
  previewClass: string
  previewLabel: string
  themes: readonly ThemeMode[]
}

const COLOR_STYLE_PREVIEWS: Readonly<Record<ColorStyleMode, Pick<ColorStyleCatalogItem, 'previewClass' | 'previewLabel' | 'themes'>>> = Object.freeze({
  void: {
    previewClass: 'bg-gradient-to-br from-[#111014] via-[#17161b] to-[#242128] border-[#5a5360] text-[#f0edf2] shadow-[0_14px_30px_rgba(0,0,0,0.30)]',
    previewLabel: 'VD',
    themes: ['dark'],
  },
  classic: {
    previewClass: 'bg-gradient-to-br from-[#0c0e11] via-[#171b20] to-[#262c34] border-[#434b56] text-[#d9dde3] shadow-[0_14px_28px_rgba(8,10,14,0.24)]',
    previewLabel: 'CL',
    themes: ['dark'],
  },
  obsidianOpal: {
    previewClass: 'bg-gradient-to-br from-[#07090b] via-[#10151a] to-[#1a2228] border-[#58646b] text-[#f3efe6] shadow-[0_14px_30px_rgba(0,0,0,0.30)]',
    previewLabel: 'OP',
    themes: ['dark'],
  },
  midnight: {
    previewClass: 'bg-gradient-to-br from-[#101726] via-[#17243a] to-[#223451] border-[#536783] text-[#dbe8f7] shadow-[0_14px_30px_rgba(2,6,23,0.28)]',
    previewLabel: 'MN',
    themes: ['dark'],
  },
  aurora: {
    previewClass: 'bg-gradient-to-br from-[#0d121f] via-[#142434] to-[#223044] border-[#526f7c] text-[#e3f3f2] shadow-[0_14px_30px_rgba(2,8,23,0.28)]',
    previewLabel: 'AR',
    themes: ['dark'],
  },
  ember: {
    previewClass: 'bg-gradient-to-br from-[#18110e] via-[#2a1f1a] to-[#46362f] border-[#705f53] text-[#f0ded2] shadow-[0_14px_30px_rgba(55,39,31,0.24)]',
    previewLabel: 'EM',
    themes: ['dark'],
  },
  burgundy: {
    previewClass: 'bg-gradient-to-br from-[#180c11] via-[#2b1722] to-[#4a2638] border-[#775463] text-[#f2dde6] shadow-[0_14px_30px_rgba(55,24,37,0.24)]',
    previewLabel: 'BG',
    themes: ['dark'],
  },
  moss: {
    previewClass: 'bg-gradient-to-br from-[#0b1713] via-[#173028] to-[#2b4c42] border-[#58796d] text-[#dceee8] shadow-[0_14px_30px_rgba(19,54,44,0.22)]',
    previewLabel: 'DE',
    themes: ['dark'],
  },
  stormPetrol: {
    previewClass: 'bg-gradient-to-br from-[#0b1519] via-[#14252b] to-[#24383f] border-[#527078] text-[#dcecee] shadow-[0_14px_30px_rgba(8,28,34,0.24)]',
    previewLabel: 'SP',
    themes: ['dark'],
  },
  amethystAsh: {
    previewClass: 'bg-gradient-to-br from-[#151017] via-[#211926] to-[#33263a] border-[#65536c] text-[#efe4f0] shadow-[0_14px_30px_rgba(30,18,34,0.25)]',
    previewLabel: 'AA',
    themes: ['dark'],
  },
  eclipse: {
    previewClass: 'bg-gradient-to-br from-[#030506] via-[#0D1014] to-[#272F37] border-[#3C454E] text-[#EFEBE1] shadow-[0_14px_30px_rgba(0,0,0,0.55)]',
    previewLabel: 'EC',
    themes: ['dark'],
  },
  neonSakura: {
    previewClass: 'bg-gradient-to-br from-[#050405] via-[#120E12] to-[#332B32] border-[#4A4049] text-[#F1E8F0] shadow-[0_14px_30px_rgba(10,4,12,0.55)]',
    previewLabel: 'NS',
    themes: ['dark'],
  },
  copperPatina: {
    previewClass: 'bg-gradient-to-br from-[#060403] via-[#130f0b] to-[#342c25] border-[#4c423a] text-[#f1eae1] shadow-[0_14px_30px_rgba(0,0,0,0.55)]',
    previewLabel: 'CP',
    themes: ['dark'],
  },
  roseNoir: {
    previewClass: 'bg-gradient-to-br from-[#060404] via-[#140E0E] to-[#362A29] border-[#4E403E] text-[#F5E8E6] shadow-[0_14px_30px_rgba(8,4,5,0.55)]',
    previewLabel: 'RN',
    themes: ['dark'],
  },
  pureBlack: {
    previewClass: 'bg-gradient-to-br from-[#000000] via-[#0a0a0a] to-[#1c1c1c] border-[#4a4a4a] text-[#f5f5f5] shadow-[0_14px_30px_rgba(0,0,0,0.55)]',
    previewLabel: 'BK',
    themes: ['dark'],
  },
  daylight: {
    previewClass: 'bg-gradient-to-br from-[#fbfaf7] via-[#f3f0ea] to-[#e8e3da] border-[#d3cabd] text-[#34302b] shadow-[0_12px_24px_rgba(45,39,32,0.08)]',
    previewLabel: 'DL',
    themes: ['light'],
  },
  pearlGraphite: {
    previewClass: 'bg-gradient-to-br from-[#fafbfe] via-[#edf0f5] to-[#dfe3eb] border-[#bfc7d2] text-[#282f3a] shadow-[0_12px_24px_rgba(48,55,68,0.08)]',
    previewLabel: 'PG',
    themes: ['light'],
  },
  porcelainMint: {
    previewClass: 'bg-gradient-to-br from-[#f5fbf9] via-[#e6f1ed] to-[#d0e1db] border-[#aec5bd] text-[#243b35] shadow-[0_12px_24px_rgba(61,91,82,0.08)]',
    previewLabel: 'PM',
    themes: ['light'],
  },
  boneClay: {
    previewClass: 'bg-gradient-to-br from-[#fbf6eb] via-[#eee2d1] to-[#d8c2aa] border-[#c3aa91] text-[#3e3128] shadow-[0_12px_24px_rgba(94,72,52,0.09)]',
    previewLabel: 'BC',
    themes: ['light'],
  },
  ricePaper: {
    previewClass: 'bg-gradient-to-br from-[#fbf8ef] via-[#f0eadc] to-[#ded2bd] border-[#c7bda9] text-[#3c352a] shadow-[0_12px_24px_rgba(83,74,58,0.08)]',
    previewLabel: 'RP',
    themes: ['light'],
  },
  frost: {
    previewClass: 'bg-gradient-to-br from-[#f7faff] via-[#eef4fb] to-[#dae5f1] border-[#c4d1df] text-[#24324a] shadow-[0_12px_24px_rgba(65,83,110,0.10)]',
    previewLabel: 'FR',
    themes: ['light'],
  },
  burgundyLight: {
    previewClass: 'bg-gradient-to-br from-[#fffaf8] via-[#f4eceb] to-[#e2cfd2] border-[#c8adb5] text-[#4f343d] shadow-[0_12px_24px_rgba(98,65,77,0.09)]',
    previewLabel: 'BP',
    themes: ['light'],
  },
  fibonacci: {
    previewClass: 'bg-gradient-to-br from-[#fffafd] via-[#f9eef4] to-[#efd6e2] border-[#d9b8ca] text-[#4a2b39] shadow-[0_12px_24px_rgba(150,74,108,0.09)]',
    previewLabel: 'FB',
    themes: ['light'],
  },
  linen: {
    previewClass: 'bg-gradient-to-br from-[#fbf7ef] via-[#efe7da] to-[#d7c7b5] border-[#c3b09b] text-[#44352a] shadow-[0_12px_24px_rgba(93,75,55,0.10)]',
    previewLabel: 'LN',
    themes: ['light'],
  },
  sage: {
    previewClass: 'bg-gradient-to-br from-[#f3f5ef] via-[#e3e9dd] to-[#cbd6c9] border-[#aebdae] text-[#2f3d33] shadow-[0_12px_24px_rgba(77,97,84,0.10)]',
    previewLabel: 'SG',
    themes: ['light'],
  },
  lavenderHaze: {
    previewClass: 'bg-gradient-to-br from-[#FDFCFF] via-[#EEECF9] to-[#CAC4DE] border-[#B6B0CC] text-[#221F2A] shadow-[0_12px_24px_rgba(46,40,66,0.16)]',
    previewLabel: 'LH',
    themes: ['light'],
  },
  peachSorbet: {
    previewClass: 'bg-gradient-to-br from-[#FFFBF8] via-[#FAEAE2] to-[#DEC2B3] border-[#CAAD9E] text-[#2E1C14] shadow-[0_12px_24px_rgba(150,84,52,0.14)]',
    previewLabel: 'PS',
    themes: ['light'],
  },
  citrusYuzu: {
    previewClass: 'bg-gradient-to-br from-[#FCFDF7] via-[#EEEFE0] to-[#CACBAF] border-[#B5B79A] text-[#222218] shadow-[0_12px_24px_rgba(74,82,45,0.16)]',
    previewLabel: 'CY',
    themes: ['light'],
  },
  ceruleanSky: {
    previewClass: 'bg-gradient-to-br from-[#F8FDFF] via-[#E2F0FA] to-[#B2CDDE] border-[#9CB9CA] text-[#172329] shadow-[0_12px_24px_rgba(60,96,124,0.20)]',
    previewLabel: 'CS',
    themes: ['light'],
  },
  pureWhite: {
    previewClass: 'bg-gradient-to-br from-[#ffffff] via-[#fafafa] to-[#ececec] border-[#cfcfcf] text-[#1a1a1a] shadow-[0_12px_24px_rgba(0,0,0,0.08)]',
    previewLabel: 'WH',
    themes: ['light'],
  },
})

type ColorStyleKeySuffix = 'Title' | 'Description'

const buildColorStyleTranslationKey = (colorStyleId: ColorStyleMode, suffix: ColorStyleKeySuffix): TranslationKey => {
  return `userSettings.appearance.colorStyle.${colorStyleId}${suffix}` as TranslationKey
}

const colorStyleCatalog = COLOR_STYLE_VALUES.map<ColorStyleCatalogItem>((id) => ({
  id,
  titleKey: buildColorStyleTranslationKey(id, 'Title'),
  descriptionKey: buildColorStyleTranslationKey(id, 'Description'),
  previewClass: COLOR_STYLE_PREVIEWS[id].previewClass,
  previewLabel: COLOR_STYLE_PREVIEWS[id].previewLabel,
  themes: COLOR_STYLE_PREVIEWS[id].themes,
}))

export const COLOR_STYLE_CATALOG: readonly ColorStyleCatalogItem[] = Object.freeze(colorStyleCatalog)

const COLOR_STYLE_CATALOG_BY_THEME: Readonly<Record<ThemeMode, readonly ColorStyleCatalogItem[]>> = Object.freeze({
  dark: Object.freeze(COLOR_STYLE_CATALOG.filter((option) => option.themes.includes('dark'))),
  light: Object.freeze(COLOR_STYLE_CATALOG.filter((option) => option.themes.includes('light'))),
})

export function getColorStyleCatalogForTheme(theme: ThemeMode): readonly ColorStyleCatalogItem[] {
  return COLOR_STYLE_CATALOG_BY_THEME[theme]
}
