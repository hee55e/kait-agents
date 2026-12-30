import type { SessionPlanningProjection } from '../../../../api/conversationCorpus.contract'

interface PlanningProjectionFreshness {
  updatedAt: number
  goalVersion: number
  pulseVersion: number
  planVersion: number
}

function toFiniteNumber(value: unknown): number {
  const parsed = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(parsed) ? parsed : -1
}

function toTimestamp(value: unknown): number {
  if (typeof value !== 'string' || !value.trim()) return 0
  const parsed = Date.parse(value)
  return Number.isFinite(parsed) ? parsed : 0
}

function recordValue(record: unknown, key: string): unknown {
  if (!record || typeof record !== 'object' || Array.isArray(record)) return undefined
  return (record as Record<string, unknown>)[key]
}

export function planningProjectionFreshness(
  projection: SessionPlanningProjection | null | undefined,
): PlanningProjectionFreshness {
  if (!projection) {
    return { updatedAt: 0, goalVersion: -1, pulseVersion: -1, planVersion: -1 }
  }

  const plan = projection.plan_status_projection
  const goal = projection.goal
  return {
    updatedAt: Math.max(
      toTimestamp(projection.updated_at),
      toTimestamp(plan?.updated_at),
      toTimestamp(recordValue(goal, 'updated_at')),
    ),
    goalVersion: Math.max(
      toFiniteNumber(projection.goal_version),
      toFiniteNumber(recordValue(goal, 'version')),
    ),
    pulseVersion: toFiniteNumber(recordValue(plan?.pulse, 'version')),
    planVersion: Math.max(
      toFiniteNumber(plan?.version),
      toFiniteNumber(plan?.plan_id),
    ),
  }
}

export function compareSessionPlanningProjectionFreshness(
  left: SessionPlanningProjection | null | undefined,
  right: SessionPlanningProjection | null | undefined,
): number {
  const leftFreshness = planningProjectionFreshness(left)
  const rightFreshness = planningProjectionFreshness(right)
  const leftTuple = [
    leftFreshness.updatedAt,
    leftFreshness.goalVersion,
    leftFreshness.pulseVersion,
    leftFreshness.planVersion,
  ]
  const rightTuple = [
    rightFreshness.updatedAt,
    rightFreshness.goalVersion,
    rightFreshness.pulseVersion,
    rightFreshness.planVersion,
  ]

  for (let index = 0; index < leftTuple.length; index += 1) {
    if (leftTuple[index] !== rightTuple[index]) return leftTuple[index] - rightTuple[index]
  }
  return 0
}

function hasOwn(record: SessionPlanningProjection, key: keyof SessionPlanningProjection): boolean {
  return Object.prototype.hasOwnProperty.call(record, key)
}

function mergeIndependentPlanningDomains(
  existing: SessionPlanningProjection,
  incoming: SessionPlanningProjection,
): SessionPlanningProjection {
  const incomingStatus = typeof incoming.status === 'string' ? incoming.status.trim().toLowerCase() : ''
  const explicitlyEmpty = incomingStatus === 'empty'
  const goalExplicitlyAbsent = explicitlyEmpty || incoming.goal_found === false
  const planExplicitlyAbsent = explicitlyEmpty || incoming.plan_found === false
  let merged: SessionPlanningProjection | null = null
  const preserve = <K extends keyof SessionPlanningProjection>(key: K) => {
    if (hasOwn(incoming, key) || !hasOwn(existing, key)) return
    if (!merged) merged = { ...incoming }
    merged[key] = existing[key] as SessionPlanningProjection[K]
  }

  // Plan and goal are independently updated projections. A newer plan pulse must
  // not erase a still-active goal merely because that pulse omitted goal fields,
  // and a goal lifecycle pulse must not erase the current plan body.
  if (!planExplicitlyAbsent) {
    preserve('plan_found')
    preserve('plan_status_projection')
  }

  if (!goalExplicitlyAbsent) {
    preserve('goal_found')
    preserve('goal')
    preserve('goal_action')
    preserve('goal_status')
    preserve('goal_id')
    preserve('objective')
    preserve('goal_version')
  }

  return merged || incoming
}

export function selectFresherSessionPlanningProjection(
  existing: SessionPlanningProjection | null | undefined,
  incoming: SessionPlanningProjection | null | undefined,
): SessionPlanningProjection | null {
  if (!incoming) return existing || null
  if (!existing) return incoming
  return compareSessionPlanningProjectionFreshness(incoming, existing) < 0
    ? existing
    : mergeIndependentPlanningDomains(existing, incoming)
}
