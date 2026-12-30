import type { TextureMode } from './themeContract'
import { getTextureDetailContract, type TextureDetailContractId } from './textureDetailRegistry'
import {
  applyGlassTextureSettingsToRoot,
  clearGlassTextureSettingsFromRoot,
  readInitialGlassTextureSettings,
} from './glassTextureContract'
import {
  applyPaperTextureSettingsToRoot,
  clearPaperTextureSettingsFromRoot,
  readInitialPaperTextureSettings,
} from './paperTextureContract'
import {
  applyCupertinoTextureSettingsToRoot,
  clearCupertinoTextureSettingsFromRoot,
  readInitialCupertinoTextureSettings,
} from './cupertinoTextureContract'

interface TextureDetailRuntimeHandler {
  apply: (root: HTMLElement) => void
  clear: (root: HTMLElement) => void
}

const TEXTURE_DETAIL_RUNTIME_HANDLERS: Readonly<Record<TextureDetailContractId, TextureDetailRuntimeHandler>> = Object.freeze({
  none: {
    apply: () => undefined,
    clear: () => undefined,
  },
  glass: {
    apply: (root) => applyGlassTextureSettingsToRoot(root, readInitialGlassTextureSettings()),
    clear: clearGlassTextureSettingsFromRoot,
  },
  paper: {
    apply: (root) => applyPaperTextureSettingsToRoot(root, readInitialPaperTextureSettings()),
    clear: clearPaperTextureSettingsFromRoot,
  },
  cupertino: {
    apply: (root) => applyCupertinoTextureSettingsToRoot(root, readInitialCupertinoTextureSettings()),
    clear: clearCupertinoTextureSettingsFromRoot,
  },
})

export function clearAllTextureDetailContractsFromRoot(root: HTMLElement): void {
  Object.values(TEXTURE_DETAIL_RUNTIME_HANDLERS).forEach((handler) => {
    handler.clear(root)
  })
}

export function applyTextureDetailContractToRoot(root: HTMLElement, texture: TextureMode): void {
  clearAllTextureDetailContractsFromRoot(root)
  const contract = getTextureDetailContract(texture)
  TEXTURE_DETAIL_RUNTIME_HANDLERS[contract.id].apply(root)
}
