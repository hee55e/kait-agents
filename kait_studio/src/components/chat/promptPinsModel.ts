/**
 * Pure rules for the session prompt-pin panel.
 *
 * These mirror the server's `PromptPinRequest` validator and `PinState.change`
 * exactly, so the panel can only ever offer a transition the server accepts:
 * `pin` only from an empty selection, `repin` only from a populated one, and a
 * release (unpin, or a repin that drops a source) only with explicit consent.
 */
import {
  PROMPT_PIN_POLICIES,
  PROMPT_PIN_SOURCES,
  type PromptPinPolicy,
  type PromptPinSource,
  type PromptPinSlot,
  type PromptPinSlotState,
  type SessionPromptPinsDocument,
  type SessionPromptPinsUpdateRequest,
} from '../../api/promptPins.contract'
import type { TranslationKey } from '../../locales'

export const PROMPT_PIN_SOURCE_LABEL_KEYS: Record<PromptPinSource, TranslationKey> = {
  ai_profile_filter: 'chat.promptPins.sources.aiProfile',
  corpus_filter: 'chat.promptPins.sources.corpus',
  skill_context_filter: 'chat.promptPins.sources.skills',
  user_profile_filter: 'chat.promptPins.sources.userProfile',
  surface_catalog_filter: 'chat.promptPins.sources.surfaces',
}

export const PROMPT_PIN_STATE_LABEL_KEYS: Record<PromptPinSlotState, TranslationKey> = {
  pinned: 'chat.promptPins.states.pinned',
  changed: 'chat.promptPins.states.changed',
  unavailable: 'chat.promptPins.states.unavailable',
  suspended: 'chat.promptPins.states.suspended',
}

/** Server order is precedence order; a client must never re-sort it. */
export function canonicalSelection(sources: readonly PromptPinSource[]): PromptPinSource[] {
  const chosen = new Set(sources)
  return PROMPT_PIN_SOURCES.filter((source) => chosen.has(source))
}

export function supportedSources(document: SessionPromptPinsDocument | null): PromptPinSource[] {
  const supported = document?.supported
  if (!Array.isArray(supported) || supported.length === 0) return [...PROMPT_PIN_SOURCES]
  return canonicalSelection(supported)
}

/**
 * The server owns the policy; the client only reads it. A server that predates
 * the field never had a default, so its stored rows were explicit choices:
 * a non-empty selection was `selected` and an empty one was `off`. Reading the
 * absence that way keeps an older backend and its documents fully usable.
 */
export function resolvePromptPinPolicy(document: SessionPromptPinsDocument | null): PromptPinPolicy | null {
  if (!document) return null
  const policy = document.policy
  if (typeof policy === 'string' && (PROMPT_PIN_POLICIES as readonly string[]).includes(policy)) {
    return policy as PromptPinPolicy
  }
  return document.filters.length > 0 ? 'selected' : 'off'
}

/**
 * `system` is the untouched default: the system lane is pinned and Late stays
 * live. Nothing here was chosen by the Owner, so the panel must not present it
 * as an explicit pin.
 */
export function isDefaultPromptPinPolicy(document: SessionPromptPinsDocument | null): boolean {
  return resolvePromptPinPolicy(document) === 'system'
}

export interface PromptPinDraft {
  filters: PromptPinSource[]
  corpusSystem: boolean
}

export function draftFromDocument(document: SessionPromptPinsDocument | null): PromptPinDraft {
  if (!document) return { filters: [], corpusSystem: false }
  return {
    filters: canonicalSelection(document.filters),
    // The server forces this false whenever corpus_filter is absent; the draft
    // must not claim an override the server would reject.
    corpusSystem: document.corpus_system && document.filters.includes('corpus_filter'),
  }
}

export interface PromptPinIntent {
  action: 'pin' | 'repin' | 'unpin'
  request: SessionPromptPinsUpdateRequest
  requiresReleaseConfirmation: boolean
  releasedSources: PromptPinSource[]
  addsCorpusSystem: boolean
}

/**
 * `filters` is omitted (not empty) on unpin: the server rejects any selection
 * alongside `confirm_release`. `corpus_system` is omitted unless corpus_filter
 * is actually selected, because the server rejects the override without it.
 */
export function resolvePromptPinIntent(
  document: SessionPromptPinsDocument,
  draft: PromptPinDraft,
): PromptPinIntent {
  const pinned = canonicalSelection(document.filters)
  const next = canonicalSelection(draft.filters)
  const releasedSources = pinned.filter((source) => !next.includes(source))
  const hasCorpus = next.includes('corpus_filter')
  const corpusSystem = hasCorpus && draft.corpusSystem
  const expectedRevision = document.revision

  if (next.length === 0) {
    return {
      action: 'unpin',
      request: { action: 'unpin', expected_revision: expectedRevision, confirm_release: true },
      requiresReleaseConfirmation: pinned.length > 0,
      releasedSources,
      addsCorpusSystem: false,
    }
  }

  const action = pinned.length === 0 ? 'pin' : 'repin'
  return {
    action,
    request: {
      action,
      expected_revision: expectedRevision,
      filters: next,
      ...(hasCorpus ? { corpus_system: corpusSystem } : {}),
      // Consent is only sent when a source is actually being dropped; sending
      // it unconditionally would let a stale draft release pins silently.
      ...(releasedSources.length > 0 ? { confirm_release: true } : {}),
    },
    requiresReleaseConfirmation: releasedSources.length > 0,
    releasedSources,
    addsCorpusSystem: corpusSystem && !document.corpus_system,
  }
}

export function isDraftDirty(document: SessionPromptPinsDocument | null, draft: PromptPinDraft): boolean {
  if (!document) return false
  const pinned = canonicalSelection(document.filters)
  const next = canonicalSelection(draft.filters)
  if (pinned.length !== next.length || pinned.some((source, index) => source !== next[index])) return true
  const currentSystem = document.corpus_system && pinned.includes('corpus_filter')
  const nextSystem = draft.corpusSystem && next.includes('corpus_filter')
  return currentSystem !== nextSystem
}

/** A pin exists but no processor has captured anything yet. */
export function isAwaitingFirstCapture(document: SessionPromptPinsDocument | null): boolean {
  if (!document) return false
  if (document.filters.length === 0) return false
  const processors = document.processors || {}
  return Object.keys(processors).length === 0
}

export type PromptPinSourceState = PromptPinSlotState | 'pending' | 'unknown' | 'uncaptured'

/** Every source-level state the panel can render, including client-only display states. */
export const PROMPT_PIN_SOURCE_STATE_LABEL_KEYS: Record<PromptPinSourceState, TranslationKey> = {
  ...PROMPT_PIN_STATE_LABEL_KEYS,
  pending: 'chat.promptPins.states.pending',
  unknown: 'chat.promptPins.states.unknown',
  uncaptured: 'chat.promptPins.states.uncaptured',
}

export const PROMPT_PIN_POLICY_LABEL_KEYS: Record<PromptPinPolicy, TranslationKey> = {
  system: 'chat.promptPins.policies.system',
  selected: 'chat.promptPins.policies.selected',
  off: 'chat.promptPins.policies.off',
  cleared: 'chat.promptPins.policies.cleared',
}

export interface PromptPinSourceStatus {
  source: PromptPinSource
  state: PromptPinSourceState
  lane?: 'system' | 'late'
  empty?: boolean
  capturedAt: string | null
}

export interface PromptPinProcessorStatus {
  processorId: string
  /** `true` when the processor has never built under this pin. */
  awaitingFirstCapture: boolean
  sources: PromptPinSourceStatus[]
}

function slotStatus(
  source: PromptPinSource,
  slot: PromptPinSlot | undefined,
  awaitingFirstCapture: boolean,
  defaultSystemPolicy: boolean,
): PromptPinSourceStatus {
  if (!slot || typeof slot.state !== 'string') {
    // A missing default slot proves neither activation nor placement.
    if (defaultSystemPolicy) {
      return {
        source,
        state: 'uncaptured',
        capturedAt: null,
      }
    }
    // No record for this processor at all is a real "not yet built" state;
    // a missing slot on a processor that *did* build is a server-side gap and
    // must not be reported as either pinned or unavailable.
    return { source, state: awaitingFirstCapture ? 'pending' : 'unknown', capturedAt: null }
  }
  return {
    source,
    state: slot.state,
    lane: slot.lane,
    empty: slot.empty,
    capturedAt: typeof slot.captured_at === 'string' ? slot.captured_at : null,
  }
}

/**
 * One row per processor, one cell per pinned source. Processors and slots are
 * both sparse on the wire, so every gap is surfaced rather than collapsed into
 * a single document-level verdict.
 */
export function resolveProcessorStatuses(document: SessionPromptPinsDocument | null): PromptPinProcessorStatus[] {
  if (!document || document.filters.length === 0) return []
  const pinned = canonicalSelection(document.filters)
  const defaultSystemPolicy = isDefaultPromptPinPolicy(document)
  const processors = document.processors || {}
  const processorIds = Object.keys(processors).sort()
  if (processorIds.length === 0) {
    // Enabled System filters are captured automatically at assembly.
    // There is no processor row to display until that happens.
    if (defaultSystemPolicy) return []
    return [{
      processorId: '',
      awaitingFirstCapture: true,
      sources: pinned.map((source) => slotStatus(source, undefined, true, defaultSystemPolicy)),
    }]
  }
  return processorIds.map((processorId) => {
    const slots = processors[processorId] || {}
    return {
      processorId,
      awaitingFirstCapture: false,
      sources: pinned.map((source) => slotStatus(source, slots[source], false, defaultSystemPolicy)),
    }
  })
}

/** Compact badge text for the trigger: the worst state across all processors. */
export function summarizePins(document: SessionPromptPinsDocument | null): {
  pinnedCount: number
  changedCount: number
  problemCount: number
} {
  let changedCount = 0
  let problemCount = 0
  for (const processor of resolveProcessorStatuses(document)) {
    for (const source of processor.sources) {
      if (source.state === 'changed') changedCount += 1
      else if (source.state === 'unavailable' || source.state === 'suspended') problemCount += 1
    }
  }
  return {
    pinnedCount: document?.filters.length ?? 0,
    changedCount,
    problemCount,
  }
}
