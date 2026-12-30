import type { ComponentType } from 'react'

import type { TextureDetailRendererId } from '../../theme/textureDetailRegistry'
import GlassTextureDetailPanel from './GlassTextureDetailPanel'
import PaperTextureDetailPanel from './PaperTextureDetailPanel'
import CupertinoTextureDetailPanel from './CupertinoTextureDetailPanel'

type TextureDetailPanelComponent = ComponentType

const TEXTURE_DETAIL_RENDERERS: Readonly<Partial<Record<TextureDetailRendererId, TextureDetailPanelComponent>>> = Object.freeze({
  glass: GlassTextureDetailPanel,
  paper: PaperTextureDetailPanel,
  cupertino: CupertinoTextureDetailPanel,
})

export function getTextureDetailRenderer(rendererId: TextureDetailRendererId): TextureDetailPanelComponent | null {
  return TEXTURE_DETAIL_RENDERERS[rendererId] ?? null
}
