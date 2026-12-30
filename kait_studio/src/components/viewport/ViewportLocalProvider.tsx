import { createContext, useContext, useMemo, type ReactNode } from 'react'
import {
  deriveViewportAuthorityContract,
  type AuthorityOwnerKind,
  type SpatialMode,
  type ViewportAuthorityProfile,
} from './viewportAuthorityProfile'
import { normalizeCanvasBindMode, type CanvasBindMode } from './canvasBinding'

export interface ViewportLocalBindingValue {
  canvasNodeId?: string
  bindMode: CanvasBindMode
  aiId?: string
  aiName?: string
  isCanvasScoped: boolean
  spatialMode: SpatialMode
  authorityProfile: ViewportAuthorityProfile
  authorityOwnerKind: AuthorityOwnerKind
  semanticOwnerId?: string
}

const DEFAULT_VALUE: ViewportLocalBindingValue = {
  bindMode: 'global',
  isCanvasScoped: false,
  spatialMode: 'dock',
  authorityProfile: 'collaborative_shell',
  authorityOwnerKind: 'human_owned',
}

const ViewportLocalBindingContext = createContext<ViewportLocalBindingValue>(DEFAULT_VALUE)

export interface ViewportLocalProviderProps {
  value?: Partial<ViewportLocalBindingValue>
  canvasNodeId?: string
  bindMode?: CanvasBindMode
  aiId?: string
  aiName?: string
  isCanvasScoped?: boolean
  children: ReactNode
}

const normalizeOptionalText = (value: unknown): string | undefined => {
  if (typeof value !== 'string') return undefined
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : undefined
}

export function ViewportLocalProvider({
  value,
  canvasNodeId,
  bindMode,
  aiId,
  aiName,
  isCanvasScoped,
  children,
}: ViewportLocalProviderProps) {
  const source = value || {}
  const resolvedCanvasNodeId = canvasNodeId ?? source.canvasNodeId
  const resolvedBindMode = bindMode ?? source.bindMode
  const resolvedAiId = aiId ?? source.aiId
  const resolvedAiName = aiName ?? source.aiName
  const resolvedCanvasScopedFlag = isCanvasScoped ?? source.isCanvasScoped

  const resolved = useMemo<ViewportLocalBindingValue>(() => {
    const normalizedCanvasNodeId = normalizeOptionalText(resolvedCanvasNodeId)
    const normalizedBindMode = normalizeCanvasBindMode(resolvedBindMode)
    const normalizedAiId = normalizeOptionalText(resolvedAiId)
    const normalizedAiName = normalizeOptionalText(resolvedAiName)
    const authority = deriveViewportAuthorityContract({
      spatialMode: normalizedCanvasNodeId ? 'canvas' : 'dock',
      canvasNodeId: normalizedCanvasNodeId,
      canvasBindMode: normalizedBindMode,
      canvasTargetAiId: normalizedAiId,
      currentAiId: normalizedAiId,
    })

    return {
      canvasNodeId: normalizedCanvasNodeId,
      bindMode: normalizedBindMode,
      aiId: normalizedAiId,
      aiName: normalizedAiName,
      isCanvasScoped: resolvedCanvasScopedFlag === true || Boolean(normalizedCanvasNodeId),
      spatialMode: authority.spatialMode,
      authorityProfile: authority.authorityProfile,
      authorityOwnerKind: authority.authorityOwnerKind,
      semanticOwnerId: authority.semanticOwnerId,
    }
  }, [resolvedAiId, resolvedAiName, resolvedBindMode, resolvedCanvasNodeId, resolvedCanvasScopedFlag])

  return (
    <ViewportLocalBindingContext.Provider value={resolved}>
      {children}
    </ViewportLocalBindingContext.Provider>
  )
}

export function useViewportLocalBinding(): ViewportLocalBindingValue {
  return useContext(ViewportLocalBindingContext)
}

export default ViewportLocalProvider
