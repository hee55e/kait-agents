/**
 * Session prompt pins — HTTP contract.
 *
 * The server is the only owner of snapshot bodies. Every field below is an
 * allowlisted projection: no snapshot text, binding spans or provenance IDs
 * ever cross this boundary, so the Studio surface can never render a frozen
 * prompt body as if it were live content.
 */

export const PROMPT_PIN_SOURCES = [
  'ai_profile_filter',
  'corpus_filter',
  'skill_context_filter',
  'user_profile_filter',
  'surface_catalog_filter',
] as const

export type PromptPinSource = (typeof PROMPT_PIN_SOURCES)[number]

export const PROMPT_PIN_SLOT_STATES = ['pinned', 'changed', 'unavailable', 'suspended'] as const

export type PromptPinSlotState = (typeof PROMPT_PIN_SLOT_STATES)[number]

export const PROMPT_PIN_LANES = ['system', 'late'] as const

export type PromptPinLane = (typeof PROMPT_PIN_LANES)[number]

/**
 * Server-owned policy. `system` is the default for a session with no stored row
 * (`revision` 0): the system lane is pinned and Late stays live. `selected` is an
 * explicit Owner selection, which may also lock Late. `off` and `cleared` are
 * explicit releases and never re-enable themselves.
 */
export const PROMPT_PIN_POLICIES = ['system', 'selected', 'off', 'cleared'] as const

export type PromptPinPolicy = (typeof PROMPT_PIN_POLICIES)[number]

/** One filter slot for one processor. Absent keys mean "no record yet". */
export interface PromptPinSlot {
  state: PromptPinSlotState
  lane?: PromptPinLane
  empty?: boolean
  captured_at?: string
}

export type PromptPinProcessors = Record<string, Record<string, PromptPinSlot>>

export interface SessionPromptPinsDocument {
  revision: number
  updated_at: string | null
  filters: PromptPinSource[]
  supported: PromptPinSource[]
  /**
   * Absent on a server that predates the field; such a server only ever stored
   * explicit choices, so the selection itself is the fallback (`selected` when
   * non-empty, `off` when empty).
   */
  policy?: PromptPinPolicy
  corpus_system: boolean
  processors: PromptPinProcessors
}

export type PromptPinAction = 'pin' | 'repin' | 'unpin'

/**
 * `filters` is absent on unpin. `corpus_system` is a separate opt-in that only
 * exists when corpus_filter is pinned; pinning itself never moves a lane.
 */
export interface SessionPromptPinsUpdateRequest {
  action: PromptPinAction
  expected_revision: number
  filters?: PromptPinSource[]
  corpus_system?: boolean
  confirm_release?: boolean
}

/** 409 body: `{ code, current_document }`. */
export interface SessionPromptPinsConflictDetail {
  code?: string
  current_document?: SessionPromptPinsDocument | null
}
