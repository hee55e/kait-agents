import type { TranslationKey } from '../locales'
import { TEXTURE_VALUES, type TextureMode } from './themeContract'

export interface TextureCatalogItem {
  id: TextureMode
  titleKey: TranslationKey
  descriptionKey: TranslationKey
  previewClass: string
  previewLabel: string
  titleClassName?: string
  descriptionClassName?: string
}

interface TextureVisualSpec {
  previewClass: string
  previewLabel: string
  titleClassName?: string
  descriptionClassName?: string
}

const TEXTURE_VISUAL_SPECS: Readonly<Record<TextureMode, TextureVisualSpec>> = Object.freeze({
  glass: {
    previewClass: 'rounded-[18px] border-white/18 bg-white/[0.10] text-white/95 shadow-[0_14px_32px_rgba(0,0,0,0.28)] backdrop-blur-xl',
    previewLabel: 'GL',
  },
  clean: {
    previewClass: 'bg-[#06070a] border-white/10 text-white',
    previewLabel: 'CL',
  },
  cupertino: {
    previewClass: 'bg-slate-100 border-slate-300 text-slate-600 rounded-2xl shadow-[0_8px_18px_rgba(15,23,42,0.12)]',
    previewLabel: 'CP',
  },
  paper: {
    previewClass: 'bg-[#f5f5f0] border-stone-400 text-stone-700',
    previewLabel: 'PP',
  },
})

type TextureKeySuffix = 'Title' | 'Description'

const buildTextureTranslationKey = (textureId: TextureMode, suffix: TextureKeySuffix): TranslationKey => {
  return `userSettings.appearance.texture.${textureId}${suffix}` as TranslationKey
}

const textureCatalog = TEXTURE_VALUES.map<TextureCatalogItem>((id) => {
  const visualSpec = TEXTURE_VISUAL_SPECS[id]
  return {
    id,
    titleKey: buildTextureTranslationKey(id, 'Title'),
    descriptionKey: buildTextureTranslationKey(id, 'Description'),
    previewClass: visualSpec.previewClass,
    previewLabel: visualSpec.previewLabel,
    titleClassName: visualSpec.titleClassName,
    descriptionClassName: visualSpec.descriptionClassName,
  }
})

export const TEXTURE_CATALOG: readonly TextureCatalogItem[] = Object.freeze(textureCatalog)
