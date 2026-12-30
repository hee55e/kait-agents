export const STUDIO_REGISTERED_VIEWPORT_TYPES = [
  'graph',
  'browser',
  'file',
  'terminal',
  'preview',
  'app',
  'corpus',
  'board',
  'git_diff_review',
  'terminal_manager',
  'chat_session',
  'chat_session_debug',
] as const

export type StudioViewportType = (typeof STUDIO_REGISTERED_VIEWPORT_TYPES)[number]

export const BACKEND_EXACT_VIEWPORT_SLOT_PROJECTION = {
  board: 'board',
  corpus: 'corpus',
  file: 'file',
  git_diff_review: 'git_diff_review',
  preview: 'preview',
  terminal: 'terminal',
} as const satisfies Record<string, StudioViewportType>

export const BACKEND_TO_STUDIO_VIEWPORT_ALIASES = {
  browser_use: 'browser',
  chromium_browser: 'browser',
} as const satisfies Record<string, StudioViewportType>

export const BACKEND_ONLY_VIEWPORT_SLOT_TYPES = ['artifact'] as const

export type BackendViewportSlotType =
  | keyof typeof BACKEND_EXACT_VIEWPORT_SLOT_PROJECTION
  | keyof typeof BACKEND_TO_STUDIO_VIEWPORT_ALIASES
  | (typeof BACKEND_ONLY_VIEWPORT_SLOT_TYPES)[number]

export const BACKEND_CANONICAL_VIEWPORT_SLOT_TYPES = [
  'artifact',
  'board',
  'browser_use',
  'chromium_browser',
  'corpus',
  'file',
  'git_diff_review',
  'preview',
  'terminal',
] as const satisfies readonly BackendViewportSlotType[]

export const STUDIO_FRONTEND_ONLY_VIEWPORT_TYPES = [
  'graph',
  'app',
  'terminal_manager',
  'chat_session',
  'chat_session_debug',
] as const satisfies readonly StudioViewportType[]

export const PUBLIC_QUARANTINED_STUDIO_VIEWPORT_TYPES = [
  'terminal',
  'terminal_manager',
] as const satisfies readonly StudioViewportType[]

/**
 * Renderers retained for restore/compatibility only. They are deliberately not
 * registered Studio viewport types and must not become public creation options.
 */
export const RENDERER_ONLY_COMPATIBILITY_VIEWPORT_TYPES = [
  'artifact',
  'project',
] as const

export type BackendViewportLifecycleIngress =
  | 'auto_mount'
  | 'match_existing_only'
  | 'ignore'

export const BACKEND_VIEWPORT_LIFECYCLE_INGRESS = {
  artifact: 'ignore',
  board: 'auto_mount',
  browser_use: 'match_existing_only',
  chromium_browser: 'auto_mount',
  corpus: 'auto_mount',
  file: 'auto_mount',
  git_diff_review: 'auto_mount',
  preview: 'auto_mount',
  terminal: 'auto_mount',
} as const satisfies Record<BackendViewportSlotType, BackendViewportLifecycleIngress>

export type BackendBrowserRuntimeSlotType = keyof typeof BACKEND_TO_STUDIO_VIEWPORT_ALIASES

export function isBackendViewportSlotType(value: unknown): value is BackendViewportSlotType {
  return typeof value === 'string'
    && (BACKEND_CANONICAL_VIEWPORT_SLOT_TYPES as readonly string[]).includes(value)
}

export function isStudioViewportType(value: unknown): value is StudioViewportType {
  return typeof value === 'string'
    && (STUDIO_REGISTERED_VIEWPORT_TYPES as readonly string[]).includes(value)
}

export function isBackendBrowserRuntimeSlotType(
  value: unknown
): value is BackendBrowserRuntimeSlotType {
  return typeof value === 'string'
    && Object.prototype.hasOwnProperty.call(BACKEND_TO_STUDIO_VIEWPORT_ALIASES, value)
}

export function projectBackendViewportSlotToStudioType(
  value: unknown
): StudioViewportType | null {
  if (!isBackendViewportSlotType(value)) return null

  if (Object.prototype.hasOwnProperty.call(BACKEND_EXACT_VIEWPORT_SLOT_PROJECTION, value)) {
    return BACKEND_EXACT_VIEWPORT_SLOT_PROJECTION[
      value as keyof typeof BACKEND_EXACT_VIEWPORT_SLOT_PROJECTION
    ]
  }
  if (isBackendBrowserRuntimeSlotType(value)) {
    return BACKEND_TO_STUDIO_VIEWPORT_ALIASES[value]
  }
  return null
}

export function getBackendViewportLifecycleIngress(
  value: unknown
): BackendViewportLifecycleIngress | null {
  if (!isBackendViewportSlotType(value)) return null
  return BACKEND_VIEWPORT_LIFECYCLE_INGRESS[value]
}

export const VIEWPORT_SLOT_CONVERGENCE = {
  schemaVersion: 1,
  backendCanonical: BACKEND_CANONICAL_VIEWPORT_SLOT_TYPES,
  backendExactProjection: BACKEND_EXACT_VIEWPORT_SLOT_PROJECTION,
  backendToStudioAliases: BACKEND_TO_STUDIO_VIEWPORT_ALIASES,
  backendOnly: BACKEND_ONLY_VIEWPORT_SLOT_TYPES,
  studioRegistered: STUDIO_REGISTERED_VIEWPORT_TYPES,
  studioFrontendOnly: STUDIO_FRONTEND_ONLY_VIEWPORT_TYPES,
  publicQuarantined: PUBLIC_QUARANTINED_STUDIO_VIEWPORT_TYPES,
  rendererOnlyCompatibility: RENDERER_ONLY_COMPATIBILITY_VIEWPORT_TYPES,
  lifecycleIngress: BACKEND_VIEWPORT_LIFECYCLE_INGRESS,
} as const
