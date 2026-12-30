export type ChatScenePhase = 'idle' | 'assembling' | 'streaming' | 'attention'
export type ChatSceneSurface = 'mini' | 'full' | 'panel' | 'session'
export type ChatSceneDensity = 'compact' | 'wide'

export type ChatScenePolicy =
  | Readonly<{ eligible: true; density: ChatSceneDensity }>
  | Readonly<{ eligible: false; density: null }>

const CHAT_SCENE_SURFACE_POLICIES = {
  mini: { eligible: true, density: 'compact' },
  full: { eligible: true, density: 'wide' },
  panel: { eligible: false, density: null },
  session: { eligible: false, density: null },
} as const satisfies Record<ChatSceneSurface, ChatScenePolicy>

export interface ChatScenePhaseInput {
  requiresAttention?: boolean
  isWriting?: boolean
  isRuntimeBusy?: boolean
}

/**
 * Admits the decorative primitive only for explicitly immersive shells and is
 * the single density authority for those shells. Material profile selection is
 * handled by canonical CSS profile aliases; ordinary panel/session chat stays
 * scene-free.
 */
export function resolveChatScenePolicy(surface: ChatSceneSurface): ChatScenePolicy {
  return CHAT_SCENE_SURFACE_POLICIES[surface]
}

/**
 * Resolves decorative scene emphasis from semantic runtime signals.
 * The scene never owns status meaning; HITL/status rails remain authoritative.
 */
export function resolveChatScenePhase({
  requiresAttention = false,
  isWriting = false,
  isRuntimeBusy = false,
}: ChatScenePhaseInput): ChatScenePhase {
  if (requiresAttention) return 'attention'
  if (isWriting) return 'streaming'
  if (isRuntimeBusy) return 'assembling'
  return 'idle'
}
