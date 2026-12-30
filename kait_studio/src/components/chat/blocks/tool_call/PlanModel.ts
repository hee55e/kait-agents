import type { Dispatch, SetStateAction } from 'react'
import type { TranslationKey } from '../../../../locales'
import { resolveResultEnvelopeState, resolveResultFallbackText } from './resultEnvelope'

type PlanTranslator = (key: TranslationKey, params?: Record<string, string | number>) => string
const planKey = (suffix: string): TranslationKey => `toolSegments.plan.${suffix}` as TranslationKey

export interface PlanToolBlock {
  toolName?: string
  status?: 'running' | 'completed' | 'error' | string
  hideToolCall?: boolean
  completed?: boolean
  arguments?: unknown
  toolArgs?: unknown
  result?: unknown
  [key: string]: unknown
}

export interface PlanStyleProps {
  block: PlanToolBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

export interface PlanStep {
  id: string
  text: string
  status: 'pending' | 'in_progress' | 'completed' | 'failed' | 'skipped'
  notes?: string
  refs?: string[]
}

export interface PlanTodo {
  id: string
  text: string
  done: boolean
  priority?: 'low' | 'medium' | 'high'
  dueDate?: string
}

export interface ParsedPlanRequestView {
  operation?: string
  title?: string
  scope?: string
  goalAction?: string
  goalStatus?: string
  goalId?: string
  objective?: string
  goalCycleCount?: number
  refs?: string[]
  currentStepIndex?: number
  steps: PlanStep[]
  todos: PlanTodo[]
}

export interface PlanStatusProjectionProgress extends PlanMetrics {
  completed: number
  total: number
  percent?: number
}

export interface ParsedPlanView {
  ok: boolean
  interrupted?: boolean
  operation: string
  scope?: string
  summary?: string
  message?: string
  title: string
  version?: number
  currentStepIndex?: number
  planIncluded?: boolean
  projectionSource?: 'plan_status_projection'
  projectionProgress?: PlanStatusProjectionProgress
  projectionPulseState?: string
  projectionUpdatedAt?: string
  projectionPulseVersion?: number
  goalAction?: string
  goalStatus?: string
  goalId?: string
  objective?: string
  goalCycleCount?: number
  refs?: string[]
  goalIncluded?: boolean
  goalFound?: boolean
  steps: PlanStep[]
  todos: PlanTodo[]
  events: string[]
  changed?: Record<string, unknown>
  rawText?: string
  error?: string
  errorCode?: string
  retryAfterMs?: number
}

export interface PlanMetrics {
  stepDone: number
  stepTotal: number
  todoDone: number
  todoTotal: number
}

export type PlanTone = 'running' | 'done' | 'error' | 'interrupted'

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function toText(value: unknown): string | undefined {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed || undefined
  }
  if (typeof value === 'number' || typeof value === 'boolean') {
    return String(value)
  }
  return undefined
}

function toNumber(value: unknown): number | undefined {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string') {
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return parsed
  }
  return undefined
}

function toBoolean(value: unknown): boolean | undefined {
  if (typeof value === 'boolean') return value
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase()
    if (normalized === 'true') return true
    if (normalized === 'false') return false
  }
  return undefined
}

function stripPlanLinePrefix(line: string): string {
  return line
    .replace(/^\s*(?:(?:\d+\.\s*)|(?:\d+\)\s*)|[-*+]|\[\s?[xX]?\s?\])\s*/, '')
    .trim()
}

function extractTitleFromPlanText(planText: string): { title?: string; body: string } {
  const remainingLines: string[] = []
  let title: string | undefined
  let titleExtracted = false

  planText.split(/\r?\n/).forEach((line) => {
    const trimmed = line.trim()
    if (!titleExtracted && trimmed.startsWith('#')) {
      title = trimmed.replace(/^#+/, '').trim() || undefined
      titleExtracted = true
      return
    }
    remainingLines.push(line)
  })

  return { title, body: remainingLines.join('\n') }
}


export function isPlanToolBlock(value: unknown): value is PlanToolBlock {
  if (!isRecord(value)) return false
  const type = toText(value.type)?.toLowerCase()
  const toolName = (toText(value.toolName) || toText(value.tool_name) || '').toLowerCase()
  const outputType = (toText(value.outputType) || toText(value.output_type) || '').toLowerCase()

  return (
    type === 'tool_call' &&
    (toolName === 'plan' || outputType === 'planning' || isRecord(value.plan) || isRecord(value.goal))
  )
}

export function titleCaseFromToolName(toolName?: string): string {
  if (!toolName) return 'Plan'
  return toolName
    .replace(/[_-]+/g, ' ')
    .trim()
    .split(/\s+/)
    .map((token) => token.charAt(0).toUpperCase() + token.slice(1))
    .join(' ')
}

export function isGoalLookupAction(action?: string): boolean {
  return action?.trim().toLowerCase() === 'get'
}

export function isDisplayableGoalAction(action?: string): boolean {
  const normalized = action?.trim().toLowerCase()
  return Boolean(normalized && normalized !== 'get')
}

function parseRawResult(raw: unknown): unknown {
  let current = raw
  for (let depth = 0; depth < 3; depth += 1) {
    if (typeof current !== 'string') return current
    const text = current.trim()
    if (!text) return ''
    if (
      !(
        (text.startsWith('{') && text.endsWith('}')) ||
        (text.startsWith('[') && text.endsWith(']')) ||
        (text.startsWith('"') && text.endsWith('"'))
      )
    ) {
      return text
    }
    try {
      current = JSON.parse(text)
    } catch {
      return text
    }
  }
  return current
}

const PLAN_ENVELOPE_KEYS = ['data', 'result', 'output', 'payload', 'response', 'value'] as const

function looksLikePlanContainer(value: Record<string, unknown>): boolean {
  return (
    isRecord(value.plan_status_projection) ||
    isRecord(value.planStatusProjection) ||
    isRecord(value.plan) ||
    isRecord(value.plan_outline) ||
    Array.isArray(value.steps) ||
    Array.isArray(value.todos) ||
    toNumber(value.current_step_index) !== undefined ||
    isRecord(value.goal) ||
    toText(value.goal_status) !== undefined ||
    toText(value.goal_action) !== undefined ||
    toText(value.goalAction) !== undefined ||
    toText(value.objective) !== undefined ||
    toText(value.operation)?.toLowerCase() === 'goal'
  )
}

function resolvePlanEnvelope(root: Record<string, unknown>): Record<string, unknown> {
  const queue: Array<Record<string, unknown>> = [root]
  const seen = new Set<Record<string, unknown>>()
  let titleOnlyCandidate: Record<string, unknown> | undefined

  while (queue.length > 0) {
    const current = queue.shift()
    if (!current || seen.has(current)) continue
    seen.add(current)

    if (looksLikePlanContainer(current)) return current
    if (!titleOnlyCandidate && toText(current.title) !== undefined) {
      titleOnlyCandidate = current
    }

    for (const key of PLAN_ENVELOPE_KEYS) {
      const nested = current[key]
      if (isRecord(nested)) {
        queue.push(nested)
      }
    }
  }

  return titleOnlyCandidate || root
}

function resolvePlanStatusProjection(container: Record<string, unknown>): Record<string, unknown> | undefined {
  if (toText(container.schema) === 'kait.plan_status_projection.v1') return container
  const sessionProjection = toText(container.schema) === 'kait.session_planning_projection.v1' ? container : undefined
  const nestedData = isRecord(container.data) ? container.data : undefined
  const directProjection = container.plan_status_projection ?? container.planStatusProjection
  if (isRecord(directProjection)) return directProjection
  const nestedProjection = nestedData?.plan_status_projection ?? nestedData?.planStatusProjection
  if (isRecord(nestedProjection)) return nestedProjection
  const sessionDirectProjection = sessionProjection?.plan_status_projection ?? sessionProjection?.planStatusProjection
  if (isRecord(sessionDirectProjection)) return sessionDirectProjection
  return undefined
}

function resolveProjectionDisplayOutline(projection?: Record<string, unknown>): Record<string, unknown> | undefined {
  if (!projection) return undefined
  const outline = projection.display_outline ?? projection.displayOutline
  return isRecord(outline) ? outline : undefined
}

function resolvePlanPayload(container: Record<string, unknown>): Record<string, unknown> {
  const nestedData = isRecord(container.data) ? container.data : undefined
  const statusProjection = resolvePlanStatusProjection(container)
  const projectionOutline = resolveProjectionDisplayOutline(statusProjection)

  if (projectionOutline) return projectionOutline
  if (statusProjection) return statusProjection
  if (isRecord(container.plan)) return container.plan
  if (isRecord(nestedData?.plan)) return nestedData.plan as Record<string, unknown>
  if (isRecord(container.goal)) return container.goal
  if (Array.isArray(container.steps) || Array.isArray(container.todos)) return container
  if (nestedData && (Array.isArray(nestedData.steps) || Array.isArray(nestedData.todos))) {
    return nestedData
  }

  return container
}

function normalizeStepStatus(value: unknown): PlanStep['status'] {
  const status = (toText(value) || 'pending').toLowerCase()
  if (status === 'completed' || status === 'done' || status === 'complete') return 'completed'
  if (status === 'in_progress' || status === 'doing' || status === 'running' || status === 'active') {
    return 'in_progress'
  }
  if (status === 'failed' || status === 'fail' || status === 'error' || status === 'errored') return 'failed'
  if (status === 'skipped' || status === 'skip' || status === 'condition_skipped') return 'skipped'
  return 'pending'
}

function normalizeProjectionProgress(value: unknown): PlanStatusProjectionProgress | undefined {
  if (!isRecord(value)) return undefined
  const stepDone = toNumber(value.step_done) ?? toNumber(value.stepDone) ?? 0
  const stepTotal = toNumber(value.step_total) ?? toNumber(value.stepTotal) ?? 0
  const todoDone = toNumber(value.todo_done) ?? toNumber(value.todoDone) ?? 0
  const todoTotal = toNumber(value.todo_total) ?? toNumber(value.todoTotal) ?? 0
  const completed = toNumber(value.completed) ?? (stepDone + todoDone)
  const total = toNumber(value.total) ?? (stepTotal + todoTotal)
  const percent = toNumber(value.percent)

  return {
    completed,
    total,
    percent,
    stepDone,
    stepTotal,
    todoDone,
    todoTotal,
  }
}

function normalizeRefs(value: unknown): string[] | undefined {
  if (typeof value === 'string') {
    const text = toText(value)
    return text ? [text] : undefined
  }
  if (!Array.isArray(value)) return undefined
  const refs = dedupeStrings(value.map((item) => toText(item)))
  return refs.length > 0 ? refs : undefined
}

function normalizeSteps(value: unknown): PlanStep[] {
  if (typeof value === 'string') {
    const parsed = parseRawResult(value)
    if (parsed !== value) return normalizeSteps(parsed)

    return value
      .split(/\r?\n/)
      .map((line) => stripPlanLinePrefix(line))
      .filter((line) => line.length > 0)
      .map((text, idx) => ({ id: `step_${idx + 1}`, text, status: 'pending' as const }))
  }

  if (!Array.isArray(value)) return []

  const steps: PlanStep[] = []
  value.forEach((item, idx) => {
    if (typeof item === 'string') {
      const text = stripPlanLinePrefix(item)
      if (!text) return
      steps.push({ id: `step_${idx + 1}`, text, status: 'pending' })
      return
    }
    if (!isRecord(item)) return

    const text = toText(item.text) || toText(item.title) || toText(item.step) || toText(item.description)
    if (!text) return

    steps.push({
      id: toText(item.id) || `step_${idx + 1}`,
      text,
      status: normalizeStepStatus(item.status),
      notes: toText(item.notes),
      refs: normalizeRefs(item.refs),
    })
  })
  return steps
}

function normalizePriority(value: unknown): PlanTodo['priority'] | undefined {
  const text = toText(value)?.toLowerCase()
  if (text === 'low' || text === 'medium' || text === 'high') return text
  return undefined
}

function normalizeTodos(value: unknown): PlanTodo[] {
  if (typeof value === 'string') {
    const parsed = parseRawResult(value)
    if (parsed !== value) return normalizeTodos(parsed)
    return []
  }
  if (!Array.isArray(value)) return []
  const todos: PlanTodo[] = []

  value.forEach((item, idx) => {
    if (typeof item === 'string') {
      const text = toText(item)
      if (!text) return
      todos.push({ id: `todo_${idx + 1}`, text, done: false })
      return
    }
    if (!isRecord(item)) return

    const text = toText(item.text) || toText(item.title)
    if (!text) return

    todos.push({
      id: toText(item.id) || `todo_${idx + 1}`,
      text,
      done: item.done === true,
      priority: normalizePriority(item.priority),
      dueDate: toText(item.due_date) || toText(item.dueDate),
    })
  })
  return todos
}

function resolveRequestPayload(block: PlanToolBlock): Record<string, unknown> | null {
  const rawRequest =
    block.arguments ??
    block.toolArgs ??
    block.tool_args ??
    block.args ??
    block.input ??
    block.request
  const parsed = parseRawResult(rawRequest)
  return isRecord(parsed) ? parsed : null
}

function unwrapActionRequestPayload(request: Record<string, unknown>): Record<string, unknown> {
  const nestedRequest = request.request
  if (!isRecord(nestedRequest)) return request

  return (
    toText(nestedRequest.action) ||
    toText(nestedRequest.operation) ||
    isRecord(nestedRequest.plan) ||
    isRecord(nestedRequest.goal) ||
    isRecord(nestedRequest.step) ||
    isRecord(nestedRequest.todo) ||
    isRecord(nestedRequest.completion) ||
    isRecord(nestedRequest.batch)
  )
    ? nestedRequest
    : request
}

function firstText(...values: unknown[]): string | undefined {
  for (const value of values) {
    const text = toText(value)
    if (text !== undefined) return text
  }
  return undefined
}

function firstNumber(...values: unknown[]): number | undefined {
  for (const value of values) {
    const number = toNumber(value)
    if (number !== undefined) return number
  }
  return undefined
}

export function buildParsedPlanRequestView(block: PlanToolBlock): ParsedPlanRequestView {
  const rawRequest = resolveRequestPayload(block)
  if (!rawRequest) {
    return { steps: [], todos: [] }
  }

  const request = unwrapActionRequestPayload(rawRequest)
  const planPayload = isRecord(request.plan) ? request.plan : request
  const goalPayload = isRecord(request.goal) ? request.goal : undefined
  const todoPayload = isRecord(request.todo) ? request.todo : undefined
  const rawPlanText = firstText(request.plan_text, request.planText, planPayload.plan_text, planPayload.planText)
  const extractedPlanText = rawPlanText ? extractTitleFromPlanText(rawPlanText) : null
  const directSteps = normalizeSteps(request.steps)
  const planSteps = planPayload === request ? [] : normalizeSteps(planPayload.steps)
  const directTodos = normalizeTodos(request.todos)
  const planTodos = planPayload === request ? [] : normalizeTodos(planPayload.todos)
  const requestSteps = [
    ...(planSteps.length > 0 ? planSteps : directSteps),
    ...(extractedPlanText ? normalizeSteps(extractedPlanText.body) : []),
  ]
  const requestTodos = planTodos.length > 0 ? planTodos : directTodos
  const action = firstText(request.action, request.operation, rawRequest.action, rawRequest.operation)
  const normalizedAction = action?.trim().toLowerCase()
  const isGoalAction = normalizedAction === 'goal'
  const singleTodoText = action === 'add_todo' ? firstText(todoPayload?.text, todoPayload?.title, request.text) : undefined
  if (singleTodoText) {
    requestTodos.push({
      id: firstText(todoPayload?.id, request.todo_id, request.todoId) || 'request_todo_1',
      text: singleTodoText,
      done: toBoolean(todoPayload?.done) ?? toBoolean(request.done) ?? false,
      priority: normalizePriority(todoPayload?.priority ?? request.priority),
      dueDate: firstText(todoPayload?.due_date, todoPayload?.dueDate, request.due_date, request.dueDate),
    })
  }

  return {
    operation: action,
    title: firstText(planPayload.title, request.title, rawRequest.title, extractedPlanText?.title),
    scope: firstText(request.scope, request.plan_key, request.planKey, rawRequest.scope, rawRequest.plan_key, rawRequest.planKey),
    goalAction: firstText(
      goalPayload?.goal_action,
      goalPayload?.goalAction,
      isGoalAction ? request.goal_action : undefined,
      isGoalAction ? request.goalAction : undefined
    ),
    goalStatus: firstText(
      goalPayload?.status,
      goalPayload?.goal_status,
      goalPayload?.goalStatus,
      isGoalAction ? request.goal_status : undefined,
      isGoalAction ? request.goalStatus : undefined,
      isGoalAction ? request.status : undefined
    ),
    goalId: firstText(
      goalPayload?.goal_id,
      goalPayload?.goalId,
      goalPayload?.id,
      isGoalAction ? request.goal_id : undefined,
      isGoalAction ? request.goalId : undefined,
      isGoalAction ? request.id : undefined
    ),
    objective: isGoalAction
      ? firstText(goalPayload?.objective, goalPayload?.text, request.objective, request.text)
      : firstText(goalPayload?.objective),
    goalCycleCount: firstNumber(
      goalPayload?.goal_cycle_count,
      goalPayload?.goalCycleCount,
      goalPayload?.goal_cycles,
      goalPayload?.goalCycles,
      goalPayload?.cycle_count,
      goalPayload?.cycleCount,
      goalPayload?.turn_count,
      goalPayload?.turnCount,
      request.goal_cycle_count,
      request.goalCycleCount,
      request.goal_cycles,
      request.goalCycles,
      request.cycle_count,
      request.cycleCount,
      request.turn_count,
      request.turnCount
    ),
    refs: normalizeRefs(goalPayload?.refs ?? (isGoalAction ? request.refs : undefined)),
    currentStepIndex: firstNumber(planPayload.current_step_index, planPayload.currentStepIndex, request.current_step_index, request.currentStepIndex),
    steps: requestSteps,
    todos: requestTodos,
  }
}

export function buildParsedPlanView(raw: unknown, toolName?: string): ParsedPlanView {
  const parsed = parseRawResult(raw)

  if (typeof parsed === 'string') {
    return {
      ok: true,
      operation: titleCaseFromToolName(toolName),
      title: titleCaseFromToolName(toolName),
      steps: [],
      todos: [],
      events: [],
      rawText: parsed || 'No output.',
    }
  }

  if (!isRecord(parsed)) {
    return {
      ok: true,
      operation: titleCaseFromToolName(toolName),
      title: titleCaseFromToolName(toolName),
      steps: [],
      todos: [],
      events: [],
      rawText: 'No output.',
    }
  }

  const planEnvelope = resolvePlanEnvelope(parsed)
  const statusProjection = resolvePlanStatusProjection(planEnvelope) || resolvePlanStatusProjection(parsed)
  const projectionOutline = resolveProjectionDisplayOutline(statusProjection)
  const projectionProgress = normalizeProjectionProgress(statusProjection?.progress)
  const projectionPulse = isRecord(statusProjection?.pulse) ? statusProjection.pulse : undefined
  const projectionSource = statusProjection ? 'plan_status_projection' as const : undefined
  const rootEnvelope = resolveResultEnvelopeState(parsed)
  const nestedEnvelope = resolveResultEnvelopeState(planEnvelope)
  const envelope = rootEnvelope.failure ? rootEnvelope : nestedEnvelope
  const interrupted = Boolean(rootEnvelope.interrupted || nestedEnvelope.interrupted)
  const payload = resolvePlanPayload(planEnvelope)
  const outlinePayload = projectionOutline
    ? projectionOutline
    : isRecord(planEnvelope.plan_outline)
      ? planEnvelope.plan_outline
      : (isRecord(parsed.plan_outline) ? parsed.plan_outline : undefined)
  const hasOutlineBody = Boolean(
    outlinePayload &&
    (Array.isArray(outlinePayload.steps) || Array.isArray(outlinePayload.todos))
  )
  const steps = normalizeSteps(payload.steps)
  const todos = normalizeTodos(payload.todos)
  const outlineSteps = normalizeSteps(outlinePayload?.steps)
  const outlineTodos = normalizeTodos(outlinePayload?.todos)
  const displaySteps = steps.length > 0 ? steps : outlineSteps
  const displayTodos = todos.length > 0 ? todos : outlineTodos
  const goalPayload = isRecord(planEnvelope.goal) ? planEnvelope.goal : (isRecord(parsed.goal) ? parsed.goal : undefined)
  const goalStatus =
    toText(parsed.goal_status) ||
    toText(planEnvelope.goal_status) ||
    toText(goalPayload?.status)
  const goalAction = toText(parsed.goal_action) || toText(planEnvelope.goal_action)
  const goalId = toText(parsed.goal_id) || toText(planEnvelope.goal_id) || toText(goalPayload?.goal_id)
  const objective =
    toText(parsed.objective) ||
    toText(planEnvelope.objective) ||
    toText(goalPayload?.objective)
  const operation =
    toText(parsed.operation) ||
    toText(planEnvelope.operation) ||
    toText(planEnvelope.action) ||
    titleCaseFromToolName(toolName)
  const isGoalEnvelope =
    operation.trim().toLowerCase() === 'goal' ||
    Boolean(goalAction || goalStatus || goalId || objective || goalPayload)
  const goalFound = isGoalEnvelope
    ? (toBoolean(parsed.found) ?? toBoolean(planEnvelope.found))
    : undefined
  const goalCycleCount =
    toNumber(parsed.goal_cycle_count) ||
    toNumber(parsed.goal_cycles) ||
    toNumber(parsed.auto_cycle_count) ||
    toNumber(parsed.cycle_count) ||
    toNumber(parsed.turn_count) ||
    toNumber(planEnvelope.goal_cycle_count) ||
    toNumber(planEnvelope.goal_cycles) ||
    toNumber(planEnvelope.auto_cycle_count) ||
    toNumber(planEnvelope.cycle_count) ||
    toNumber(planEnvelope.turn_count) ||
    toNumber(goalPayload?.cycle_count) ||
    toNumber(goalPayload?.turn_count)
  const error = envelope.errorText
  const errorCode = envelope.errorCode
  const retryAfterMs = envelope.retryAfterMs
  const message = !error
    ? (toText(parsed.message) || toText(planEnvelope.message) || envelope.messageText)
    : undefined
  const summary =
    toText(parsed.summary) ||
    toText(planEnvelope.summary) ||
    message
  const eventSource = Array.isArray(parsed.events)
    ? parsed.events
    : (Array.isArray(planEnvelope.events) ? planEnvelope.events : [])
  const events = Array.isArray(eventSource)
    ? eventSource.map((item) => toText(item)).filter((item): item is string => Boolean(item))
    : []
  const changed = isRecord(parsed.changed)
    ? parsed.changed
    : (isRecord(planEnvelope.changed) ? planEnvelope.changed : undefined)

  return {
    ok: !envelope.failure && !error,
    interrupted,
    operation,
    scope: toText(statusProjection?.scope) || toText(parsed.scope) || toText(planEnvelope.scope),
    summary,
    message,
    title: toText(statusProjection?.title) || toText(payload.title) || toText(outlinePayload?.title) || toText(parsed.title) || toText(planEnvelope.title) || objective || titleCaseFromToolName(toolName),
    version: toNumber(statusProjection?.version) || toNumber(statusProjection?.plan_id) || toNumber(payload.version) || toNumber(outlinePayload?.version) || toNumber(goalPayload?.version),
    currentStepIndex: toNumber(statusProjection?.current_step_index) ?? toNumber(payload.current_step_index) ?? toNumber(outlinePayload?.current_step_index),
    planIncluded:
      toBoolean(parsed.plan_included) ??
      toBoolean(planEnvelope.plan_included) ??
      (steps.length > 0 || todos.length > 0 ? true : (hasOutlineBody ? false : undefined)),
    projectionSource,
    projectionProgress,
    projectionPulseState: toText(projectionPulse?.state),
    projectionUpdatedAt: toText(statusProjection?.updated_at) || toText(statusProjection?.updatedAt),
    projectionPulseVersion: toNumber(projectionPulse?.version),
    goalAction,
    goalStatus,
    goalId,
    objective,
    goalCycleCount,
    refs: normalizeRefs(parsed.refs ?? planEnvelope.refs ?? goalPayload?.refs),
    goalIncluded: toBoolean(parsed.goal_included) ?? toBoolean(planEnvelope.goal_included) ?? (goalPayload ? true : undefined),
    goalFound,
    steps: displaySteps,
    todos: displayTodos,
    events,
    changed,
    rawText:
      displaySteps.length === 0 && displayTodos.length === 0 && !error
        ? resolveResultFallbackText(planEnvelope.result) ||
          resolveResultFallbackText(planEnvelope.output) ||
          resolveResultFallbackText(parsed.result) ||
          resolveResultFallbackText(parsed.output) ||
          resolveResultFallbackText(planEnvelope.payload) ||
          resolveResultFallbackText(parsed)
        : undefined,
    error,
    errorCode,
    retryAfterMs,
  }
}

function resolveExecutionTone(block: PlanToolBlock, parsed: ParsedPlanView): PlanTone {
  if (block.status === 'error' || parsed.error || !parsed.ok) return 'error'
  if (parsed.interrupted || block.status === 'interrupted') return 'interrupted'
  if (block.status === 'running' || (!block.completed && block.status !== 'completed')) return 'running'
  return 'done'
}

export function resolveVisualTone(block: PlanToolBlock, parsed: ParsedPlanView, metrics: PlanMetrics): PlanTone {
  const executionTone = resolveExecutionTone(block, parsed)
  if (executionTone !== 'done') return executionTone

  const hasRemainingSteps = metrics.stepTotal > 0 && metrics.stepDone < metrics.stepTotal
  const hasRemainingTodos = metrics.todoTotal > 0 && metrics.todoDone < metrics.todoTotal
  const hasRemainingWork = hasRemainingSteps || hasRemainingTodos

  if (parsed.projectionPulseState) {
    const pulseState = parsed.projectionPulseState.trim().toLowerCase()
    if (pulseState === 'done' || pulseState === 'complete' || pulseState === 'completed') return 'done'
    if (pulseState === 'running' || pulseState === 'active') return hasRemainingWork ? 'running' : 'done'
  }

  return hasRemainingWork ? 'running' : 'done'
}

function parsePlanSummaryMetrics(summary?: string): Partial<PlanMetrics> {
  const text = toText(summary)
  if (!text) return {}

  const metrics = new Map<string, number>()
  text.split(/\s+/).forEach((token) => {
    const match = token.match(/^([a-z_]+)=(-?\d+)$/i)
    if (!match) return
    const parsed = Number(match[2])
    if (!Number.isFinite(parsed)) return
    metrics.set(match[1].toLowerCase(), parsed)
  })

  return {
    stepTotal: metrics.get('steps'),
    stepDone: metrics.get('completed_steps'),
    todoTotal: metrics.get('todos'),
    todoDone: metrics.get('done_todos'),
  }
}

export function hasStructuredPlanSummary(summary?: string): boolean {
  const metrics = parsePlanSummaryMetrics(summary)
  return [metrics.stepTotal, metrics.stepDone, metrics.todoTotal, metrics.todoDone].some((value) => typeof value === 'number')
}

export function buildMetrics(parsed: ParsedPlanView): PlanMetrics {
  if (parsed.projectionProgress) {
    return {
      stepDone: parsed.projectionProgress.stepDone,
      stepTotal: parsed.projectionProgress.stepTotal,
      todoDone: parsed.projectionProgress.todoDone,
      todoTotal: parsed.projectionProgress.todoTotal,
    }
  }

  const summaryMetrics = parsePlanSummaryMetrics(parsed.summary)
  const derivedStepDone = parsed.steps.filter((step) => step.status === 'completed').length
  const derivedStepTotal = parsed.steps.filter((step) => step.status !== 'skipped').length
  const derivedTodoDone = parsed.todos.filter((todo) => todo.done).length

  return {
    stepDone: parsed.steps.length > 0 ? derivedStepDone : (summaryMetrics.stepDone ?? 0),
    stepTotal: parsed.steps.length > 0 ? derivedStepTotal : (summaryMetrics.stepTotal ?? 0),
    todoDone: parsed.todos.length > 0 ? derivedTodoDone : (summaryMetrics.todoDone ?? 0),
    todoTotal: parsed.todos.length > 0 ? parsed.todos.length : (summaryMetrics.todoTotal ?? 0),
  }
}

function pluralize(label: string, count: number): string {
  return `${count} ${label}${count === 1 ? '' : 's'}`
}

function countLabel(t: PlanTranslator | undefined, singularKey: string, pluralKey: string, fallbackLabel: string, count: number): string {
  if (!t) return pluralize(fallbackLabel, count)
  return t(planKey(count === 1 ? singularKey : pluralKey), { count })
}

export function dedupeStrings(values: Array<string | null | undefined>): string[] {
  const seen = new Set<string>()
  const deduped: string[] = []

  values.forEach((value) => {
    const text = toText(value)
    if (!text || seen.has(text)) return
    seen.add(text)
    deduped.push(text)
  })

  return deduped
}

export function humanizeOperation(operation?: string, t?: PlanTranslator): string | null {
  const normalized = toText(operation)?.toLowerCase()
  if (!normalized) return null

  switch (normalized) {
    case 'set':
    case 'replace':
      return t ? t(planKey('messages.currentPlanUpdated')) : 'Updated the current plan.'
    case 'append':
      return t ? t(planKey('messages.itemsAppended')) : 'Appended items to the current plan.'
    case 'goal':
      return t ? t(planKey('messages.goalStateUpdated')) : 'Updated the active goal state.'
    case 'batch_update':
      return t ? t(planKey('messages.batchUpdatesApplied')) : 'Applied batch updates to the plan.'
    case 'update_step':
      return t ? t(planKey('messages.planStepUpdated')) : 'Updated a plan step.'
    case 'complete_step':
      return t ? t(planKey('messages.planStepCompleted')) : 'Completed a plan step.'
    case 'advance':
      return t ? t(planKey('messages.advancedToNextStep')) : 'Advanced to the next pending step.'
    case 'add_todo':
      return t ? t(planKey('messages.todoAdded')) : 'Added a todo.'
    case 'toggle_todo':
      return t ? t(planKey('messages.todoUpdated')) : 'Updated a todo.'
    case 'clear':
      return t ? t(planKey('messages.currentPlanCleared')) : 'Cleared the current plan.'
    case 'get':
      return t ? t(planKey('messages.currentPlanFetched')) : 'Fetched the current plan.'
    default:
      return t ? t(planKey('messages.operationExecuted'), { operation: titleCaseFromToolName(normalized) }) : `${titleCaseFromToolName(normalized)} executed.`
  }
}

export function humanizePlanEvent(event: string, t?: PlanTranslator): string | null {
  const normalized = event.trim().toLowerCase()
  if (!normalized) return null

  if (normalized === 'plan_replaced') return t ? t(planKey('events.planReplaced')) : 'Replaced the current plan.'
  if (normalized === 'plan_appended') return t ? t(planKey('events.planAppended')) : 'Appended to the current plan.'
  if (normalized === 'plan_batch_updated') return t ? t(planKey('events.batchUpdated')) : 'Applied batch plan updates.'
  if (normalized === 'plan_batch_noop') return t ? t(planKey('events.batchNoop')) : 'No batch changes were applied.'
  if (normalized === 'plan_cleared') return t ? t(planKey('events.planCleared')) : 'Cleared the current plan.'
  if (normalized === 'goal_set') return t ? t(planKey('events.goalSet')) : 'Declared the active goal.'
  if (normalized === 'goal_pause') return t ? t(planKey('events.goalPaused')) : 'Paused the active goal.'
  if (normalized === 'goal_resume') return t ? t(planKey('events.goalResumed')) : 'Resumed the active goal.'
  if (normalized === 'goal_complete') return t ? t(planKey('events.goalCompleted')) : 'Marked the active goal complete.'
  if (normalized === 'goal_budget_limited') return t ? t(planKey('events.goalBudgetLimited')) : 'Marked the active goal budget-limited.'
  if (normalized === 'goal_cleared') return t ? t(planKey('events.goalCleared')) : 'Cleared the active goal.'
  if (/^goal_.*_noop$/.test(normalized)) return t ? t(planKey('events.goalNoop')) : 'Goal state was already applied.'
  if (/^step_updated:[^:]+$/.test(normalized)) return t ? t(planKey('messages.planStepUpdated')) : 'Updated a plan step.'
  if (/^step_completed:[^:]+$/.test(normalized)) return t ? t(planKey('messages.planStepCompleted')) : 'Completed a plan step.'
  if (/^auto_advanced:[^:]+$/.test(normalized)) return t ? t(planKey('messages.advancedToNextStep')) : 'Advanced to the next pending step.'
  if (/^todo_added:[^:]+$/.test(normalized)) return t ? t(planKey('messages.todoAdded')) : 'Added a todo.'
  if (/^todo_toggled:[^:]+:done$/.test(normalized)) return t ? t(planKey('events.todoChecked')) : 'Checked a todo.'
  if (/^todo_toggled:[^:]+:pending$/.test(normalized)) return t ? t(planKey('events.todoUnchecked')) : 'Unchecked a todo.'

  return humanizeOperation(normalized.replace(/:.+$/, ''), t)
}

export function humanizeChangedEntry(key: string, value: unknown, t?: PlanTranslator): string | null {
  const normalized = key.trim().toLowerCase()
  switch (normalized) {
    case 'steps_updated': {
      if (value === 'all') return t ? t(planKey('changes.allStepsUpdated')) : 'Updated all steps.'
      if (Array.isArray(value)) return t ? t(planKey('changes.stepsUpdated'), { count: value.length }) : `Updated ${pluralize('step', value.length)}.`
      const count = toNumber(value)
      return count !== undefined
        ? (t ? t(planKey('changes.stepsUpdated'), { count }) : `Updated ${pluralize('step', count)}.`)
        : (t ? t(planKey('changes.planStepsUpdated')) : 'Updated plan steps.')
    }
    case 'todos_updated': {
      if (value === 'all') return t ? t(planKey('changes.allTodosUpdated')) : 'Updated all todos.'
      if (Array.isArray(value)) return t ? t(planKey('changes.todosUpdated'), { count: value.length }) : `Updated ${pluralize('todo', value.length)}.`
      const count = toNumber(value)
      return count !== undefined
        ? (t ? t(planKey('changes.todosUpdated'), { count }) : `Updated ${pluralize('todo', count)}.`)
        : (t ? t(planKey('changes.planTodosUpdated')) : 'Updated plan todos.')
    }
    case 'batch_updated':
      return value === true
        ? (t ? t(planKey('changes.batchApplied')) : 'Batch update applied.')
        : (t ? t(planKey('events.batchNoop')) : 'No batch changes were applied.')
    case 'step_updates': {
      const count = toNumber(value)
      return count !== undefined ? (t ? t(planKey('changes.stepChangesApplied'), { count }) : `Applied ${countLabel(t, 'counts.stepChange', 'counts.stepChanges', 'step change', count)}.`) : null
    }
    case 'todo_updates': {
      const count = toNumber(value)
      return count !== undefined ? (t ? t(planKey('changes.todoChangesApplied'), { count }) : `Applied ${countLabel(t, 'counts.todoChange', 'counts.todoChanges', 'todo change', count)}.`) : null
    }
    case 'plan_reset':
      return value === true ? (t ? t(planKey('changes.planReset')) : 'Reset the plan.') : null
    case 'current_step_id_changed':
      return value === true ? (t ? t(planKey('changes.currentStepChanged')) : 'Changed the current step.') : null
    case 'steps_in_progress':
      return Array.isArray(value)
        ? (t ? t(planKey('changes.stepsMovedIntoProgress'), { count: value.length }) : `Moved ${pluralize('step', value.length)} into progress.`)
        : (t ? t(planKey('changes.stepMovedIntoProgress')) : 'Moved a step into progress.')
    case 'goal_status': {
      const text = toText(value)
      return text ? (t ? t(planKey('changes.goalStatus'), { status: text }) : `Goal status: ${text}.`) : null
    }
    case 'goal_id_changed':
      return value === true ? (t ? t(planKey('changes.activeGoalChanged')) : 'Changed the active goal.') : null
    case 'goal_reset':
      return value === true ? (t ? t(planKey('changes.activeGoalReset')) : 'Reset the active goal.') : null
    default:
      return t ? t(planKey('changes.genericChanged'), { key: titleCaseFromToolName(normalized), value: String(value) }) : `${titleCaseFromToolName(normalized)}: ${String(value)}`
  }
}
