import { useMemo, useRef } from 'react'
import { toRenderableProfileImageUrl } from '../../../utils/profileImageGuard'

export type MessageActorKind =
  | 'owner_user'
  | 'resident_ai'
  | 'external_user'
  | 'worker_fact'
  | 'tool_result'

export interface MessageActor {
  kind: MessageActorKind
  id?: string
  account_id?: string
  name?: string
  origin?: string
}

export type MessagePayloadKind = 'summary_context'

export interface MessageIdentity {
  actor: MessageActor | null
  payloadKind?: MessagePayloadKind
  synthetic: boolean
}

export interface AIIdentityLike {
  ai_instance_id?: string | null
  profile_image_url?: string | null
  name?: string | null
}

const KIND_ALIASES: Record<string, MessageActorKind> = {
  user: 'owner_user',
  human: 'owner_user',
  account_owner: 'owner_user',
  self_user: 'owner_user',
  ai: 'resident_ai',
  assistant: 'resident_ai',
  agent: 'resident_ai',
  remote_user: 'external_user',
  peer_user: 'external_user',
  other_user: 'external_user',
  delegate_worker_fact: 'worker_fact',
  worker_result: 'worker_fact',
  worker_terminal: 'worker_fact',
  tool: 'tool_result',
  function: 'tool_result',
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

function asNonEmptyString(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : undefined
}

function normalizeActorKind(value: unknown): MessageActorKind | null {
  const raw = asNonEmptyString(value)?.toLowerCase()
  if (!raw) return null
  const normalized = KIND_ALIASES[raw] || raw
  if (
    normalized === 'owner_user' ||
    normalized === 'resident_ai' ||
    normalized === 'external_user' ||
    normalized === 'worker_fact' ||
    normalized === 'tool_result'
  ) {
    return normalized
  }
  return null
}

function normalizePayloadKind(value: unknown): MessagePayloadKind | undefined {
  const raw = asNonEmptyString(value)?.toLowerCase()
  if (raw === 'summary_context') return 'summary_context'
  return undefined
}

export function extractMessageActor(metadata: unknown): MessageActor | null {
  const meta = asRecord(metadata)
  if (!meta) return null
  const actorRaw = asRecord(meta.actor)
  if (!actorRaw) return null

  const kind = normalizeActorKind(actorRaw.kind ?? actorRaw.type)
  if (!kind) return null

  const actor: MessageActor = { kind }
  const id = asNonEmptyString(actorRaw.id ?? actorRaw.actor_id)
  if (id) actor.id = id
  const accountId = asNonEmptyString(actorRaw.account_id)
  if (accountId) actor.account_id = accountId
  const name = asNonEmptyString(actorRaw.name)
  if (name) actor.name = name
  const origin = asNonEmptyString(actorRaw.origin)
  if (origin) actor.origin = origin
  return actor
}

export function extractMessageIdentity(metadata: unknown): MessageIdentity {
  const meta = asRecord(metadata)
  const payloadKind = normalizePayloadKind(meta?.payload_kind)
  const synthetic = payloadKind === 'summary_context' || meta?.synthetic === true
  return {
    actor: extractMessageActor(metadata),
    payloadKind,
    synthetic,
  }
}

export function isSummaryContextMessage(metadata: unknown): boolean {
  return extractMessageIdentity(metadata).payloadKind === 'summary_context'
}

export function buildAIProfileImageMap(aiInstances: AIIdentityLike[] | null | undefined): Record<string, string> {
  const map: Record<string, string> = {}
  if (!Array.isArray(aiInstances)) return map
  aiInstances.forEach((item) => {
    const id = asNonEmptyString(item?.ai_instance_id)
    if (!id) return
    const profile = toRenderableProfileImageUrl(item?.profile_image_url || undefined)
    if (!profile) return
    map[id] = profile
  })
  return map
}

export function buildAINameMap(aiInstances: AIIdentityLike[] | null | undefined): Record<string, string> {
  const map: Record<string, string> = {}
  if (!Array.isArray(aiInstances)) return map
  aiInstances.forEach((item) => {
    const id = asNonEmptyString(item?.ai_instance_id)
    if (!id) return
    const name = asNonEmptyString(item?.name)
    if (!name) return
    map[id] = name
  })
  return map
}

function areStringMapsEqual(previous: Record<string, string>, next: Record<string, string>): boolean {
  if (previous === next) return true
  const previousKeys = Object.keys(previous)
  const nextKeys = Object.keys(next)
  if (previousKeys.length !== nextKeys.length) return false
  for (const key of previousKeys) {
    if (previous[key] !== next[key]) return false
  }
  return true
}

function useStableAIIdentityMap(
  aiInstances: AIIdentityLike[] | null | undefined,
  buildMap: (items: AIIdentityLike[] | null | undefined) => Record<string, string>
): Record<string, string> {
  const stableMapRef = useRef<Record<string, string>>({})

  return useMemo(() => {
    const nextMap = buildMap(aiInstances)
    if (areStringMapsEqual(stableMapRef.current, nextMap)) {
      return stableMapRef.current
    }
    stableMapRef.current = nextMap
    return nextMap
  }, [aiInstances, buildMap])
}

export function useAIIdentityMaps(aiInstances: AIIdentityLike[] | null | undefined): {
  aiProfileImagesById: Record<string, string>
  aiNamesById: Record<string, string>
} {
  const aiProfileImagesById = useStableAIIdentityMap(aiInstances, buildAIProfileImageMap)
  const aiNamesById = useStableAIIdentityMap(aiInstances, buildAINameMap)

  return useMemo(
    () => ({ aiProfileImagesById, aiNamesById }),
    [aiNamesById, aiProfileImagesById]
  )
}
