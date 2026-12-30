import type { MessageMetadata } from '../utils/messageHelpers'
import type { MessageActor } from '../utils/actorIdentity'

export type ActorInputPresentationKind = 'worker_fact' | 'goal_continuation'

export interface ActorInputPresentation {
  kind: ActorInputPresentationKind
  label: string
  accessibleName: string
  actorName: string
  profileImage?: string
}

export interface ResolveActorInputPresentationOptions {
  role: 'user' | 'assistant' | 'system'
  content: unknown
  metadata?: MessageMetadata
  actor: MessageActor | null
  currentAIId?: string
  currentAIName?: string
  currentAIProfileImage?: string
  aiNamesById?: Record<string, string>
  aiProfileImagesById?: Record<string, string>
  toRenderableProfileImageUrl: (value?: string | null) => string | null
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

function normalizeToken(value: unknown): string {
  return asNonEmptyString(value)?.toLowerCase() || ''
}

function contentText(content: unknown): string {
  if (typeof content === 'string') return content
  if (!content) return ''
  const parts = Array.isArray(content) ? content : [content]
  return parts
    .map((part) => {
      if (typeof part === 'string') return part
      const record = asRecord(part)
      return typeof record?.text === 'string' ? record.text : ''
    })
    .join('\n')
}

function hasGoalContinuationContentMarker(content: unknown): boolean {
  const normalized = contentText(content).trimStart()
  if (!normalized) return false
  const withoutHistoryActor = normalized.replace(
    /^\[history_actor\b[^\]\r\n]*\]\s*/i,
    ''
  )
  return /^\[Goal (?:continuation|continuity reminder)\](?:\s|$)/i.test(withoutHistoryActor)
}

function resolveWorkerFactPresentation(
  options: ResolveActorInputPresentationOptions
): ActorInputPresentation | null {
  if (options.role !== 'user' || options.actor?.kind !== 'worker_fact') return null

  const metadata = options.metadata as Record<string, unknown> | undefined
  const continuation = asRecord(metadata?.worker_fact_terminal_parent_continuation)
  const workerIdentity = asRecord(continuation?.worker_identity)
  const workerAIId = asNonEmptyString(workerIdentity?.id)
    || asNonEmptyString(continuation?.worker_ai_instance_id)
  const actorName = asNonEmptyString(workerIdentity?.name)
    || (workerAIId ? options.aiNamesById?.[workerAIId] : undefined)
    || 'Delegated worker'
  const explicitProfile = asNonEmptyString(workerIdentity?.profile_image_url)
  const mappedProfile = workerAIId ? options.aiProfileImagesById?.[workerAIId] : undefined
  const profileImage = options.toRenderableProfileImageUrl(explicitProfile || mappedProfile)

  return {
    kind: 'worker_fact',
    label: 'Worker result input',
    accessibleName: 'worker result actor input',
    actorName,
    ...(profileImage ? { profileImage } : {}),
  }
}

function hasStructuredGoalContinuationMetadata(metadata: MessageMetadata | undefined): boolean {
  if (!metadata) return false
  const record = metadata as Record<string, unknown>
  const source = normalizeToken(record.source)
  const rawGoalContinue = record.goal_continue
  return source === 'goal_continue'
    || source === 'goal_continuation'
    || Boolean(asRecord(rawGoalContinue))
    || record.goal_continuation === true
}

function resolveGoalContinuationPresentation(
  options: ResolveActorInputPresentationOptions
): ActorInputPresentation | null {
  if (options.role !== 'user' || options.actor?.kind !== 'resident_ai') return null

  const hasStructuredMetadata = hasStructuredGoalContinuationMetadata(options.metadata)
  const isLegacyPersistedProjection = options.actor.name === 'GoalFinalizationGate'
    && hasGoalContinuationContentMarker(options.content)
  if (!hasStructuredMetadata && !isLegacyPersistedProjection) return null

  const rawGoalContinue = asRecord(
    (options.metadata as Record<string, unknown> | undefined)?.goal_continue
  )
  const actorAIId = asNonEmptyString(options.actor.id)
  const goalAIId = actorAIId
    || asNonEmptyString(rawGoalContinue?.target_ai_instance_id)
    || asNonEmptyString(rawGoalContinue?.ai_instance_id)
    || options.currentAIId
  const mappedName = goalAIId ? options.aiNamesById?.[goalAIId] : undefined
  const currentName = goalAIId === options.currentAIId
    ? asNonEmptyString(options.currentAIName)
    : undefined
  const actorName = mappedName
    || currentName
    || (options.actor.name !== 'GoalFinalizationGate' ? options.actor.name : undefined)
    || 'AI'
  const mappedProfile = goalAIId ? options.aiProfileImagesById?.[goalAIId] : undefined
  const currentProfile = !goalAIId || goalAIId === options.currentAIId
    ? options.currentAIProfileImage
    : undefined
  const profileImage = options.toRenderableProfileImageUrl(mappedProfile || currentProfile)

  return {
    kind: 'goal_continuation',
    label: 'Goal continuation',
    accessibleName: 'goal continuation actor input',
    actorName,
    ...(profileImage ? { profileImage } : {}),
  }
}

const RESOLVERS = [
  resolveWorkerFactPresentation,
  resolveGoalContinuationPresentation,
] as const

export function resolveActorInputPresentation(
  options: ResolveActorInputPresentationOptions
): ActorInputPresentation | null {
  for (const resolve of RESOLVERS) {
    const presentation = resolve(options)
    if (presentation) return presentation
  }
  return null
}
