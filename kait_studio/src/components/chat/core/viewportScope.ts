import {
  buildViewportAuthorityState,
} from '../../viewport/viewportAuthorityProfile'
import { buildCanvasViewportScopeKey, normalizeCanvasBindMode, type CanvasBindMode } from '../../viewport/canvasBinding'
import type { ScopedViewportBinding } from './types'

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

export interface NormalizedViewportScope {
  canvasNodeId: string
  bindMode: CanvasBindMode
  targetAiId?: string
  targetAiName?: string
  scopeKey: string
}

export const resolveViewportScope = (
  source?: ScopedViewportBinding | null
): NormalizedViewportScope | null => {
  const canvasNodeId = normalizeText(source?.canvasNodeId)
  if (!canvasNodeId) return null
  const bindMode = normalizeCanvasBindMode(source?.bindMode)
  const targetAiId = normalizeText(source?.targetAiId) || undefined
  const targetAiName = normalizeText(source?.targetAiName) || undefined
  const explicitScopeKey = normalizeText(source?.scopeKey)
  const scopeKey = explicitScopeKey || buildCanvasViewportScopeKey({
    canvasNodeId,
    canvasBindMode: bindMode,
    canvasTargetAiId: targetAiId,
  })
  return {
    canvasNodeId,
    bindMode,
    targetAiId,
    targetAiName,
    scopeKey,
  }
}

export const applyViewportScopeState = (
  baseState: Record<string, unknown>,
  scope: NormalizedViewportScope | null
): Record<string, unknown> => {
  if (!scope) return baseState
  const next: Record<string, unknown> = {
    ...baseState,
    ...buildViewportAuthorityState({
      spatialMode: 'canvas',
      canvasNodeId: scope.canvasNodeId,
      canvasBindMode: scope.bindMode,
      canvasTargetAiId: scope.targetAiId,
      currentAiId: scope.targetAiId,
      ownerProfileId: normalizeText(baseState.owner_profile_id),
      boundAiId: normalizeText(baseState.bound_ai_id),
    }),
    canvas_node_id: scope.canvasNodeId,
    bind_mode: scope.bindMode,
    canvas_scope_key: scope.scopeKey || null,
  }
  if (scope.targetAiName) {
    next.bound_ai_name = scope.targetAiName
  } else {
    next.bound_ai_name = null
  }
  return next
}

export const isStateInViewportScope = (
  state: Record<string, unknown> | undefined,
  scope: NormalizedViewportScope | null
): boolean => {
  if (!scope) return true
  const source = (state || {}) as Record<string, unknown>
  const canvasNodeId = normalizeText(source.canvas_node_id)
  if (canvasNodeId !== scope.canvasNodeId) return false

  const sourceScopeKey = normalizeText(source.canvas_scope_key)
  if (sourceScopeKey || scope.scopeKey) {
    return sourceScopeKey === scope.scopeKey
  }

  const bindMode = normalizeCanvasBindMode(source.bind_mode)
  if (bindMode !== scope.bindMode) return false
  if (scope.bindMode === 'pinned') {
    return normalizeText(source.bound_ai_id) === (scope.targetAiId || '')
  }
  return true
}
