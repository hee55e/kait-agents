import type { AiVisualIdentity } from '../../../../../api/aiCore.contract'
import {
  getAIInstanceId,
  resolveAiVisualIdentity,
} from '../../../../../utils/aiVisualIdentity'

export type BrowserOperatorKind = 'ai' | 'human' | 'system'
export type BrowserControlPresenceState =
  | 'idle'
  | 'observing'
  | 'planning'
  | 'controlling'
  | 'waiting_for_page'
  | 'blocked'
  | 'failed'
  | 'released'
export type BrowserControlPointerPhase =
  | 'move'
  | 'hover'
  | 'down'
  | 'up'
  | 'click'
  | 'drag'
  | 'scroll'
  | 'settled'
  | 'failed'
export type BrowserActionLifecyclePhase = 'started' | 'committed' | 'waiting' | 'settled' | 'failed'
export type BrowserAuthorityOwnerKind = 'human_owned' | 'ai_owned'

export interface ViewportFrameMetadata {
  width?: number
  height?: number
  unit?: string
  [key: string]: unknown
}

export interface BrowserControlEventCommon {
  type: 'browser_control_presence_update' | 'browser_control_pointer_update' | 'browser_action_lifecycle_update' | 'browser_control_subscription_update'
  event_id: string
  browser_session_id: string
  viewport_id?: string
  sequence?: number
  action_id?: string
  operator_kind: BrowserOperatorKind
  operator_ai_id?: string
  operator_label?: string
  timestamp: string
}

export interface BrowserControlPresenceUpdate extends BrowserControlEventCommon {
  type: 'browser_control_presence_update'
  viewport_id: string
  surface_session_id?: string
  owner_profile_id: string
  semantic_owner_id?: string
  authority_owner_kind?: BrowserAuthorityOwnerKind
  bound_ai_id?: string
  state: BrowserControlPresenceState
  action_kind?: string
  label?: string
  lease_id?: string
  /** Tab the action runs on; `background_target` marks a tab behind the visible one. */
  target_id?: string
  background_target?: true
}

export type BrowserControlSubscriptionState = 'open' | 'closed'

/**
 * Session-level control subscription lifecycle (backend-authoritative). Distinct from the
 * per-action presence update: `open` while an AI actively holds the browser tool, `closed`
 * on idle expiry / takeover / session end. Surfaces that show a stable "AI is controlling"
 * affordance (the viewport tab) key off this instead of the flickering per-action presence.
 */
export interface BrowserControlSubscriptionUpdate extends BrowserControlEventCommon {
  type: 'browser_control_subscription_update'
  viewport_id: string
  owner_profile_id: string
  state: BrowserControlSubscriptionState
  surface_session_id?: string
  semantic_owner_id?: string
  authority_owner_kind?: BrowserAuthorityOwnerKind
  bound_ai_id?: string
  lease_id?: string
  expires_at?: string
  reason?: string
}

export interface BrowserControlPointerUpdate extends BrowserControlEventCommon {
  type: 'browser_control_pointer_update'
  viewport_id: string
  coordinate_space: 'viewport_css'
  basis_frame_id?: string
  viewport_frame?: ViewportFrameMetadata
  x: number
  y: number
  phase: BrowserControlPointerPhase
  action_kind?: 'click' | 'mousemove' | 'drag' | 'scroll' | 'type'
}

export interface BrowserActionLifecycleUpdate extends BrowserControlEventCommon {
  type: 'browser_action_lifecycle_update'
  action_id: string
  action_kind: string
  phase: BrowserActionLifecyclePhase
  label?: string
  error?: string
  target_id?: string
  background_target?: true
}

export type BrowserControlPresenceEvent =
  | BrowserControlPresenceUpdate
  | BrowserControlPointerUpdate
  | BrowserActionLifecycleUpdate
  | BrowserControlSubscriptionUpdate

export interface BrowserControlPresenceSnapshot {
  browserSessionId: string | null
  lastEventId: string | null
  presence: BrowserControlPresenceUpdate | null
  pointer: BrowserControlPointerUpdate | null
  lifecycle: BrowserActionLifecycleUpdate | null
  actionTrace: BrowserActionLifecycleUpdate[]
  /** Latest session-level control subscription; null when no AI holds the browser. */
  subscription: BrowserControlSubscriptionUpdate | null
}

export interface ResolvedPresenceIdentity {
  identity: AiVisualIdentity | null
  source: 'bound_ai_id' | 'semantic_owner_id' | 'operator_ai_id' | 'neutral' | 'system'
  aiInstanceId: string | null
}

function eventHasVerifiedOperatorId(event: BrowserControlEventCommon | null | undefined): boolean {
  return Boolean(event?.operator_kind === 'ai' && asNonEmptyText(event.operator_ai_id))
}

function eventHasOperatorLabel(event: BrowserControlEventCommon | null | undefined): boolean {
  return Boolean(asNonEmptyText(event?.operator_label))
}

function eventSequenceValue(event: BrowserControlEventCommon): number {
  return typeof event.sequence === 'number' ? event.sequence : -1
}

function newestBrowserControlEvent(
  events: readonly (BrowserControlEventCommon | null | undefined)[],
): BrowserControlEventCommon | null {
  let selected: BrowserControlEventCommon | null = null
  for (const event of events) {
    if (!event) continue
    if (!selected || eventSequenceValue(event) >= eventSequenceValue(selected)) {
      selected = event
    }
  }
  return selected
}

export const EMPTY_BROWSER_CONTROL_PRESENCE_SNAPSHOT: BrowserControlPresenceSnapshot = {
  browserSessionId: null,
  lastEventId: null,
  presence: null,
  pointer: null,
  lifecycle: null,
  actionTrace: [],
  subscription: null,
}

export function asNonEmptyText(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed ? trimmed : null
}

function toNumber(value: unknown): number | null {
  const numeric = typeof value === 'number' ? value : typeof value === 'string' ? Number(value) : Number.NaN
  return Number.isFinite(numeric) ? numeric : null
}

function toSequence(value: unknown): number | undefined {
  const numeric = toNumber(value)
  if (numeric === null) return undefined
  return Math.max(0, Math.trunc(numeric))
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value))
}

function isBrowserOperatorKind(value: unknown): value is BrowserOperatorKind {
  return value === 'ai' || value === 'human' || value === 'system'
}

function commonFromRecord(record: Record<string, unknown>): Omit<BrowserControlEventCommon, 'type'> | null {
  const eventId = asNonEmptyText(record.event_id)
  const browserSessionId = asNonEmptyText(record.browser_session_id)
  const operatorKind = asNonEmptyText(record.operator_kind)
  const timestamp = asNonEmptyText(record.timestamp)
  if (!eventId || !browserSessionId || !isBrowserOperatorKind(operatorKind) || !timestamp) return null
  const common: Omit<BrowserControlEventCommon, 'type'> = {
    event_id: eventId,
    browser_session_id: browserSessionId,
    operator_kind: operatorKind,
    timestamp,
  }
  const viewportId = asNonEmptyText(record.viewport_id)
  const actionId = asNonEmptyText(record.action_id)
  const sequence = toSequence(record.sequence)
  const operatorAiId = operatorKind === 'ai' ? asNonEmptyText(record.operator_ai_id) : null
  const operatorLabel = asNonEmptyText(record.operator_label)
  if (viewportId) common.viewport_id = viewportId
  if (actionId) common.action_id = actionId
  if (sequence !== undefined) common.sequence = sequence
  if (operatorAiId) common.operator_ai_id = operatorAiId
  if (operatorLabel) common.operator_label = operatorLabel
  return common
}

export function parseBrowserControlPresenceEvent(value: unknown): BrowserControlPresenceEvent | null {
  if (!isRecord(value)) return null
  const eventType = asNonEmptyText(value.type)
  const common = commonFromRecord(value)
  if (!eventType || !common) return null

  if (eventType === 'browser_control_presence_update') {
    const viewportId = asNonEmptyText(value.viewport_id)
    const ownerProfileId = asNonEmptyText(value.owner_profile_id)
    const state = asNonEmptyText(value.state)
    if (!viewportId || !ownerProfileId || !state) return null
    return {
      ...common,
      type: eventType,
      viewport_id: viewportId,
      owner_profile_id: ownerProfileId,
      state: state as BrowserControlPresenceState,
      ...(asNonEmptyText(value.surface_session_id) ? { surface_session_id: asNonEmptyText(value.surface_session_id) as string } : {}),
      ...(asNonEmptyText(value.semantic_owner_id) ? { semantic_owner_id: asNonEmptyText(value.semantic_owner_id) as string } : {}),
      ...(value.authority_owner_kind === 'ai_owned' || value.authority_owner_kind === 'human_owned'
        ? { authority_owner_kind: value.authority_owner_kind }
        : {}),
      ...(asNonEmptyText(value.bound_ai_id) ? { bound_ai_id: asNonEmptyText(value.bound_ai_id) as string } : {}),
      ...(asNonEmptyText(value.action_kind) ? { action_kind: asNonEmptyText(value.action_kind) as string } : {}),
      ...(asNonEmptyText(value.label) ? { label: asNonEmptyText(value.label) as string } : {}),
      ...(asNonEmptyText(value.lease_id) ? { lease_id: asNonEmptyText(value.lease_id) as string } : {}),
      ...actionTargetFromRecord(value),
    }
  }

  if (eventType === 'browser_control_subscription_update') {
    const viewportId = asNonEmptyText(value.viewport_id)
    const ownerProfileId = asNonEmptyText(value.owner_profile_id)
    const state = asNonEmptyText(value.state)
    if (!viewportId || !ownerProfileId || (state !== 'open' && state !== 'closed')) return null
    return {
      ...common,
      type: eventType,
      viewport_id: viewportId,
      owner_profile_id: ownerProfileId,
      state,
      ...(asNonEmptyText(value.surface_session_id) ? { surface_session_id: asNonEmptyText(value.surface_session_id) as string } : {}),
      ...(asNonEmptyText(value.semantic_owner_id) ? { semantic_owner_id: asNonEmptyText(value.semantic_owner_id) as string } : {}),
      ...(value.authority_owner_kind === 'ai_owned' || value.authority_owner_kind === 'human_owned'
        ? { authority_owner_kind: value.authority_owner_kind }
        : {}),
      ...(asNonEmptyText(value.bound_ai_id) ? { bound_ai_id: asNonEmptyText(value.bound_ai_id) as string } : {}),
      ...(asNonEmptyText(value.lease_id) ? { lease_id: asNonEmptyText(value.lease_id) as string } : {}),
      ...(asNonEmptyText(value.expires_at) ? { expires_at: asNonEmptyText(value.expires_at) as string } : {}),
      ...(asNonEmptyText(value.reason) ? { reason: asNonEmptyText(value.reason) as string } : {}),
    }
  }

  if (eventType === 'browser_control_pointer_update') {
    const viewportId = asNonEmptyText(value.viewport_id)
    const x = toNumber(value.x)
    const y = toNumber(value.y)
    const phase = asNonEmptyText(value.phase)
    if (!viewportId || x === null || y === null || !phase) return null
    return {
      ...common,
      type: eventType,
      viewport_id: viewportId,
      coordinate_space: 'viewport_css',
      ...(asNonEmptyText(value.basis_frame_id) ? { basis_frame_id: asNonEmptyText(value.basis_frame_id) as string } : {}),
      ...(isRecord(value.viewport_frame) ? { viewport_frame: value.viewport_frame } : {}),
      x,
      y,
      phase: phase as BrowserControlPointerPhase,
      ...(asNonEmptyText(value.action_kind) ? { action_kind: asNonEmptyText(value.action_kind) as BrowserControlPointerUpdate['action_kind'] } : {}),
    }
  }

  if (eventType === 'browser_action_lifecycle_update') {
    const actionId = asNonEmptyText(value.action_id)
    const actionKind = asNonEmptyText(value.action_kind)
    const phase = asNonEmptyText(value.phase)
    if (!actionId || !actionKind || !phase) return null
    return {
      ...common,
      type: eventType,
      action_id: actionId,
      action_kind: actionKind,
      phase: phase as BrowserActionLifecyclePhase,
      ...(asNonEmptyText(value.label) ? { label: asNonEmptyText(value.label) as string } : {}),
      ...(asNonEmptyText(value.error) ? { error: asNonEmptyText(value.error) as string } : {}),
      ...actionTargetFromRecord(value),
    }
  }

  return null
}

function actionTargetFromRecord(record: Record<string, unknown>): { target_id?: string; background_target?: true } {
  const targetId = asNonEmptyText(record.target_id)
  if (!targetId) return {}
  // A background tab is always a named tab.
  return record.background_target === true ? { target_id: targetId, background_target: true } : { target_id: targetId }
}

const ACTIVE_BACKGROUND_PRESENCE_STATES = new Set<BrowserControlPresenceState>(['observing', 'planning', 'controlling', 'waiting_for_page'])

/**
 * The tab behind the visible one that the AI is working on, or null.
 *
 * The marker holds while the action runs and, after it settles, for as long as the AI
 * keeps its control subscription open, so a run of background actions does not flicker.
 * The next action on the visible tab carries no background flag and clears it.
 */
export function resolveBackgroundActivityTargetId(snapshot: BrowserControlPresenceSnapshot): string | null {
  const presence = snapshot.presence
  if (!presence?.background_target || !presence.target_id) return null
  if (ACTIVE_BACKGROUND_PRESENCE_STATES.has(presence.state)) return presence.target_id
  if (presence.state === 'released' && snapshot.subscription?.state === 'open') return presence.target_id
  return null
}

export function isCanonicalPointerUpdate(pointer: BrowserControlPointerUpdate | null | undefined): pointer is BrowserControlPointerUpdate & { basis_frame_id: string } {
  return Boolean(pointer?.coordinate_space === 'viewport_css' && pointer.basis_frame_id)
}

function sameEventScope(previous: BrowserControlPresenceEvent, next: BrowserControlPresenceEvent): boolean {
  return previous.browser_session_id === next.browser_session_id && (previous.action_id || '') === (next.action_id || '')
}

export function shouldIgnoreStaleBrowserControlEvent(
  snapshot: BrowserControlPresenceSnapshot,
  event: BrowserControlPresenceEvent,
): boolean {
  const comparable = event.type === 'browser_control_presence_update'
    ? snapshot.presence
    : event.type === 'browser_control_pointer_update'
      ? snapshot.pointer
      : event.type === 'browser_control_subscription_update'
        ? snapshot.subscription
        : snapshot.lifecycle
  if (!comparable) return false
  if (!sameEventScope(comparable, event)) return false
  if (typeof comparable.sequence !== 'number' || typeof event.sequence !== 'number') return false
  return event.sequence < comparable.sequence
}

export function reduceBrowserControlPresenceSnapshot(
  snapshot: BrowserControlPresenceSnapshot,
  event: BrowserControlPresenceEvent,
): BrowserControlPresenceSnapshot {
  if (shouldIgnoreStaleBrowserControlEvent(snapshot, event)) {
    return snapshot
  }
  const next: BrowserControlPresenceSnapshot = {
    ...snapshot,
    browserSessionId: event.browser_session_id,
    lastEventId: event.event_id,
  }
  if (event.type === 'browser_control_presence_update') {
    next.presence = event
  } else if (event.type === 'browser_control_pointer_update') {
    next.pointer = event
  } else if (event.type === 'browser_control_subscription_update') {
    next.subscription = event
  } else {
    next.lifecycle = event
    const trace = [event, ...snapshot.actionTrace.filter((item) => item.event_id !== event.event_id)].slice(0, 5)
    next.actionTrace = trace
  }
  return next
}

export function resolveBrowserControlOperatorSourceEvent(
  snapshot: BrowserControlPresenceSnapshot,
): BrowserControlEventCommon | null {
  const candidates = [
    snapshot.pointer,
    snapshot.lifecycle,
    snapshot.presence,
    ...snapshot.actionTrace,
  ]
  const verifiedOperatorEvent = newestBrowserControlEvent(candidates.filter(eventHasVerifiedOperatorId))
  if (verifiedOperatorEvent) return verifiedOperatorEvent

  const labelledOperatorEvent = newestBrowserControlEvent(candidates.filter(eventHasOperatorLabel))
  if (labelledOperatorEvent) return labelledOperatorEvent

  return newestBrowserControlEvent(candidates)
}

function buildAiInstanceIndex(aiInstances: readonly { id?: unknown; ai_instance_id?: unknown; visual_identity?: unknown }[]): Set<string> {
  return new Set(aiInstances.map((candidate) => getAIInstanceId(candidate)).filter((value): value is string => Boolean(value)))
}

function resolveVerifiedIdentity(
  aiInstanceId: string | null | undefined,
  aiInstances: readonly { id?: unknown; ai_instance_id?: unknown; visual_identity?: unknown }[],
): AiVisualIdentity | null {
  const normalizedId = asNonEmptyText(aiInstanceId)
  if (!normalizedId) return null
  const matched = aiInstances.find((candidate) => getAIInstanceId(candidate) === normalizedId)
  return matched ? resolveAiVisualIdentity(matched) : null
}

export function resolveSurfacePresenceIdentity(
  presence: BrowserControlPresenceUpdate | null | undefined,
  aiInstances: readonly { id?: unknown; ai_instance_id?: unknown; visual_identity?: unknown }[] = [],
): ResolvedPresenceIdentity {
  if (!presence) {
    return { identity: null, source: 'neutral', aiInstanceId: null }
  }
  const knownAiIds = buildAiInstanceIndex(aiInstances)
  const boundAiId = asNonEmptyText(presence.bound_ai_id)
  if (boundAiId && knownAiIds.has(boundAiId)) {
    const identity = resolveVerifiedIdentity(boundAiId, aiInstances)
    if (identity) {
      return { identity, source: 'bound_ai_id', aiInstanceId: boundAiId }
    }
  }
  const semanticOwnerId = asNonEmptyText(presence.semantic_owner_id)
  if (
    presence.authority_owner_kind === 'ai_owned' &&
    semanticOwnerId &&
    knownAiIds.has(semanticOwnerId)
  ) {
    const identity = resolveVerifiedIdentity(semanticOwnerId, aiInstances)
    if (identity) {
      return { identity, source: 'semantic_owner_id', aiInstanceId: semanticOwnerId }
    }
  }
  return { identity: null, source: 'neutral', aiInstanceId: null }
}

export function resolveOperatorPresenceIdentity(
  event: Pick<BrowserControlEventCommon, 'operator_kind' | 'operator_ai_id'> | null | undefined,
  aiInstances: readonly { id?: unknown; ai_instance_id?: unknown; visual_identity?: unknown }[] = [],
): ResolvedPresenceIdentity {
  if (!event) {
    return { identity: null, source: 'neutral', aiInstanceId: null }
  }
  if (event.operator_kind === 'system') {
    return { identity: null, source: 'system', aiInstanceId: null }
  }
  if (event.operator_kind !== 'ai') {
    return { identity: null, source: 'neutral', aiInstanceId: null }
  }
  const operatorAiId = asNonEmptyText(event.operator_ai_id)
  if (!operatorAiId) {
    return { identity: null, source: 'neutral', aiInstanceId: null }
  }
  const identity = resolveVerifiedIdentity(operatorAiId, aiInstances)
  if (!identity) {
    return { identity: null, source: 'neutral', aiInstanceId: null }
  }
  return { identity, source: 'operator_ai_id', aiInstanceId: operatorAiId }
}
