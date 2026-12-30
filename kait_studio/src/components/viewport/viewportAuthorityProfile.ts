export type SpatialMode = 'dock' | 'canvas'
export type ViewportAuthorityProfile = 'collaborative_shell' | 'autonomous_terminal'
export type AuthorityOwnerKind = 'human_owned' | 'ai_owned'
export type ViewportHandoffPolicy = 'handoff_required' | 'operator_sticky'
export type ViewportInterruptPolicy = 'user_preemptible' | 'explicit_interrupt_only'
export type ViewportCanvasBindMode = 'global' | 'pinned'

export interface ViewportAuthorityContract {
  spatialMode: SpatialMode
  authorityProfile: ViewportAuthorityProfile
  authorityOwnerKind: AuthorityOwnerKind
  semanticOwnerId?: string
  operatorAiId?: string
  handoffPolicy: ViewportHandoffPolicy
  interruptPolicy: ViewportInterruptPolicy
  ownerProfileId?: string
  boundAiId?: string
}

export interface ViewportAuthorityInput {
  spatialMode?: unknown
  authorityProfile?: unknown
  authorityOwnerKind?: unknown
  semanticOwnerId?: unknown
  operatorAiId?: unknown
  handoffPolicy?: unknown
  interruptPolicy?: unknown
  ownerProfileId?: unknown
  boundAiId?: unknown
  canvasNodeId?: unknown
  canvasBindMode?: unknown
  canvasTargetAiId?: unknown
  currentUserId?: unknown
  currentAiId?: unknown
  fallbackOwnerProfileId?: unknown
}

const normalizeText = (value: unknown): string | undefined => {
  if (typeof value !== 'string') return undefined
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : undefined
}

export function normalizeViewportCanvasBindMode(value: unknown): ViewportCanvasBindMode {
  return value === 'pinned' ? 'pinned' : 'global'
}

export function normalizeSpatialMode(value: unknown): SpatialMode | undefined {
  return value === 'canvas' || value === 'dock' ? value : undefined
}

export function normalizeAuthorityProfile(value: unknown): ViewportAuthorityProfile | undefined {
  return value === 'autonomous_terminal' || value === 'collaborative_shell' ? value : undefined
}

export function normalizeAuthorityOwnerKind(value: unknown): AuthorityOwnerKind | undefined {
  return value === 'ai_owned' || value === 'human_owned' ? value : undefined
}

export function normalizeHandoffPolicy(value: unknown): ViewportHandoffPolicy | undefined {
  return value === 'handoff_required' || value === 'operator_sticky' ? value : undefined
}

export function normalizeInterruptPolicy(value: unknown): ViewportInterruptPolicy | undefined {
  return value === 'user_preemptible' || value === 'explicit_interrupt_only' ? value : undefined
}

function resolveSpatialMode(input: ViewportAuthorityInput): SpatialMode {
  const explicit = normalizeSpatialMode(input.spatialMode)
  if (explicit) return explicit
  if (normalizeText(input.canvasNodeId)) return 'canvas'
  return 'dock'
}

function resolveAuthorityProfile(
  spatialMode: SpatialMode,
  input: ViewportAuthorityInput
): ViewportAuthorityProfile {
  const explicit = normalizeAuthorityProfile(input.authorityProfile)
  if (explicit) return explicit
  return spatialMode === 'canvas' ? 'autonomous_terminal' : 'collaborative_shell'
}

function resolveAuthorityOwnerKind(
  authorityProfile: ViewportAuthorityProfile,
  input: ViewportAuthorityInput
): AuthorityOwnerKind {
  const explicit = normalizeAuthorityOwnerKind(input.authorityOwnerKind)
  if (explicit) return explicit
  return authorityProfile === 'autonomous_terminal' ? 'ai_owned' : 'human_owned'
}

function resolveSemanticOwnerId(
  authorityOwnerKind: AuthorityOwnerKind,
  input: ViewportAuthorityInput
): string | undefined {
  const explicit = normalizeText(input.semanticOwnerId)
  if (explicit) return explicit

  if (authorityOwnerKind === 'ai_owned') {
    return (
      normalizeText(input.canvasTargetAiId)
      || normalizeText(input.currentAiId)
      || normalizeText(input.boundAiId)
      || normalizeText(input.ownerProfileId)
    )
  }

  return (
    normalizeText(input.currentUserId)
    || normalizeText(input.fallbackOwnerProfileId)
    || normalizeText(input.ownerProfileId)
  )
}

function resolveOperatorAiId(
  authorityProfile: ViewportAuthorityProfile,
  semanticOwnerId: string | undefined,
  input: ViewportAuthorityInput
): string | undefined {
  const explicit = normalizeText(input.operatorAiId)
  if (authorityProfile === 'autonomous_terminal') {
    return explicit || semanticOwnerId || normalizeText(input.boundAiId) || normalizeText(input.currentAiId)
  }
  return explicit || normalizeText(input.boundAiId) || normalizeText(input.currentAiId)
}

function resolveHandoffPolicy(
  authorityProfile: ViewportAuthorityProfile,
  input: ViewportAuthorityInput
): ViewportHandoffPolicy {
  const explicit = normalizeHandoffPolicy(input.handoffPolicy)
  if (explicit) return explicit
  return authorityProfile === 'autonomous_terminal' ? 'operator_sticky' : 'handoff_required'
}

function resolveInterruptPolicy(
  authorityProfile: ViewportAuthorityProfile,
  input: ViewportAuthorityInput
): ViewportInterruptPolicy {
  const explicit = normalizeInterruptPolicy(input.interruptPolicy)
  if (explicit) return explicit
  return authorityProfile === 'autonomous_terminal' ? 'explicit_interrupt_only' : 'user_preemptible'
}

function resolveProjection(
  authorityProfile: ViewportAuthorityProfile,
  semanticOwnerId: string | undefined,
  input: ViewportAuthorityInput
): Pick<ViewportAuthorityContract, 'ownerProfileId' | 'boundAiId'> {
  const explicitOwnerProfileId = normalizeText(input.ownerProfileId)
  const explicitBoundAiId = normalizeText(input.boundAiId)
  const currentAiId = normalizeText(input.currentAiId)

  if (authorityProfile === 'autonomous_terminal') {
    const ownerProfileId = semanticOwnerId || explicitOwnerProfileId
    const boundAiId = semanticOwnerId || explicitBoundAiId
    return {
      ownerProfileId,
      boundAiId,
    }
  }

  return {
    ownerProfileId: semanticOwnerId || explicitOwnerProfileId,
    boundAiId: explicitBoundAiId || currentAiId,
  }
}

export function deriveViewportAuthorityContract(
  input: ViewportAuthorityInput = {}
): ViewportAuthorityContract {
  const spatialMode = resolveSpatialMode(input)
  const authorityProfile = resolveAuthorityProfile(spatialMode, input)
  const authorityOwnerKind = resolveAuthorityOwnerKind(authorityProfile, input)
  const semanticOwnerId = resolveSemanticOwnerId(authorityOwnerKind, input)
  const operatorAiId = resolveOperatorAiId(authorityProfile, semanticOwnerId, input)
  const handoffPolicy = resolveHandoffPolicy(authorityProfile, input)
  const interruptPolicy = resolveInterruptPolicy(authorityProfile, input)
  const projection = resolveProjection(authorityProfile, semanticOwnerId, input)

  return {
    spatialMode,
    authorityProfile,
    authorityOwnerKind,
    semanticOwnerId,
    operatorAiId,
    handoffPolicy,
    interruptPolicy,
    ownerProfileId: projection.ownerProfileId,
    boundAiId: projection.boundAiId,
  }
}

export function buildViewportAuthorityState(
  input: ViewportAuthorityInput = {}
): Record<string, unknown> {
  const authority = deriveViewportAuthorityContract(input)
  const next: Record<string, unknown> = {
    spatial_mode: authority.spatialMode,
    authority_profile: authority.authorityProfile,
    authority_owner_kind: authority.authorityOwnerKind,
  }

  next.handoff_policy = authority.handoffPolicy
  next.interrupt_policy = authority.interruptPolicy
  if (authority.semanticOwnerId) {
    next.semantic_owner_id = authority.semanticOwnerId
  }
  if (authority.operatorAiId) {
    next.operator_ai_id = authority.operatorAiId
  }
  if (authority.ownerProfileId) {
    next.owner_profile_id = authority.ownerProfileId
  }
  if (authority.boundAiId) {
    next.bound_ai_id = authority.boundAiId
  }

  return next
}

export function buildViewportAuthoritySignature(
  input: ViewportAuthorityInput = {}
): string {
  const authority = deriveViewportAuthorityContract(input)
  return [
    authority.spatialMode,
    authority.authorityProfile,
    authority.authorityOwnerKind,
    authority.semanticOwnerId || '',
    authority.operatorAiId || '',
    authority.handoffPolicy,
    authority.interruptPolicy,
    authority.ownerProfileId || '',
    authority.boundAiId || '',
  ].join(':')
}

export function buildViewportSessionAuthoritySignature(
  input: ViewportAuthorityInput = {}
): string {
  const authority = deriveViewportAuthorityContract(input)
  const isAiOwnedSession = authority.authorityOwnerKind === 'ai_owned'
    || authority.authorityProfile === 'autonomous_terminal'

  return [
    authority.spatialMode,
    authority.authorityProfile,
    authority.authorityOwnerKind,
    authority.semanticOwnerId || '',
    isAiOwnedSession ? (authority.operatorAiId || '') : '',
    authority.handoffPolicy,
    authority.interruptPolicy,
    authority.ownerProfileId || '',
    isAiOwnedSession ? (authority.boundAiId || '') : '',
  ].join(':')
}
