import { toRenderableProfileImageUrl } from '../../../utils/profileImageGuard'
import { extractMessageIdentity, type AIIdentityLike } from './actorIdentity'
import type { SessionSubscriptionSummary } from './sessionSubscriptions'

export type ChatSessionOwnerIdentitySource = 'session' | 'subscription' | 'message_actor' | 'current_ai' | 'unknown'

export interface ChatSessionOwnerIdentity {
  aiInstanceId: string | null
  aiName: string | null
  profileImageUrl: string | null
  source: ChatSessionOwnerIdentitySource
  explicit: boolean
}

interface SessionOwnerRecord {
  [key: string]: unknown
}

export interface ChatSessionOwnerMessageLike {
  role?: unknown
  metadata?: unknown
}

export interface ResolveChatSessionOwnerIdentityOptions {
  session?: SessionOwnerRecord | null
  subscription?: SessionSubscriptionSummary | null
  currentAI?: AIIdentityLike | null
  aiInstances?: AIIdentityLike[] | null
  messages?: ChatSessionOwnerMessageLike[] | null
}

const SESSION_AI_ID_KEYS = [
  'ai_instance_id',
  'aiInstanceId',
  'target_ai_instance_id',
  'targetAiInstanceId',
  'target_ai_id',
  'targetAiId',
  'bound_ai_instance_id',
  'boundAiInstanceId',
  'bound_ai_id',
  'boundAiId',
  'owner_ai_instance_id',
  'ownerAiInstanceId',
]

const SESSION_AI_NAME_KEYS = [
  'ai_name',
  'aiName',
  'target_ai_name',
  'targetAiName',
  'bound_ai_name',
  'boundAiName',
  'owner_ai_name',
  'ownerAiName',
]

const SESSION_AI_PROFILE_KEYS = [
  'profile_image_url',
  'profileImageUrl',
  'ai_profile_image_url',
  'aiProfileImageUrl',
  'target_ai_profile_image_url',
  'targetAiProfileImageUrl',
  'bound_ai_profile_image_url',
  'boundAiProfileImageUrl',
  'owner_ai_profile_image_url',
  'ownerAiProfileImageUrl',
]

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function pickFirstText(record: SessionOwnerRecord | null | undefined, keys: string[]): string {
  if (!record) return ''
  for (const key of keys) {
    const value = normalizeText(record[key])
    if (value) return value
  }
  return ''
}

function getAIInstanceMeta(
  aiInstances: AIIdentityLike[] | null | undefined,
  aiInstanceId: string | null | undefined,
): AIIdentityLike | null {
  const normalizedId = normalizeText(aiInstanceId)
  if (!normalizedId || !Array.isArray(aiInstances)) return null
  return aiInstances.find((candidate) => normalizeText(candidate?.ai_instance_id) === normalizedId) || null
}

function resolveWithMeta(
  aiInstanceId: string | null | undefined,
  aiName: string | null | undefined,
  profileImageUrl: string | null | undefined,
  source: ChatSessionOwnerIdentitySource,
  explicit: boolean,
  aiInstances: AIIdentityLike[] | null | undefined,
): ChatSessionOwnerIdentity {
  const normalizedId = normalizeText(aiInstanceId) || null
  const meta = getAIInstanceMeta(aiInstances, normalizedId)
  const normalizedName = normalizeText(aiName) || normalizeText(meta?.name) || null
  const normalizedProfileImage = meta
    ? toRenderableProfileImageUrl(meta.profile_image_url)
    : toRenderableProfileImageUrl(profileImageUrl)

  return {
    aiInstanceId: normalizedId,
    aiName: normalizedName,
    profileImageUrl: normalizedProfileImage,
    source,
    explicit,
  }
}

function resolveFromSession(
  session: SessionOwnerRecord | null | undefined,
  aiInstances: AIIdentityLike[] | null | undefined,
): ChatSessionOwnerIdentity | null {
  const aiInstanceId = pickFirstText(session, SESSION_AI_ID_KEYS)
  if (!aiInstanceId) return null
  return resolveWithMeta(
    aiInstanceId,
    pickFirstText(session, SESSION_AI_NAME_KEYS),
    pickFirstText(session, SESSION_AI_PROFILE_KEYS),
    'session',
    true,
    aiInstances,
  )
}

function resolveFromSubscription(
  subscription: SessionSubscriptionSummary | null | undefined,
  aiInstances: AIIdentityLike[] | null | undefined,
): ChatSessionOwnerIdentity | null {
  const aiInstanceId = normalizeText(subscription?.aiInstanceId)
  if (!aiInstanceId) return null
  return resolveWithMeta(
    aiInstanceId,
    subscription?.aiName || null,
    subscription?.profileImageUrl || null,
    'subscription',
    true,
    aiInstances,
  )
}

function resolveFromMessages(
  messages: ChatSessionOwnerMessageLike[] | null | undefined,
  aiInstances: AIIdentityLike[] | null | undefined,
): ChatSessionOwnerIdentity | null {
  if (!Array.isArray(messages) || messages.length === 0) return null

  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const identity = extractMessageIdentity(messages[index]?.metadata)
    const actor = identity.actor
    if (actor?.kind !== 'resident_ai') continue
    const actorId = normalizeText(actor.id)
    if (!actorId) continue
    return resolveWithMeta(
      actorId,
      actor.name || null,
      null,
      'message_actor',
      true,
      aiInstances,
    )
  }

  return null
}

export function resolveChatSessionOwnerIdentity({
  session,
  subscription,
  currentAI,
  aiInstances,
  messages,
}: ResolveChatSessionOwnerIdentityOptions): ChatSessionOwnerIdentity {
  const explicitOwner =
    resolveFromSession(session, aiInstances) ||
    resolveFromSubscription(subscription, aiInstances) ||
    resolveFromMessages(messages, aiInstances)

  if (explicitOwner) return explicitOwner

  const currentAIId = normalizeText(currentAI?.ai_instance_id)
  if (currentAIId) {
    return resolveWithMeta(
      currentAIId,
      currentAI?.name || null,
      currentAI?.profile_image_url || null,
      'current_ai',
      false,
      aiInstances,
    )
  }

  return {
    aiInstanceId: null,
    aiName: null,
    profileImageUrl: null,
    source: 'unknown',
    explicit: false,
  }
}
