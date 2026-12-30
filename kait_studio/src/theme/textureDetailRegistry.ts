import { TEXTURE_VALUES, type TextureMode } from './themeContract'

export const TEXTURE_DETAIL_CONTRACT_IDS = ['none', 'glass', 'paper', 'cupertino'] as const
export type TextureDetailContractId = (typeof TEXTURE_DETAIL_CONTRACT_IDS)[number]

export const TEXTURE_DETAIL_RENDERER_IDS = ['none', 'glass', 'paper', 'cupertino'] as const
export type TextureDetailRendererId = (typeof TEXTURE_DETAIL_RENDERER_IDS)[number]

export interface TextureDetailContractDefinition {
  id: TextureDetailContractId
  rendererId: TextureDetailRendererId
  supportsDetailControls: boolean
}

export const TEXTURE_DETAIL_CONTRACTS: Readonly<
  Record<TextureDetailContractId, TextureDetailContractDefinition>
> = Object.freeze({
  none: Object.freeze({
    id: 'none',
    rendererId: 'none',
    supportsDetailControls: false,
  }),
  glass: Object.freeze({
    id: 'glass',
    rendererId: 'glass',
    supportsDetailControls: true,
  }),
  paper: Object.freeze({
    id: 'paper',
    rendererId: 'paper',
    supportsDetailControls: true,
  }),
  cupertino: Object.freeze({
    id: 'cupertino',
    rendererId: 'cupertino',
    supportsDetailControls: true,
  }),
})

export const TEXTURE_DETAIL_CONTRACT_BY_TEXTURE: Readonly<Record<TextureMode, TextureDetailContractId>> = Object.freeze({
  glass: 'glass',
  clean: 'none',
  cupertino: 'cupertino',
  paper: 'paper',
})

export interface TextureDetailRegistryEntry {
  texture: TextureMode
  contractId: TextureDetailContractId
  rendererId: TextureDetailRendererId
  supportsDetailControls: boolean
}

const textureDetailRegistry = TEXTURE_VALUES.map<TextureDetailRegistryEntry>((texture) => {
  const contractId = TEXTURE_DETAIL_CONTRACT_BY_TEXTURE[texture]
  const contract = TEXTURE_DETAIL_CONTRACTS[contractId]

  return {
    texture,
    contractId,
    rendererId: contract.rendererId,
    supportsDetailControls: contract.supportsDetailControls,
  }
})

export const TEXTURE_DETAIL_REGISTRY: readonly TextureDetailRegistryEntry[] = Object.freeze(textureDetailRegistry)

export function getTextureDetailContract(texture: TextureMode): TextureDetailContractDefinition {
  return TEXTURE_DETAIL_CONTRACTS[TEXTURE_DETAIL_CONTRACT_BY_TEXTURE[texture]]
}

export function hasTextureDetailContract(texture: TextureMode): boolean {
  return getTextureDetailContract(texture).supportsDetailControls
}
