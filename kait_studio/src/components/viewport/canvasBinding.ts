import {
  buildViewportAuthoritySignature,
  buildViewportAuthorityState,
  deriveViewportAuthorityContract,
  normalizeViewportCanvasBindMode,
  type ViewportCanvasBindMode,
} from './viewportAuthorityProfile'

export type CanvasBindMode = ViewportCanvasBindMode

export interface CanvasBindingOptions {
  canvasNodeId?: string
  canvasBindMode?: CanvasBindMode
  canvasTargetAiId?: string
  fallbackOwnerProfileId?: string
  currentUserId?: string
  currentAiId?: string
  spatialMode?: 'dock' | 'canvas'
}

export interface CanvasViewportScopeOptions {
  canvasNodeId?: string
  canvasBindMode?: CanvasBindMode
  canvasTargetAiId?: string
}

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

export function normalizeCanvasBindMode(value: unknown): CanvasBindMode {
  return normalizeViewportCanvasBindMode(value)
}

export function resolveAuthUserProfileId(user: unknown): string | undefined {
  if (!user || typeof user !== 'object' || Array.isArray(user)) return undefined
  const source = user as Record<string, unknown>
  const candidates = [
    source.user_id,
    source.id,
    source.uuid,
    source.profile_id,
    source.profileId,
  ]
  for (const candidate of candidates) {
    const normalized = normalizeText(candidate)
    if (normalized) return normalized
  }
  return undefined
}

export function resolveCanvasOwnerProfileId(options: CanvasBindingOptions): string | undefined {
  return deriveViewportAuthorityContract({
    spatialMode: options.spatialMode,
    canvasNodeId: options.canvasNodeId,
    canvasBindMode: options.canvasBindMode,
    canvasTargetAiId: options.canvasTargetAiId,
    currentUserId: options.currentUserId,
    currentAiId: options.currentAiId,
    fallbackOwnerProfileId: options.fallbackOwnerProfileId,
  }).ownerProfileId
}

export function buildCanvasBindingSignature(options: CanvasBindingOptions): string {
  return buildViewportAuthoritySignature({
    spatialMode: options.spatialMode,
    canvasNodeId: options.canvasNodeId,
    canvasBindMode: options.canvasBindMode,
    canvasTargetAiId: options.canvasTargetAiId,
    currentUserId: options.currentUserId,
    currentAiId: options.currentAiId,
    fallbackOwnerProfileId: options.fallbackOwnerProfileId,
  })
}

export function buildCanvasViewportScopeKey(options: CanvasViewportScopeOptions): string {
  const canvasNodeId = normalizeText(options.canvasNodeId)
  if (!canvasNodeId) return ''
  const bindMode = normalizeCanvasBindMode(options.canvasBindMode)
  const targetAiId = normalizeText(options.canvasTargetAiId)
  return `${canvasNodeId}:${bindMode}:${targetAiId}`
}

export function resolveCanvasViewportScopeKey(state: Record<string, unknown>): string {
  const explicit = normalizeText(state.canvas_scope_key)
  if (explicit) return explicit
  return buildCanvasViewportScopeKey({
    canvasNodeId: normalizeText(state.canvas_node_id),
    canvasBindMode: normalizeCanvasBindMode(state.bind_mode),
    canvasTargetAiId: normalizeText(state.bound_ai_id),
  })
}

export function withCanvasViewportBindingConfig(
  baseConfig: Record<string, unknown>,
  options: CanvasBindingOptions
): Record<string, unknown> {
  const next: Record<string, unknown> = {
    ...baseConfig,
    ...buildViewportAuthorityState({
      spatialMode: options.spatialMode,
      canvasNodeId: options.canvasNodeId,
      canvasBindMode: options.canvasBindMode,
      canvasTargetAiId: options.canvasTargetAiId,
      currentUserId: options.currentUserId,
      currentAiId: options.currentAiId,
      fallbackOwnerProfileId: options.fallbackOwnerProfileId,
      ownerProfileId: normalizeText(baseConfig.owner_profile_id),
      boundAiId: normalizeText(baseConfig.bound_ai_id),
    }),
  }

  if (options.canvasNodeId) {
    next.canvas_node_id = options.canvasNodeId
  } else {
    delete next.canvas_node_id
  }
  next.bind_mode = normalizeCanvasBindMode(options.canvasBindMode)
  return next
}
