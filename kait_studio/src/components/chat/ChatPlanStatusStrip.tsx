import clsx from 'clsx'
import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  CircleDashed,
  Loader2,
  Square,
  History,
  Paperclip,
  PauseCircle,
  PlayCircle,
  Target,
  Trash2,
} from 'lucide-react'
import { memo, useCallback, useEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { useTranslation } from '../../locales'
import { stableComparablePayloadSignature } from '../../utils/chatComparablePayload'
import useStore from '../../stores/useStore'
import type { SessionPlanningProjection } from '../../api/conversationCorpus.contract'
import { resolveFilePathViewportOpenTarget } from '../viewport/filePathViewportOpenTarget'
import { applyViewportScopeState } from './core/viewportScope'
import { useResolveChatViewportScopeForOpen } from './ChatRuntimeScopeContext'
import type {
  GoalLifecycleAction,
  GoalLifecycleIntent,
  GoalLifecycleProjectionOverride,
} from './goalLifecycleProjection'
import {
  buildMetrics,
  buildParsedPlanRequestView,
  buildParsedPlanView,
  isDisplayableGoalAction,
  isPlanToolBlock,
  resolveVisualTone,
  titleCaseFromToolName,
  type ParsedPlanView,
  type PlanStep,
  type PlanTodo,
  type PlanToolBlock,
} from './blocks/tool_call/PlanModel'

export type {
  GoalLifecycleAction,
  GoalLifecycleIntent,
  GoalLifecycleProjectionOverride,
} from './goalLifecycleProjection'

interface ChatPlanStatusStripProps {
  messages?: Array<{ blocks?: unknown; isStreaming?: unknown }> | null
  surfaceMode?: 'panel' | 'full' | 'mini'
  className?: string
  goalLifecycleOverride?: GoalLifecycleProjectionOverride | null
  livePlanningProjection?: SessionPlanningProjection | null
  onGoalLifecycleAction?: (intent: GoalLifecycleIntent) => void
  projectionKey?: string | null
}

interface PlanHistoryEntry {
  id: string
  title: string
  operation: string
  summary: string
  scope?: string
  stepCount: number
  todoCount: number
  goalLabel: string | null
  goalCycleCount: number
  tone: 'running' | 'done' | 'error' | 'interrupted'
}

interface ResolvedPlanProjection {
  block: PlanToolBlock
  title: string
  operation: string
  scope?: string
  parsed: ParsedPlanView
  steps: PlanStep[]
  todos: PlanTodo[]
  activeStepIndex: number
  activeStep: PlanStep | null
  completedCount: number
  totalCount: number
  percent: number
  tone: 'running' | 'done' | 'error' | 'interrupted'
  isUsingToolCallBody: boolean
  sourceLabel: string
  goalLabel: string | null
  goalId?: string
  goalStatus?: string
  goalCycleCount: number
  goalRefs?: string[]
  isGoalActive: boolean
  refsCount: number
  sourceIndex: number
  isStreamingMessage: boolean
}

function collectMessageBlocks(messages?: ChatPlanStatusStripProps['messages']): unknown[] {
  if (!Array.isArray(messages) || messages.length === 0) return []
  const blocks: unknown[] = []

  messages.forEach((message) => {
    if (Array.isArray(message?.blocks)) {
      blocks.push(...message.blocks)
    }
  })

  return blocks
}

function isActionablePlanStep(step: PlanStep | undefined): boolean {
  return Boolean(step && (step.status === 'pending' || step.status === 'in_progress' || step.status === 'failed'))
}

function resolveActiveStepIndex(steps: PlanStep[], currentStepIndex: number | undefined, isUsingToolCallBody: boolean): number {
  if (typeof currentStepIndex === 'number' && currentStepIndex >= 0 && currentStepIndex < steps.length) {
    const currentStep = steps[currentStepIndex]
    if (isActionablePlanStep(currentStep)) return currentStepIndex
  }

  const inProgressIndex = steps.findIndex((step) => step.status === 'in_progress')
  if (inProgressIndex >= 0) return inProgressIndex
  const pendingIndex = steps.findIndex((step) => step.status === 'pending' || step.status === 'failed')
  if (pendingIndex >= 0) return pendingIndex
  return isUsingToolCallBody && steps.length > 0 && steps.some(isActionablePlanStep) ? 0 : -1
}

interface PlanBodySource {
  block: PlanToolBlock
  parsed: ParsedPlanView
  requestView: ReturnType<typeof buildParsedPlanRequestView>
  steps: PlanStep[]
  todos: PlanTodo[]
  hasBody: boolean
  isUsingToolCallBody: boolean
  title: string
  operation: string
  scope?: string
  currentStepIndex?: number
  sourceIndex: number
  isStreamingMessage: boolean
}

const planSourceSignatureCache = new WeakMap<PlanToolBlock, string>()

function buildPlanSourceSignatureFromSource(source: PlanBodySource): string {
  return stableComparablePayloadSignature({
    parsed: source.parsed,
    requestView: source.requestView,
    steps: source.steps,
    todos: source.todos,
    hasBody: source.hasBody,
    isUsingToolCallBody: source.isUsingToolCallBody,
    title: source.title,
    operation: source.operation,
    scope: source.scope,
    currentStepIndex: source.currentStepIndex,
    sourceIndex: source.sourceIndex,
    isStreamingMessage: source.isStreamingMessage,
  })
}

function buildPlanSourceSignature(block: PlanToolBlock, sourceIndex: number, isStreamingMessage: boolean): string {
  return buildPlanSourceSignatureFromSource(resolvePlanBodySource(block, sourceIndex, isStreamingMessage))
}

function rememberPlanSourceSignature(source: PlanBodySource): void {
  planSourceSignatureCache.set(source.block, buildPlanSourceSignatureFromSource(source))
}

function rememberPlanSourceSignatures(sources: PlanBodySource[]): void {
  sources.forEach(rememberPlanSourceSignature)
}

function resolvePlanBodySource(block: PlanToolBlock, sourceIndex: number, isStreamingMessage = false): PlanBodySource {
  const parsed = buildParsedPlanView(block.result, block.toolName)
  const requestView = buildParsedPlanRequestView(block)
  const hasResultPlanBody = parsed.steps.length > 0 || parsed.todos.length > 0
  const steps = hasResultPlanBody ? parsed.steps : requestView.steps
  const todos = hasResultPlanBody ? parsed.todos : requestView.todos
  const isUsingToolCallBody = !parsed.error && !hasResultPlanBody && (steps.length > 0 || todos.length > 0)
  const title = isUsingToolCallBody && requestView.title ? requestView.title : parsed.title
  const operation = parsed.operation === titleCaseFromToolName(block.toolName) && requestView.operation
    ? requestView.operation
    : (parsed.operation || requestView.operation || titleCaseFromToolName(block.toolName))

  return {
    block,
    parsed,
    requestView,
    steps,
    todos,
    hasBody: steps.length > 0 || todos.length > 0,
    isUsingToolCallBody,
    title,
    operation,
    scope: parsed.scope || requestView.scope,
    currentStepIndex: parsed.currentStepIndex ?? requestView.currentStepIndex,
    sourceIndex,
    isStreamingMessage,
  }
}

function normalizeProjectionState(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function resolveLivePlanningProjectionBlockState(
  projection: SessionPlanningProjection
): Pick<PlanToolBlock, 'status' | 'completed'> {
  const projectionStatus = normalizeProjectionState(projection.status)
  const planProjection = projection.plan_status_projection
  const planStatus = normalizeProjectionState(planProjection?.status)
  const pulse = planProjection?.pulse
  const pulseState = pulse && typeof pulse === 'object' && !Array.isArray(pulse)
    ? normalizeProjectionState((pulse as Record<string, unknown>).state)
    : ''
  const progress = planProjection?.progress
  const completed = progress && typeof progress === 'object' && !Array.isArray(progress)
    ? Number((progress as Record<string, unknown>).completed)
    : NaN
  const total = progress && typeof progress === 'object' && !Array.isArray(progress)
    ? Number((progress as Record<string, unknown>).total)
    : NaN
  const percent = progress && typeof progress === 'object' && !Array.isArray(progress)
    ? Number((progress as Record<string, unknown>).percent)
    : NaN

  if (projectionStatus === 'empty' && projection.goal_found !== true) {
    return { status: 'completed', completed: true }
  }
  if (['error', 'failed', 'blocked'].includes(projectionStatus) || ['error', 'failed', 'blocked'].includes(planStatus)) {
    return { status: 'error', completed: true }
  }
  if (
    ['done', 'complete', 'completed', 'idle', 'stable'].includes(projectionStatus) ||
    ['done', 'complete', 'completed', 'idle', 'stable'].includes(planStatus) ||
    ['done', 'complete', 'completed', 'idle', 'stable'].includes(pulseState) ||
    (Number.isFinite(total) && total > 0 && Number.isFinite(completed) && completed >= total) ||
    (Number.isFinite(percent) && percent >= 100)
  ) {
    return { status: 'completed', completed: true }
  }

  return { status: 'running', completed: false }
}

function isAuthoritativeLivePlanAbsence(
  projection?: SessionPlanningProjection | null
): boolean {
  if (!projection || typeof projection !== 'object') return false
  const status = normalizeProjectionState(projection.status)
  return projection.plan_found === false || status === 'empty'
}

function isAuthoritativeLivePlanningTombstone(
  projection?: SessionPlanningProjection | null
): boolean {
  return isAuthoritativeLivePlanAbsence(projection) && projection?.goal_found === false
}

function buildLivePlanningProjectionBlock(projection?: SessionPlanningProjection | null): PlanToolBlock | null {
  if (!projection || typeof projection !== 'object') return null
  if (isAuthoritativeLivePlanningTombstone(projection)) return null
  if (projection.status === 'empty' && !projection.plan_status_projection && !projection.goal) return null
  const blockState = resolveLivePlanningProjectionBlockState(projection)
  return {
    type: 'tool_call',
    toolName: 'plan',
    status: blockState.status,
    completed: blockState.completed,
    result: projection,
  }
}

function resolveLivePlanBodySource(projection?: SessionPlanningProjection | null): PlanBodySource | null {
  const block = buildLivePlanningProjectionBlock(projection)
  return block ? resolvePlanBodySource(block, Number.MAX_SAFE_INTEGER) : null
}

function parseProjectionTime(value?: string): number {
  if (!value) return 0
  const parsed = Date.parse(value)
  return Number.isFinite(parsed) ? parsed : 0
}

function projectionFreshnessTuple(projection: ResolvedPlanProjection | null): [number, number, number, number] {
  if (!projection) return [0, -1, 0, -1]
  const version = Math.max(
    projection.parsed.projectionPulseVersion ?? -1,
    projection.parsed.version ?? -1
  )
  return [
    parseProjectionTime(projection.parsed.projectionUpdatedAt),
    version,
    projection.isStreamingMessage ? 1 : 0,
    projection.sourceIndex,
  ]
}

function compareProjectionFreshness(
  left: ResolvedPlanProjection | null,
  right: ResolvedPlanProjection | null
): number {
  const leftTuple = projectionFreshnessTuple(left)
  const rightTuple = projectionFreshnessTuple(right)
  for (let index = 0; index < leftTuple.length; index += 1) {
    if (leftTuple[index] !== rightTuple[index]) return leftTuple[index] - rightTuple[index]
  }
  return 0
}

function isGoalFinalityProjection(projection: ResolvedPlanProjection | null): boolean {
  if (!projection) return false
  const normalizedAction = projection.parsed.goalAction?.trim().toLowerCase()
  const normalizedStatus = projection.goalStatus?.trim().toLowerCase()
  return Boolean(
    normalizedAction && ['complete', 'completed', 'clear', 'cleared', 'pause', 'paused', 'block', 'blocked', 'budget_limited', 'failed'].includes(normalizedAction)
  ) || isClosedGoalStatus(normalizedStatus)
}

function shouldPreferMessageGoalFinality(
  messageProjection: ResolvedPlanProjection | null,
  liveProjection: ResolvedPlanProjection | null
): boolean {
  if (!messageProjection || !liveProjection) return false
  if (!isGoalFinalityProjection(messageProjection)) return false
  if (!liveProjection.isGoalActive) return false

  const messageGoalId = messageProjection.goalId?.trim()
  const liveGoalId = liveProjection.goalId?.trim()
  if (messageGoalId && liveGoalId) return messageGoalId === liveGoalId

  const messageGoalLabel = messageProjection.goalLabel?.trim()
  const liveGoalLabel = liveProjection.goalLabel?.trim()
  if (messageGoalLabel && liveGoalLabel) return messageGoalLabel === liveGoalLabel

  return Boolean(messageGoalId || messageGoalLabel)
}

function selectLatestBasePlanProjection(
  liveProjection: ResolvedPlanProjection | null,
  messageProjection: ResolvedPlanProjection | null
): ResolvedPlanProjection | null {
  if (!liveProjection) return messageProjection
  if (!messageProjection) return liveProjection
  if (shouldPreferMessageGoalFinality(messageProjection, liveProjection)) return messageProjection
  return compareProjectionFreshness(messageProjection, liveProjection) > 0
    ? messageProjection
    : liveProjection
}

function collectPlanSources(messages?: ChatPlanStatusStripProps['messages']): PlanBodySource[] {
  if (!Array.isArray(messages) || messages.length === 0) return []
  const sources: PlanBodySource[] = []
  let blockIndex = 0

  messages.forEach((message) => {
    const blocks = Array.isArray(message?.blocks) ? message.blocks : []
    const isStreamingMessage = message?.isStreaming === true
    blocks.forEach((block) => {
      if (isPlanToolBlock(block)) {
        sources.push(resolvePlanBodySource(block, blockIndex, isStreamingMessage))
      }
      blockIndex += 1
    })
  })

  return sources
}

function collectPlanSourceSignatures(
  messages?: ChatPlanStatusStripProps['messages'],
  options?: { preferCached?: boolean }
): string[] {
  if (!Array.isArray(messages) || messages.length === 0) return []
  const signatures: string[] = []
  let blockIndex = 0

  messages.forEach((message) => {
    const blocks = Array.isArray(message?.blocks) ? message.blocks : []
    const isStreamingMessage = message?.isStreaming === true
    blocks.forEach((block) => {
      if (isPlanToolBlock(block)) {
        const cached = options?.preferCached ? planSourceSignatureCache.get(block) : undefined
        signatures.push(cached || buildPlanSourceSignature(block, blockIndex, isStreamingMessage))
      }
      blockIndex += 1
    })
  })

  return signatures
}

function areGoalLifecycleOverridesEqual(
  previous?: GoalLifecycleProjectionOverride | null,
  next?: GoalLifecycleProjectionOverride | null
): boolean {
  if (previous === next) return true
  if (!previous || !next) return false
  return (
    previous.goalAction === next.goalAction &&
    previous.goalId === next.goalId &&
    previous.goalStatus === next.goalStatus &&
    previous.objective === next.objective &&
    previous.removed === next.removed
  )
}

function areChatPlanStatusStripPropsEqual(
  previous: ChatPlanStatusStripProps,
  next: ChatPlanStatusStripProps
): boolean {
  if (
    previous.surfaceMode !== next.surfaceMode ||
    previous.className !== next.className ||
    previous.onGoalLifecycleAction !== next.onGoalLifecycleAction ||
    previous.projectionKey !== next.projectionKey ||
    previous.livePlanningProjection !== next.livePlanningProjection ||
    !areGoalLifecycleOverridesEqual(previous.goalLifecycleOverride, next.goalLifecycleOverride)
  ) return false
  const previousPlanSignatures = collectPlanSourceSignatures(previous.messages, { preferCached: true })
  const nextPlanSignatures = collectPlanSourceSignatures(next.messages)
  if (previousPlanSignatures.length !== nextPlanSignatures.length) return false

  for (let i = 0; i < previousPlanSignatures.length; i += 1) {
    if (previousPlanSignatures[i] !== nextPlanSignatures[i]) return false
  }

  return true
}

function isGoalSource(source: PlanBodySource): boolean {
  const hasRequestGoal = Boolean(
    source.requestView.objective ||
    source.requestView.goalStatus ||
    isDisplayableGoalAction(source.requestView.goalAction)
  )
  const hasGoalEvent = source.parsed.events.some((event) => event.toLowerCase().startsWith('goal_'))
  const hasGoalAction = isDisplayableGoalAction(source.parsed.goalAction)
  if (source.parsed.goalFound === false && !hasRequestGoal && !hasGoalEvent && !hasGoalAction) return false

  return Boolean(
    source.parsed.objective ||
    source.parsed.goalStatus ||
    hasGoalAction ||
    source.parsed.goalIncluded === true ||
    hasRequestGoal ||
    hasGoalEvent
  )
}

function isActiveGoalStatus(status?: string): boolean {
  const normalized = status?.trim().toLowerCase()
  if (!normalized) return false
  return ['active', 'running', 'resumed', 'resume'].includes(normalized)
}

function isClosedGoalStatus(status?: string): boolean {
  const normalized = status?.trim().toLowerCase()
  if (!normalized) return false
  return ['complete', 'completed', 'paused', 'blocked', 'budget_limited', 'cleared'].includes(normalized)
}

function isPlanClearSource(source: PlanBodySource): boolean {
  const operation = source.operation.trim().toLowerCase()
  return operation === 'clear' || source.parsed.events.some((event) => event.trim().toLowerCase() === 'plan_cleared')
}

function isGoalClearSource(source: PlanBodySource): boolean {
  const parsedAction = source.parsed.goalAction?.trim().toLowerCase()
  const requestAction = source.requestView.goalAction?.trim().toLowerCase()
  return (
    parsedAction === 'clear' ||
    requestAction === 'clear' ||
    source.parsed.events.some((event) => event.trim().toLowerCase() === 'goal_cleared')
  )
}

function applyPlanUpdateEvents(steps: PlanStep[], todos: PlanTodo[], parsed: ParsedPlanView): { steps: PlanStep[]; todos: PlanTodo[] } {
  let nextSteps = steps.map((step) => ({ ...step }))
  let nextTodos = todos.map((todo) => ({ ...todo }))

  parsed.events.forEach((event) => {
    const normalized = event.trim().toLowerCase()
    const completedStep = normalized.match(/^step_completed:(.+)$/)
    if (completedStep) {
      const stepId = completedStep[1]
      nextSteps = nextSteps.map((step) => step.id.toLowerCase() === stepId ? { ...step, status: 'completed' } : step)
      return
    }

    const autoAdvanced = normalized.match(/^auto_advanced:(.+)$/)
    if (autoAdvanced) {
      const stepId = autoAdvanced[1]
      nextSteps = nextSteps.map((step) => {
        if (step.id.toLowerCase() === stepId) return { ...step, status: 'in_progress' }
        return step.status === 'in_progress' ? { ...step, status: 'pending' } : step
      })
      return
    }

    const todoToggled = normalized.match(/^todo_toggled:(.+):(done|pending)$/)
    if (todoToggled) {
      const todoId = todoToggled[1]
      const done = todoToggled[2] === 'done'
      nextTodos = nextTodos.map((todo) => todo.id.toLowerCase() === todoId ? { ...todo, done } : todo)
    }
  })

  return { steps: nextSteps, todos: nextTodos }
}

function applyAggregatePlanMetrics(steps: PlanStep[], todos: PlanTodo[], parsed: ParsedPlanView): { steps: PlanStep[]; todos: PlanTodo[] } {
  const metrics = buildMetrics(parsed)
  let nextSteps = steps.map((step) => ({ ...step }))
  let nextTodos = todos.map((todo) => ({ ...todo }))

  if (metrics.stepTotal > 0 && metrics.stepTotal === nextSteps.length) {
    const completed = Math.max(0, Math.min(metrics.stepDone, nextSteps.length))
    nextSteps = nextSteps.map((step, index) => {
      if (index < completed) return { ...step, status: 'completed' }
      if (index === completed && completed < nextSteps.length) return { ...step, status: 'in_progress' }
      return { ...step, status: 'pending' }
    })
  }

  if (metrics.todoTotal > 0 && metrics.todoTotal === nextTodos.length) {
    const doneCount = Math.max(0, Math.min(metrics.todoDone, nextTodos.length))
    nextTodos = nextTodos.map((todo, index) => ({ ...todo, done: index < doneCount }))
  }

  return { steps: nextSteps, todos: nextTodos }
}

function hydratePlanBodyFromPartialUpdates(bodySource: PlanBodySource, laterSources: PlanBodySource[]): { steps: PlanStep[]; todos: PlanTodo[] } {
  let steps = bodySource.steps.map((step) => ({ ...step }))
  let todos = bodySource.todos.map((todo) => ({ ...todo }))

  laterSources.forEach((source) => {
    if (isPlanClearSource(source)) {
      steps = []
      todos = []
      return
    }

    if (source.hasBody) {
      steps = source.steps.map((step) => ({ ...step }))
      todos = source.todos.map((todo) => ({ ...todo }))
      return
    }

    const eventApplied = applyPlanUpdateEvents(steps, todos, source.parsed)
    const aggregateApplied = applyAggregatePlanMetrics(eventApplied.steps, eventApplied.todos, source.parsed)
    steps = aggregateApplied.steps
    todos = aggregateApplied.todos
  })

  return { steps, todos }
}

function normalizeRefList(refs: unknown): string[] {
  if (!Array.isArray(refs)) return []
  return refs.map((ref) => (typeof ref === 'string' ? ref.trim() : '')).filter(Boolean)
}

function dedupeRefs(refs: string[]): string[] {
  return Array.from(new Set(refs))
}

function countStepRefs(steps: PlanStep[]): number {
  return steps.reduce((count, step) => count + normalizeRefList(step.refs).length, 0)
}

function buildPlanProjectionFromSources(sources: PlanBodySource[]): ResolvedPlanProjection | null {
  if (sources.length === 0) return null

  const latestSource = sources[sources.length - 1]
  if (isPlanClearSource(latestSource)) return null

  const latestBodySource = [...sources].reverse().find((source) => source.hasBody)
  const bodySource = latestBodySource || latestSource
  const hydratedBody = bodySource.hasBody
    ? hydratePlanBodyFromPartialUpdates(bodySource, sources.filter((source) => source.sourceIndex > bodySource.sourceIndex))
    : { steps: latestSource.steps, todos: latestSource.todos }
  const hasHydratedFromPreviousBody = bodySource.sourceIndex !== latestSource.sourceIndex && bodySource.hasBody && !latestSource.hasBody
  const fallbackToolTitle = titleCaseFromToolName(latestSource.block.toolName)
  const latestTitleIsGeneric = latestSource.title === fallbackToolTitle || latestSource.title === 'Plan'
  const title = latestTitleIsGeneric && hasHydratedFromPreviousBody ? bodySource.title : latestSource.title
  const operation = latestSource.operation || bodySource.operation || fallbackToolTitle
  const currentStepIndex = latestSource.currentStepIndex ?? bodySource.currentStepIndex
  const mergedForMetrics = {
    ...latestSource.parsed,
    title,
    operation,
    scope: latestSource.scope || bodySource.scope,
    currentStepIndex,
    steps: hydratedBody.steps,
    todos: hydratedBody.todos,
    objective: latestSource.parsed.objective || latestSource.requestView.objective || bodySource.parsed.objective || bodySource.requestView.objective,
    goalStatus: latestSource.parsed.goalStatus || latestSource.requestView.goalStatus || bodySource.parsed.goalStatus || bodySource.requestView.goalStatus,
    goalAction: latestSource.parsed.goalAction || latestSource.requestView.goalAction || bodySource.parsed.goalAction || bodySource.requestView.goalAction,
  }
  const metrics = buildMetrics(mergedForMetrics)
  const tone = resolveVisualTone(latestSource.block, mergedForMetrics, metrics)
  const activeStepIndex = resolveActiveStepIndex(hydratedBody.steps, currentStepIndex, bodySource.isUsingToolCallBody)
  const completedCount = latestSource.parsed.projectionProgress?.completed ?? (metrics.stepDone + metrics.todoDone)
  const totalCount = latestSource.parsed.projectionProgress?.total ?? (metrics.stepTotal + metrics.todoTotal)
  const percent = latestSource.parsed.projectionProgress?.percent ?? (totalCount > 0 ? Math.round((completedCount / totalCount) * 100) : 0)
  const stepRefsCount = countStepRefs(hydratedBody.steps)

  const latestSourceHasAuthoritativeGoalAbsence =
    latestSource.parsed.projectionSource === 'plan_status_projection' && !isGoalSource(latestSource)
  const goalSources = latestSourceHasAuthoritativeGoalAbsence ? [] : sources.filter(isGoalSource)
  const latestGoalSource = [...goalSources].reverse()[0]
  const latestGoalParsed = latestGoalSource?.parsed
  const latestGoalRequest = latestGoalSource?.requestView
  const latestGoalCleared = latestGoalSource ? isGoalClearSource(latestGoalSource) : false
  const latestObjectiveSource = latestGoalCleared
    ? undefined
    : [...goalSources].reverse().find((source) => source.parsed.objective || source.requestView.objective)
  const latestObjectiveParsed = latestObjectiveSource?.parsed
  const latestObjectiveRequest = latestObjectiveSource?.requestView
  const goalObjective = latestGoalCleared
    ? undefined
    : latestGoalParsed?.objective || latestGoalRequest?.objective || latestObjectiveParsed?.objective || latestObjectiveRequest?.objective
  const goalLabel = goalObjective || null
  const explicitGoalCycleCount = latestGoalSource
    ? (
      latestGoalParsed?.goalCycleCount ||
      latestGoalRequest?.goalCycleCount ||
      0
    )
    : 0
  const goalSourceCount = goalSources.length
  const goalCycleCount = goalLabel ? (explicitGoalCycleCount || goalSourceCount || 1) : 0
  const goalId = latestGoalParsed?.goalId || latestGoalRequest?.goalId || latestObjectiveParsed?.goalId || latestObjectiveRequest?.goalId
  const goalStatus = latestGoalCleared
    ? 'cleared'
    : latestGoalParsed?.goalStatus || latestGoalRequest?.goalStatus || latestObjectiveParsed?.goalStatus || latestObjectiveRequest?.goalStatus
  const goalRefs = dedupeRefs([
    ...normalizeRefList(latestGoalParsed?.refs),
    ...normalizeRefList(latestGoalRequest?.refs),
    ...normalizeRefList(latestObjectiveParsed?.refs),
    ...normalizeRefList(latestObjectiveRequest?.refs),
  ])
  const goalTone = latestGoalSource ? resolveVisualTone(latestGoalSource.block, latestGoalSource.parsed, buildMetrics(latestGoalSource.parsed)) : tone
  const isGoalActive = Boolean(goalLabel) && (isActiveGoalStatus(goalStatus) || (!isClosedGoalStatus(goalStatus) && goalTone === 'running'))

  return {
    block: latestSource.block,
    title,
    operation,
    scope: mergedForMetrics.scope,
    parsed: mergedForMetrics,
    steps: hydratedBody.steps,
    todos: hydratedBody.todos,
    activeStepIndex,
    activeStep: activeStepIndex >= 0 ? hydratedBody.steps[activeStepIndex] || null : null,
    completedCount,
    totalCount,
    percent,
    tone,
    isUsingToolCallBody: bodySource.isUsingToolCallBody && latestSource.parsed.projectionSource !== 'plan_status_projection',
    sourceLabel: latestSource.parsed.error ? 'Plan blocked' : latestSource.parsed.projectionSource === 'plan_status_projection' ? 'Plan state synced' : tone === 'done' ? 'Plan stable' : tone === 'interrupted' ? 'Plan interrupted' : 'Plan updating',
    goalLabel,
    goalId,
    goalStatus,
    goalCycleCount,
    goalRefs: goalRefs.length > 0 ? goalRefs : undefined,
    isGoalActive,
    refsCount: stepRefsCount + goalRefs.length,
    sourceIndex: latestSource.sourceIndex,
    isStreamingMessage: latestSource.isStreamingMessage,
  }
}

const SESSION_PLAN_PROJECTION_CACHE_LIMIT = 64
const sessionPlanProjectionCache = new Map<string, ResolvedPlanProjection>()

function normalizeProjectionCacheKey(value: string | null | undefined): string | null {
  const normalized = typeof value === 'string' ? value.trim() : ''
  if (!normalized || normalized === 'no-session' || normalized === 'default') return null
  return normalized
}

function getCachedPlanProjection(cacheKey: string | null): ResolvedPlanProjection | null {
  if (!cacheKey) return null
  const projection = sessionPlanProjectionCache.get(cacheKey) || null
  if (projection) {
    sessionPlanProjectionCache.delete(cacheKey)
    sessionPlanProjectionCache.set(cacheKey, projection)
  }
  return projection
}

function setCachedPlanProjection(cacheKey: string | null, projection: ResolvedPlanProjection | null): void {
  if (!cacheKey) return
  if (!projection) {
    sessionPlanProjectionCache.delete(cacheKey)
    return
  }
  sessionPlanProjectionCache.delete(cacheKey)
  sessionPlanProjectionCache.set(cacheKey, projection)
  if (sessionPlanProjectionCache.size > SESSION_PLAN_PROJECTION_CACHE_LIMIT) {
    const oldestKey = sessionPlanProjectionCache.keys().next().value
    if (typeof oldestKey === 'string') sessionPlanProjectionCache.delete(oldestKey)
  }
}

function buildProjectionBodyFingerprint(projection: ResolvedPlanProjection | null): string {
  if (!projection) return ''
  const stepText = projection.steps.map((step) => step.text.trim()).filter(Boolean).join('|')
  const todoText = projection.todos.map((todo) => todo.text.trim()).filter(Boolean).join('|')
  return [projection.title.trim(), stepText, todoText, projection.totalCount].join('::')
}

function isRequestBodyOnlyRollbackCandidate(projection: ResolvedPlanProjection | null): boolean {
  if (!projection) return false
  return (
    projection.isUsingToolCallBody &&
    projection.totalCount > 0 &&
    projection.completedCount === 0 &&
    !projection.parsed.error
  )
}

function shouldRetainPreviousPlanProjection(
  previous: ResolvedPlanProjection | null,
  next: ResolvedPlanProjection | null
): boolean {
  if (!previous || !next) return false
  if (!isRequestBodyOnlyRollbackCandidate(next)) return false
  if (previous.completedCount <= 0 && previous.tone !== 'running') return false
  if (previous.totalCount !== next.totalCount) return false
  return buildProjectionBodyFingerprint(previous) === buildProjectionBodyFingerprint(next)
}

function applyGoalLifecycleOverride(
  projection: ResolvedPlanProjection,
  override?: GoalLifecycleProjectionOverride | null
): ResolvedPlanProjection | null {
  if (!override) return projection

  const overrideGoalId = override.goalId?.trim()
  const projectionGoalId = projection.goalId?.trim()
  if (overrideGoalId && projectionGoalId && overrideGoalId !== projectionGoalId) {
    return projection
  }

  if (override.removed) {
    const goalStatus = override.goalStatus || 'cleared'
    const nextProjection: ResolvedPlanProjection = {
      ...projection,
      parsed: {
        ...projection.parsed,
        goalAction: override.goalAction || projection.parsed.goalAction,
        goalStatus,
        goalId: override.goalId || projection.goalId,
        objective: undefined,
        goalIncluded: false,
      },
      goalLabel: null,
      goalId: undefined,
      goalStatus,
      goalCycleCount: 0,
      isGoalActive: false,
      goalRefs: undefined,
      refsCount: projection.refsCount - normalizeRefList(projection.goalRefs).length,
    }

    if (
      nextProjection.steps.length === 0 &&
      nextProjection.todos.length === 0 &&
      nextProjection.totalCount === 0 &&
      !nextProjection.activeStep
    ) {
      return null
    }

    return nextProjection
  }

  const goalStatus = override.goalStatus || projection.goalStatus
  const goalLabel = override.objective || projection.goalLabel
  if (!goalLabel && !goalStatus) return projection

  return {
    ...projection,
    parsed: {
      ...projection.parsed,
      goalAction: override.goalAction || projection.parsed.goalAction,
      goalStatus,
      goalId: override.goalId || projection.goalId,
      objective: goalLabel || projection.parsed.objective,
      goalIncluded: Boolean(goalLabel),
    },
    goalLabel: goalLabel || projection.goalLabel,
    goalId: override.goalId || projection.goalId,
    goalStatus,
    isGoalActive: Boolean(goalLabel || projection.goalLabel) && isActiveGoalStatus(goalStatus),
  }
}

function buildPlanHistoryEntries(sources: PlanBodySource[]): PlanHistoryEntry[] {
  return sources.map((source, index) => {
    const mergedForMetrics = {
      ...source.parsed,
      steps: source.steps,
      todos: source.todos,
    }
    const metrics = buildMetrics(mergedForMetrics)
    const goalLabel = source.parsed.objective || source.requestView.objective || null
    const goalCycleCount = source.parsed.goalCycleCount || source.requestView.goalCycleCount || (goalLabel ? index + 1 : 0)
    const summary = source.parsed.message || source.parsed.events[0] || source.operation || 'Plan update'
    const tone = resolveVisualTone(source.block, mergedForMetrics, metrics)

    return {
      id: `${source.sourceIndex}-${source.operation}-${index}`,
      title: source.title,
      operation: source.operation,
      summary,
      scope: source.scope,
      stepCount: source.steps.length || metrics.stepTotal,
      todoCount: source.todos.length || metrics.todoTotal,
      goalLabel,
      goalCycleCount,
      tone,
    }
  })
}

function PlanHistoryPanel({
  entries,
  selectedId,
  onSelect,
}: {
  entries: PlanHistoryEntry[]
  selectedId: string | null
  onSelect: (id: string) => void
}) {
  const { t } = useTranslation()

  if (entries.length === 0) return null

  const selected = entries.find((entry) => entry.id === selectedId) || entries[entries.length - 1]

  return (
    <div className="chat-plan-history-panel border-t border-ide-border px-2.5 py-2" aria-label="Plan update history">
      <div className="mb-1.5 flex items-center justify-between gap-2 text-[10px] font-medium uppercase tracking-[0.12em] text-ide-muted">
        <span>{t('chatPlan.historyTitle')}</span>
        <span className="font-mono">{t('chatPlan.historyCount', { count: entries.length })}</span>
      </div>
      <div className="max-h-36 space-y-1 overflow-auto pr-1">
        {entries.map((entry, index) => {
          const active = selected.id === entry.id
          return (
            <button
              key={entry.id}
              type="button"
              onClick={() => onSelect(entry.id)}
              className={clsx(
                'grid w-full grid-cols-[18px_minmax(0,1fr)_auto] items-start gap-2 rounded-lg px-1.5 py-1 text-left text-[10.5px] leading-4 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/35',
                active ? 'bg-[var(--bg-tertiary)] text-ide-text' : 'text-ide-muted hover:text-ide-text'
              )}
            >
              <span className="font-mono text-ide-muted">{index + 1}</span>
              <span className="min-w-0">
                <span className="block truncate font-medium">{entry.title}</span>
                <span className="block truncate text-ide-muted">{entry.summary}</span>
              </span>
              <span className="shrink-0 text-ide-muted">{entry.operation}</span>
            </button>
          )
        })}
      </div>
      {selected ? (
        <div className="mt-2 border-t border-ide-border pt-2 text-[10.5px] leading-4 text-ide-muted">
          <div className="mb-1 font-medium text-ide-text">{selected.title}</div>
          <div className="flex flex-wrap gap-1.5">
            <CountPill label="step" count={selected.stepCount} />
            <CountPill label="todo" count={selected.todoCount} />
            {selected.goalLabel ? <GoalRuntimePill label={selected.goalLabel} cycleCount={selected.goalCycleCount} active={selected.tone === 'running'} /> : null}
          </div>
          <div className="mt-1 break-words">{selected.summary}</div>
          {selected.scope ? <div className="mt-1 uppercase tracking-[0.12em] text-ide-muted">{selected.scope}</div> : null}
        </div>
      ) : null}
    </div>
  )
}

function CountPill({ label, count }: { label: string; count: number }) {
  if (count <= 0) return null
  return (
    <span className="chat-plan-count-pill inline-flex shrink-0 items-center gap-1 rounded-full border border-ide-border chat-plan-subsurface px-1.5 py-0.5 text-[10px] leading-none text-ide-muted">
      <span>{label}</span>
      <span className="font-mono text-ide-text">{count}</span>
    </span>
  )
}

function GoalMark({ active, size = 11 }: { active: boolean; size?: number }) {
  return (
    <span className="relative inline-flex h-3.5 w-3.5 shrink-0 items-center justify-center text-sky-500" aria-label={active ? 'Active goal' : 'Goal'}>
      {active ? <span className="absolute inset-0 rounded-full border border-sky-500/30 border-t-sky-500 animate-spin" aria-hidden="true" /> : null}
      <Target size={size} strokeWidth={2.2} />
    </span>
  )
}

function toDisplayPath(value: string): string {
  return value.replace(/\\/g, '/')
}

function compactRefLabel(value: string): string {
  const path = toDisplayPath(value)
  const hashIndex = path.indexOf('#')
  const pathPart = hashIndex >= 0 ? path.slice(0, hashIndex) : path
  const suffix = hashIndex >= 0 ? path.slice(hashIndex) : ''
  const segments = pathPart.split('/').filter(Boolean)
  if (segments.length <= 2) return path
  const prefix = pathPart.startsWith('/') ? '/' : segments[0]
  return `${prefix}/…/${segments.slice(-1)[0]}${suffix}`
}

function refToFilePath(value: string): string {
  const hashIndex = value.indexOf('#')
  return (hashIndex >= 0 ? value.slice(0, hashIndex) : value).trim()
}

function isPlainLeftClick(event: MouseEvent<HTMLButtonElement>): boolean {
  if (event.defaultPrevented) return false
  if (event.button !== 0) return false
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return false
  return true
}

function PlanRefButton({ refPath }: { refPath: string }) {
  const resolveViewportScopeForOpen = useResolveChatViewportScopeForOpen()
  const hoverLabel = toDisplayPath(refPath)
  const visibleLabel = compactRefLabel(refPath)

  const handleClick = useCallback((event: MouseEvent<HTMLButtonElement>) => {
    if (!isPlainLeftClick(event)) return

    const filePath = refToFilePath(refPath)
    if (!filePath) return

    const store = useStore.getState() as {
      createViewportInstance?: (type: string, initialState?: Record<string, unknown>, title?: string | null) => string | null
      activateViewport?: (instanceId: string) => void
      viewportPanelOpen?: boolean
      toggleViewportPanel?: () => void
    }
    if (typeof store.createViewportInstance !== 'function') return

    event.preventDefault()
    event.stopPropagation()
    const viewportScope = resolveViewportScopeForOpen()
    const target = resolveFilePathViewportOpenTarget({ path: filePath })
    const initialState = target.slotType === 'file'
      ? {
          ...target.initialState,
          diff: null,
          diff_view_mode: null,
          plan_ref: true,
        }
      : {
          ...target.initialState,
          plan_ref: true,
        }

    const createdId = store.createViewportInstance(
      target.slotType,
      applyViewportScopeState(initialState, viewportScope),
      target.title
    )
    if (createdId && typeof store.activateViewport === 'function') {
      store.activateViewport(createdId)
    }
    if (!viewportScope && store.viewportPanelOpen === false && typeof store.toggleViewportPanel === 'function') {
      store.toggleViewportPanel()
    }
  }, [refPath, resolveViewportScopeForOpen])

  return (
    <button
      type="button"
      onClick={handleClick}
      className="inline-flex max-w-[15rem] items-center rounded-md px-1 py-0.5 font-mono text-[10px] leading-none text-ide-accent hover:text-[var(--accent-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/35"
      aria-label={`Open plan ref ${hoverLabel}`}
      title={hoverLabel}
      data-tooltip={hoverLabel}
      data-tooltip-position="top"
    >
      <span className="truncate">{visibleLabel}</span>
    </button>
  )
}

function RefsPill({ refs }: { refs?: string[] }) {
  const normalizedRefs = normalizeRefList(refs)
  const count = normalizedRefs.length
  if (count <= 0) return null
  const hoverLabel = normalizedRefs.map(toDisplayPath).join('\n')
  return (
    <span
      className="chat-plan-refs-pill inline-flex shrink-0 items-center gap-1 rounded-full border border-ide-border chat-plan-subsurface px-1.5 py-0.5 text-[10px] leading-none text-ide-muted"
      aria-label={`${count} plan refs attached`}
      title={hoverLabel}
      data-tooltip={hoverLabel}
      data-tooltip-position="top"
    >
      <Paperclip size={10} aria-hidden="true" />
      <span>refs</span>
      <span className="font-mono text-ide-text">{count}</span>
    </span>
  )
}

function RefsList({ refs }: { refs?: string[] }) {
  const normalizedRefs = normalizeRefList(refs)
  if (normalizedRefs.length === 0) return null
  return (
    <span className="mt-1 flex flex-wrap items-center gap-1" aria-label={`${normalizedRefs.length} plan refs`}>
      {normalizedRefs.map((refPath) => (
        <PlanRefButton key={refPath} refPath={refPath} />
      ))}
    </span>
  )
}

function GoalRuntimePill({ label, cycleCount, active, status }: { label: string | null; cycleCount: number; active: boolean; status?: string }) {
  if (!label) return null
  return (
    <span className="chat-plan-goal-pill inline-flex shrink-0 items-center gap-1.5 rounded-full border border-ide-border chat-plan-subsurface px-1.5 py-0.5 text-[10px] leading-none text-ide-muted">
      <GoalMark active={active} />
      <span>goal</span>
      {status ? <span className={clsx('font-mono', active ? 'text-ide-text' : 'text-amber-500')}>{status}</span> : null}
      {cycleCount > 0 ? <span className="font-mono text-ide-text">cycle {cycleCount}</span> : null}
    </span>
  )
}

/**
 * 부분 진행일 때만 발화한다 — 완료는 상태 칩(Done)/컴팩트 칩이 소유하므로
 * 'complete' 중복 인코딩을 만들지 않는다.
 */
function ProgressTextPill({ projection }: { projection: ResolvedPlanProjection }) {
  const { t } = useTranslation()
  if (projection.totalCount <= 0 || projection.completedCount >= projection.totalCount) return null
  return (
    <span className="chat-plan-progress-pill inline-flex shrink-0 items-center rounded-full border border-ide-border chat-plan-subsurface px-1.5 py-0.5 font-mono text-[10px] leading-none text-ide-muted">
      {t('chatPlan.progressPartial', { done: projection.completedCount, total: projection.totalCount })}
    </span>
  )
}

function StepGlyph({ status, active = false }: { status: PlanStep['status']; active?: boolean }) {
  if (status === 'completed') return <CheckCircle2 size={14} className="shrink-0 text-emerald-500" />
  if (status === 'skipped') return <CircleDashed size={14} className="shrink-0" />
  if (status === 'failed') return <AlertCircle size={14} className="shrink-0 text-amber-500" />
  if (active || status === 'in_progress') {
    return (
      <span className="relative flex h-3.5 w-3.5 shrink-0 items-center justify-center" aria-hidden="true">
        <span className="absolute h-3.5 w-3.5 animate-pulse rounded-full bg-sky-400" />
        <span className="relative h-2 w-2 rounded-full chat-plan-surface" />
      </span>
    )
  }
  return <CircleDashed size={14} className="shrink-0" />
}

function TodoGlyph({ done }: { done: boolean }) {
  return done
    ? <CheckCircle2 size={14} className="shrink-0 text-emerald-500" />
    : <Square size={14} className="shrink-0" />
}

function ProgressLine({ projection }: { projection: ResolvedPlanProjection }) {
  if (projection.totalCount <= 0 || projection.parsed.error) return null

  const isComplete = projection.completedCount >= projection.totalCount || projection.percent >= 100

  return (
    <div className="h-1 overflow-hidden rounded-full bg-ide-border" aria-label={`Plan progress ${projection.percent}%`}>
      <div
        className={clsx(
          'h-full rounded-full transition-[width] duration-500 ease-out',
          isComplete ? 'bg-emerald-500' : 'bg-amber-500'
        )}
        style={{ width: `${projection.percent}%` }}
      />
    </div>
  )
}

function PlanRunningSkeleton({ active }: { active: boolean }) {
  const { t } = useTranslation()
  if (!active) return null

  return (
    <div className="mt-2 flex items-center gap-2 px-1.5 py-1.5 text-[10.5px] font-medium text-ide-muted" aria-label="Plan is updating">
      <Loader2 size={12} className="shrink-0 animate-spin text-amber-500" />
      <span className="kait-loading-text" data-loading-text={t('chatPlan.updating')}>{t('chatPlan.updating')}</span>
    </div>
  )
}

function ActiveGoalLane({
  projection,
  onGoalLifecycleAction,
}: {
  projection: ResolvedPlanProjection
  onGoalLifecycleAction?: (intent: GoalLifecycleIntent) => void
}) {
  const { t } = useTranslation()

  if (!projection.goalLabel) return null

  const cycleLabel = projection.goalCycleCount > 0 ? `cycle ${projection.goalCycleCount}` : 'cycle pending'
  const goalRefs = normalizeRefList(projection.goalRefs)
  const statusLabel = projection.goalStatus || (projection.isGoalActive ? 'active' : 'goal')
  const normalizedStatus = statusLabel.trim().toLowerCase()
  const canResume = normalizedStatus === 'paused'
  const canMutateLifecycle = projection.isGoalActive || canResume
  const laneTitle = canResume
    ? t('chatPlan.goalLanePaused')
    : projection.isGoalActive
      ? t('chatPlan.goalLaneActive')
      : t('chatPlan.goalLane')
  const primaryAction: GoalLifecycleAction = canResume ? 'resume' : 'pause'
  const primaryLabel = canResume ? t('chatPlan.resumeGoal') : t('chatPlan.pauseGoal')
  const PrimaryIcon = canResume ? PlayCircle : PauseCircle
  const emitLifecycleIntent = (action: GoalLifecycleAction) => {
    onGoalLifecycleAction?.({
      action,
      goalId: projection.goalId,
      goalStatus: projection.goalStatus,
      objective: projection.goalLabel || undefined,
    })
  }

  return (
    <section className="mb-2 px-1 py-1.5" aria-label="Active goal runtime">
      <div className="mb-1 flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-1.5 text-[10px] font-medium uppercase tracking-[0.12em] text-ide-muted">
          <GoalMark active={projection.isGoalActive} size={12} />
          <span>{laneTitle}</span>
        </div>
        <span className="shrink-0 font-mono text-[10px] leading-none text-ide-muted">
          {cycleLabel}
        </span>
      </div>
      <div
        className={clsx('break-words text-[12px] font-medium leading-4 text-ide-text', projection.isGoalActive && 'kait-loading-text')}
        data-loading-text={projection.isGoalActive ? projection.goalLabel : undefined}
      >
        <span>{projection.goalLabel}</span>{' '}
        <RefsPill refs={goalRefs} />
        <RefsList refs={goalRefs} />
      </div>
      <div className="mt-1 flex items-center justify-between gap-2 text-[10.5px] leading-4 text-ide-muted">
        <span>{t('chatPlan.statusWord')} · {statusLabel}</span>
        {onGoalLifecycleAction && canMutateLifecycle ? (
          <span className="inline-flex shrink-0 items-center gap-1">
            <button
              type="button"
              onClick={() => emitLifecycleIntent(primaryAction)}
              className="inline-flex h-6 items-center gap-1 rounded-md border border-ide-border px-1.5 text-[10px] font-medium text-ide-muted hover:text-ide-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/35"
              aria-label={primaryLabel}
            >
              <PrimaryIcon size={12} />
              {canResume ? t('chatPlan.resume') : t('chatPlan.pause')}
            </button>
            <button
              type="button"
              onClick={() => emitLifecycleIntent('clear')}
              className="inline-flex h-6 items-center gap-1 rounded-md border border-ide-border px-1.5 text-[10px] font-medium text-ide-muted hover:text-[color:var(--status-danger-text)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/35"
              aria-label={t('chatPlan.clearGoal')}
            >
              <Trash2 size={12} />
              {t('chatPlan.clear')}
            </button>
          </span>
        ) : null}
      </div>
    </section>
  )
}

function PlanDetailsUnavailableState({ projection }: { projection: ResolvedPlanProjection }) {
  const { t } = useTranslation()
  const complete = projection.totalCount > 0 && projection.completedCount >= projection.totalCount
  const progressText = complete
    ? t('chatPlan.allComplete')
    : t('chatPlan.progressPartialDot', { done: projection.completedCount, total: projection.totalCount })
  const countText = projection.totalCount > 0
    ? (projection.totalCount === 1
      ? t('chatPlan.trackedItemOne')
      : t('chatPlan.trackedItemMany', { count: projection.totalCount }))
    : t('chatPlan.noTrackedLabels')

  return (
    <div className="mt-2 rounded-lg border border-dashed border-ide-border chat-plan-subsurface px-3 py-2 text-[11px] leading-4 text-ide-muted">
      <div className="font-medium text-ide-text">{t('chatPlan.detailsUnavailable')}</div>
      <div
        className={clsx('mt-1', !complete && projection.tone === 'running' && 'kait-loading-text')}
        data-loading-text={!complete && projection.tone === 'running' ? progressText : undefined}
      >
        {progressText} · {countText}
      </div>
      <div className="mt-1 text-[10.5px] text-ide-muted">
        {t('chatPlan.detailsUnavailableHint')}
      </div>
    </div>
  )
}

function PlanRows({ projection }: { projection: ResolvedPlanProjection }) {
  const activeUpdating = projection.tone === 'running'

  if (projection.steps.length === 0 && projection.todos.length === 0) {
    if (projection.totalCount > 0) {
      return <PlanDetailsUnavailableState projection={projection} />
    }
    return <PlanRunningSkeleton active={activeUpdating} />
  }

  return (
    <div className="mt-2 divide-y divide-ide-border">
      {projection.steps.map((step, index) => {
        const active = index === projection.activeStepIndex && isActionablePlanStep(step)
        return (
          <div key={step.id} className="grid grid-cols-[18px_minmax(0,1fr)] items-start gap-2 py-1.5">
            <StepGlyph status={active && projection.isUsingToolCallBody ? 'in_progress' : step.status} active={active} />
            <div className={clsx('min-w-0 break-words text-[11.5px] leading-4', step.status === 'completed' ? 'text-ide-muted line-through decoration-ide-muted' : step.status === 'skipped' ? 'line-through' : step.status === 'failed' ? 'text-amber-500' : active ? 'font-medium text-ide-text' : 'text-ide-muted')}>
              <span>{step.text}</span>{' '}
              <RefsPill refs={step.refs} />
              <RefsList refs={step.refs} />
            </div>
          </div>
        )
      })}
      {projection.todos.map((todo) => (
        <div key={todo.id} className="grid grid-cols-[18px_minmax(0,1fr)] items-start gap-2 py-1.5">
          <TodoGlyph done={todo.done} />
          <div className={clsx('min-w-0 break-words text-[11.5px] leading-4', todo.done ? 'text-ide-muted line-through decoration-ide-muted' : 'text-ide-muted')}>
            {todo.text}
          </div>
        </div>
      ))}
    </div>
  )
}

function ChatPlanStatusStrip({ messages, surfaceMode = 'panel', className, goalLifecycleOverride, livePlanningProjection, onGoalLifecycleAction, projectionKey }: ChatPlanStatusStripProps) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(false)
  const [notesOpen, setNotesOpen] = useState(false)
  const [selectedHistoryId, setSelectedHistoryId] = useState<string | null>(null)
  const planSourceSignatureKey = collectPlanSourceSignatures(messages).join('\n')
  const planSources = useMemo(() => collectPlanSources(messages), [messages, planSourceSignatureKey])
  useEffect(() => {
    rememberPlanSourceSignatures(planSources)
  }, [planSources])
  const livePlanSource = useMemo(() => resolveLivePlanBodySource(livePlanningProjection), [livePlanningProjection])
  const livePlanAbsence = useMemo(
    () => isAuthoritativeLivePlanAbsence(livePlanningProjection),
    [livePlanningProjection]
  )
  const livePlanningTombstone = useMemo(
    () => isAuthoritativeLivePlanningTombstone(livePlanningProjection),
    [livePlanningProjection]
  )
  const projectionCacheKey = useMemo(() => normalizeProjectionCacheKey(projectionKey), [projectionKey])
  const messageBaseProjection = useMemo(() => buildPlanProjectionFromSources(planSources), [planSources])
  const liveBaseProjection = useMemo(() => (livePlanSource ? buildPlanProjectionFromSources([livePlanSource]) : null), [livePlanSource])
  const baseProjection = useMemo(
    () => {
      if (livePlanningTombstone) return null
      if (livePlanAbsence) return liveBaseProjection
      return selectLatestBasePlanProjection(liveBaseProjection, messageBaseProjection)
    },
    [liveBaseProjection, livePlanAbsence, livePlanningTombstone, messageBaseProjection]
  )
  const retainedProjectionRef = useRef<ResolvedPlanProjection | null>(getCachedPlanProjection(projectionCacheKey))
  useEffect(() => {
    retainedProjectionRef.current = getCachedPlanProjection(projectionCacheKey)
  }, [projectionCacheKey])
  const visibleBaseProjection = useMemo(() => (
    shouldRetainPreviousPlanProjection(retainedProjectionRef.current, baseProjection)
      ? retainedProjectionRef.current
      : baseProjection
  ), [baseProjection])
  useEffect(() => {
    if (visibleBaseProjection) {
      retainedProjectionRef.current = visibleBaseProjection
      setCachedPlanProjection(projectionCacheKey, visibleBaseProjection)
      return
    }
    retainedProjectionRef.current = null
    setCachedPlanProjection(projectionCacheKey, null)
  }, [visibleBaseProjection, projectionCacheKey])
  const projection = useMemo(
    () => (visibleBaseProjection ? applyGoalLifecycleOverride(visibleBaseProjection, goalLifecycleOverride) : null),
    [visibleBaseProjection, goalLifecycleOverride]
  )
  const historySources = useMemo(() => {
    if (!livePlanSource || baseProjection !== liveBaseProjection) return planSources
    return [...planSources, livePlanSource]
  }, [baseProjection, liveBaseProjection, livePlanSource, planSources])
  const historyEntries = useMemo(() => buildPlanHistoryEntries(historySources), [historySources])

  if (!projection) return null

  const goalStatusSummary = projection.goalStatus && !projection.isGoalActive ? ` · ${projection.goalStatus}` : ''
  const activeSummary = projection.parsed.error
    ? projection.parsed.error
    : projection.goalLabel
      ? `Goal${goalStatusSummary} · ${projection.goalLabel}${projection.goalCycleCount > 0 ? ` · cycle ${projection.goalCycleCount}` : ''}${projection.activeStep ? ` · ${projection.isUsingToolCallBody ? 'Queued step' : 'Active step'} · ${projection.activeStep.text}` : ''}`
      : projection.activeStep
        ? `${projection.isUsingToolCallBody ? 'Queued step' : 'Active step'} · ${projection.activeStep.text}`
        : projection.parsed.message || ''
  const isMini = surfaceMode === 'mini'
  const isProcessing = projection.tone === 'running' && (!projection.goalLabel || projection.isGoalActive)
  const stateLabel = projection.tone === 'error'
    ? t('chatPlan.stateBlocked')
    : projection.tone === 'interrupted'
      ? t('workHub.status.interrupted')
      : projection.tone === 'done'
        ? t('chatPlan.stateDone')
        : t('chatPlan.stateRunning')
  const normalizedGoalStatus = projection.goalStatus?.trim().toLowerCase() || ''
  const goalNeedsAttention = ['paused', 'blocked', 'budget_limited', 'failed'].includes(normalizedGoalStatus)
  const primaryTitleIsGeneric = !projection.title.trim()
    || projection.title === 'Plan'
    || projection.title === titleCaseFromToolName(projection.block.toolName)
  const primaryTitle = primaryTitleIsGeneric && projection.goalLabel ? projection.goalLabel : projection.title
  // presence 정책: 조용한 완료 상태는 풀 스트립 대신 컴팩트 칩으로 접힌다.
  // 주의가 필요한 골 상태(paused/blocked 등)와 에러·진행 중은 풀 스트립을 유지한다.
  const isQuietComplete =
    !projection.parsed.error &&
    projection.tone === 'done' &&
    !projection.isGoalActive &&
    !goalNeedsAttention &&
    (projection.totalCount === 0 || projection.completedCount >= projection.totalCount)

  if (isQuietComplete && !expanded) {
    return (
      <div className={clsx('chat-plan-status-strip chat-plan-status-strip--compact px-3 pb-0.5', `chat-plan-status-strip--${surfaceMode}`, isMini && 'px-2', className)}>
        <button
          type="button"
          onClick={() => setExpanded(true)}
          className="chat-plan-compact-chip"
          aria-expanded={false}
          aria-label={t('chatPlan.expand')}
          title={`${t('chatPlan.planner')} · ${primaryTitle}`}
        >
          <CheckCircle2 size={12} aria-hidden="true" />
          <span className="chat-plan-compact-chip__label">{primaryTitle}</span>
          <ChevronRight size={11} aria-hidden="true" className="chat-plan-compact-chip__chevron" />
        </button>
      </div>
    )
  }

  return (
    <div className={clsx('chat-plan-status-strip px-3 pb-0.5', `chat-plan-status-strip--${surfaceMode}`, isMini && 'px-2', className)}>
      <div
        className={clsx(
          'chat-plan-surface relative overflow-hidden rounded-lg border shadow-[var(--elevation-panel)]',
          projection.tone === 'error' ? 'border-red-500/70' : 'border-ide-border'
        )}
      >
        <div
          className="chat-plan-status-strip__header grid w-full grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-0.5 px-2 py-1 text-left"
        >
          <button
            type="button"
            onClick={() => setExpanded((value) => !value)}
            className="chat-plan-status-strip__summary min-w-0 rounded-md text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/35"
            aria-expanded={expanded}
            aria-label={expanded ? t('chatPlan.collapse') : t('chatPlan.expand')}
          >
            <span className="chat-plan-status-strip__meta-row flex min-w-0 items-center gap-1.5">
              <span
                className={clsx('chat-plan-state-chip', `chat-plan-state-chip--${projection.tone}`)}
                title={`${t('chatPlan.planner')} · ${projection.sourceLabel}`}
              >
                <span className="chat-plan-state-chip__dot" aria-hidden="true" />
                {stateLabel}
              </span>
              <span className="chat-plan-status-strip__title min-w-0 truncate text-[11px] font-semibold text-ide-text">
                {primaryTitle}
              </span>
              {activeSummary ? (
                <span
                  className={clsx('chat-plan-status-strip__active-summary min-w-0 flex-1 truncate text-[10.5px]', projection.tone === 'error' ? 'text-[color:var(--status-danger-text)]' : 'text-ide-muted', isProcessing && 'kait-loading-text')}
                  data-loading-text={isProcessing ? activeSummary : undefined}
                >
                  {activeSummary}
                </span>
              ) : (
                <span className="min-w-0 flex-1" aria-hidden="true" />
              )}
              <ProgressTextPill projection={projection} />
              <GoalRuntimePill label={projection.goalLabel} cycleCount={projection.goalCycleCount} active={projection.isGoalActive} status={projection.goalStatus} />
            </span>
          </button>
          <button
            type="button"
            onClick={() => {
              setNotesOpen((value) => !value)
              if (!selectedHistoryId && historyEntries.length > 0) {
                setSelectedHistoryId(historyEntries[historyEntries.length - 1].id)
              }
            }}
            className={clsx('chat-plan-status-strip__history-button inline-flex h-5 w-5 items-center justify-center rounded-md text-ide-muted transition-colors hover:text-ide-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/35', notesOpen && 'text-ide-text')}
            aria-label={notesOpen ? t('chatPlan.hideHistory') : t('chatPlan.showHistory')}
            aria-expanded={notesOpen}
          >
            <History size={12} />
          </button>
          <button
            type="button"
            onClick={() => setExpanded((value) => !value)}
            className="chat-plan-status-strip__expand-button inline-flex h-5 w-5 items-center justify-center rounded-md text-ide-muted transition-colors hover:text-ide-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/35"
            aria-label={expanded ? t('chatPlan.collapse') : t('chatPlan.expand')}
            aria-expanded={expanded}
          >
            {expanded ? <ChevronDown size={13} className="text-ide-muted" /> : <ChevronRight size={13} className="text-ide-muted" />}
          </button>
        </div>

        <div className="chat-plan-status-strip__progress-track">
          <ProgressLine projection={projection} />
        </div>

        {notesOpen ? (
          <PlanHistoryPanel
            entries={historyEntries}
            selectedId={selectedHistoryId}
            onSelect={setSelectedHistoryId}
          />
        ) : null}

        {expanded ? (
          <div className="chat-plan-expanded-body border-t border-ide-border px-2.5 pb-2 pt-1.5">
            {projection.parsed.error ? (
              <div className="flex items-start gap-2 rounded-xl border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-2.5 py-2 text-[11px] leading-4 text-[color:var(--status-danger-text)]">
                <AlertCircle size={13} className="mt-0.5 shrink-0" />
                <span className="break-words">{projection.parsed.error}</span>
              </div>
            ) : (
              <>
                <ActiveGoalLane projection={projection} onGoalLifecycleAction={onGoalLifecycleAction} />
                <PlanRows projection={projection} />
              </>
            )}
            {projection.scope ? <div className="mt-1.5 text-[9.5px] uppercase tracking-[0.12em] text-ide-muted">{projection.scope}</div> : null}
          </div>
        ) : null}
      </div>
    </div>
  )
}

export { applyGoalLifecycleOverride }

export default memo(ChatPlanStatusStrip, areChatPlanStatusStripPropsEqual)
