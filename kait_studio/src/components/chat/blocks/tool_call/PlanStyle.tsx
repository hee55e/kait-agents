import { memo, useCallback, useMemo, useState, type Dispatch, type ReactNode, type SetStateAction } from 'react'
import { AlertCircle, CheckCircle2, CircleDashed, ClipboardList, Square, Target } from 'lucide-react'
import clsx from 'clsx'
import { useTranslation, type TranslationKey } from '../../../../locales'
import {
  buildMetrics,
  buildParsedPlanRequestView,
  buildParsedPlanView,
  dedupeStrings,
  hasStructuredPlanSummary,
  humanizeChangedEntry,
  humanizeOperation,
  humanizePlanEvent,
  isDisplayableGoalAction,
  resolveVisualTone,
  titleCaseFromToolName,
  type PlanStep,
  type PlanStyleProps,
  type PlanTodo,
} from './PlanModel'
import {
  buildToolCallErrorRowClassName,
  buildToolCallRootClassName,
  useToolCallSegmentChrome,
  type ToolCallVisualStatus,
} from './segmentChrome'
import { ToolCallSegmentHeader } from './ToolCallSegmentHeader'
import { DisclosureMotion } from '../../../ui/DisclosureMotion'

type PlanTranslator = (key: TranslationKey, params?: Record<string, string | number>) => string
const planKey = (suffix: string): TranslationKey => `toolSegments.plan.${suffix}` as TranslationKey

function CountPill({ label, count, className }: { label: string; count: number; className?: string }) {
  if (count <= 0) return null
  return (
    <span className={className || 'inline-flex shrink-0 items-center gap-1 rounded-full border border-ide-border bg-[var(--bg-secondary)] px-1.5 py-0.5 text-[10px] leading-none text-ide-muted'}>
      <span>{label}</span>
      <span className="font-mono text-ide-text">{count}</span>
    </span>
  )
}

function MetaPill({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <span className={className || 'inline-flex shrink-0 items-center rounded-full border border-ide-border bg-[var(--bg-secondary)] px-1.5 py-0.5 text-[10px] leading-none text-ide-muted'}>
      {children}
    </span>
  )
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
}

function getNestedRecord(record: Record<string, unknown> | null, key: string): Record<string, unknown> | null {
  return asRecord(record?.[key])
}

function toText(value: unknown): string | undefined {
  if (typeof value === 'string' && value.trim()) return value.trim()
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  return undefined
}

function shortId(value: unknown): string | null {
  const text = toText(value)
  if (!text) return null
  const compact = text.replace(/[^a-zA-Z0-9]/g, '')
  if (!compact) return null
  return `#${compact.slice(-4)}`
}

function readPlanCallId(block: unknown): string | null {
  const record = asRecord(block)
  const metadata = getNestedRecord(record, 'metadata') || getNestedRecord(record, 'meta')
  return (
    shortId(record?.callId) ||
    shortId(record?.call_id) ||
    shortId(record?.toolCallId) ||
    shortId(record?.tool_call_id) ||
    shortId(record?.id) ||
    shortId(metadata?.callId) ||
    shortId(metadata?.call_id) ||
    shortId(metadata?.toolCallId) ||
    shortId(metadata?.tool_call_id)
  )
}

function compactActionLabel(operation: string, events: string[], t: PlanTranslator): string {
  const normalized = operation.trim().toLowerCase()
  if (events.some((event) => event.toLowerCase().startsWith('step_completed'))) return t(planKey('compact.completeStep'))
  if (events.some((event) => event.toLowerCase().startsWith('auto_advanced'))) return t(planKey('compact.advanceStep'))
  if (events.some((event) => event.toLowerCase().startsWith('todo_toggled'))) return t(planKey('compact.toggleTodo'))
  if (normalized === 'complete_step') return t(planKey('compact.completeStep'))
  if (normalized === 'update_step') return t(planKey('compact.updateStep'))
  if (normalized === 'batch_update') return t(planKey('compact.batchUpdate'))
  if (normalized === 'advance') return t(planKey('compact.advanceStep'))
  if (normalized === 'goal') return t(planKey('terms.goal'))
  if (normalized === 'set') return t(planKey('compact.setPlan'))
  return normalized.replace(/_/g, ' ') || t(planKey('compact.planUpdate'))
}

function compactTargetLabel(block: unknown, currentStepIndex: number | undefined, t: PlanTranslator): string | null {
  const record = asRecord(block)
  const args = asRecord(record?.arguments) || asRecord(record?.args) || asRecord(record?.input) || asRecord(record?.request)
  const rawIndex = args?.step_index ?? args?.stepIndex ?? record?.step_index ?? record?.stepIndex
  if (typeof rawIndex === 'number' && Number.isFinite(rawIndex)) return t(planKey('labels.stepNumber'), { number: rawIndex + 1 })
  if (typeof currentStepIndex === 'number' && currentStepIndex >= 0) return t(planKey('labels.stepNumber'), { number: currentStepIndex + 1 })
  const stepId = toText(args?.step_id) || toText(args?.stepId) || toText(record?.step_id) || toText(record?.stepId)
  if (stepId) return t(planKey('labels.stepId'), { id: stepId })
  const todoId = toText(args?.todo_id) || toText(args?.todoId) || toText(record?.todo_id) || toText(record?.todoId)
  if (todoId) return t(planKey('labels.todoId'), { id: todoId })
  return null
}

function isActiveGoalStatus(status?: string): boolean {
  const normalized = status?.trim().toLowerCase()
  return Boolean(normalized && ['active', 'running', 'resumed', 'resume'].includes(normalized))
}

function isClosedGoalStatus(status?: string): boolean {
  const normalized = status?.trim().toLowerCase()
  return Boolean(normalized && ['complete', 'completed', 'paused', 'blocked', 'budget_limited', 'cleared'].includes(normalized))
}

function GoalMark({ active, t, size = 11 }: { active: boolean; t: PlanTranslator; size?: number }) {
  return (
    <span className="relative inline-flex h-3.5 w-3.5 shrink-0 items-center justify-center text-sky-500" aria-label={active ? t(planKey('aria.activeGoal')) : t(planKey('terms.goal'))}>
      {active ? <span className="absolute inset-0 rounded-full border border-sky-500/30 border-t-sky-500 animate-spin" aria-hidden="true" /> : null}
      <Target size={size} strokeWidth={2.2} />
    </span>
  )
}

function GoalRuntimePill({ count, active, t, className }: { count: number; active: boolean; t: PlanTranslator; className?: string }) {
  if (count <= 0) return null
  return (
    <span className={className || 'inline-flex shrink-0 items-center gap-1.5 rounded-full border border-ide-border bg-[var(--bg-secondary)] px-1.5 py-0.5 text-[10px] leading-none text-ide-muted'}>
      <GoalMark active={active} t={t} />
      <span>{t(planKey('terms.goalRuntime'))}</span>
      <span className="font-mono text-ide-text">{t(planKey('labels.cycleNumber'), { count })}</span>
    </span>
  )
}

function StepGlyph({ status }: { status: PlanStep['status'] }) {
  if (status === 'completed') return <CheckCircle2 size={12} className="mt-0.5 shrink-0 text-emerald-500" />
  if (status === 'in_progress') return <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-sky-400" aria-hidden="true" />
  return <CircleDashed size={12} className="mt-0.5 shrink-0 text-ide-muted" />
}

function TodoGlyph({ done }: { done: boolean }) {
  return done ? <CheckCircle2 size={12} className="mt-0.5 shrink-0 text-emerald-500" /> : <Square size={12} className="mt-0.5 shrink-0 text-ide-muted" />
}

function TraceGroup({ title, count, children }: { title: string; count: number; children: React.ReactNode }) {
  if (count <= 0) return null
  return (
    <section className="space-y-1.5">
      <div className="flex items-center gap-1.5 text-[10px] font-medium uppercase tracking-[0.12em] text-ide-muted">
        <span>{title}</span>
        <span className="font-mono text-ide-muted">{count}</span>
      </div>
      <div className="space-y-1">{children}</div>
    </section>
  )
}

function PlanStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: PlanStyleProps) {
  const { t } = useTranslation()
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded: Dispatch<SetStateAction<boolean>> = propSetExpanded ?? setLocalExpanded

  const parsed = useMemo(() => buildParsedPlanView(block.result, block.toolName), [block.result, block.toolName])
  const requestView = useMemo(() => buildParsedPlanRequestView(block), [block])
  const hasResultPlanBody = parsed.steps.length > 0 || parsed.todos.length > 0
  const displaySteps = hasResultPlanBody ? parsed.steps : requestView.steps
  const displayTodos = hasResultPlanBody ? parsed.todos : requestView.todos
  const isUsingToolCallBody = !parsed.error && !hasResultPlanBody && (displaySteps.length > 0 || displayTodos.length > 0)
  const canHydrateRequestGoal = !parsed.error
  const displayParsed = useMemo(() => ({
    ...parsed,
    title: isUsingToolCallBody && requestView.title ? requestView.title : parsed.title,
    operation: parsed.operation === titleCaseFromToolName(block.toolName) && requestView.operation
      ? requestView.operation
      : (parsed.operation || requestView.operation || titleCaseFromToolName(block.toolName)),
    scope: parsed.scope || requestView.scope,
    currentStepIndex: parsed.currentStepIndex ?? requestView.currentStepIndex,
    objective: parsed.objective || (canHydrateRequestGoal ? requestView.objective : undefined),
    goalAction: parsed.goalAction || (canHydrateRequestGoal ? requestView.goalAction : undefined),
    goalStatus: parsed.goalStatus || (canHydrateRequestGoal ? requestView.goalStatus : undefined),
    steps: displaySteps,
    todos: displayTodos,
  }), [block.toolName, canHydrateRequestGoal, displaySteps, displayTodos, isUsingToolCallBody, parsed, requestView])
  const metrics = useMemo(() => buildMetrics(displayParsed), [displayParsed])
  const tone = resolveVisualTone(block, displayParsed, metrics)
  const stepCount = displaySteps.length || metrics.stepTotal
  const todoCount = displayTodos.length || metrics.todoTotal
  const hasRequestGoal = canHydrateRequestGoal && Boolean(requestView.objective || requestView.goalStatus || isDisplayableGoalAction(requestView.goalAction))
  const hasParsedGoal = Boolean(displayParsed.objective || displayParsed.goalStatus || isDisplayableGoalAction(displayParsed.goalAction) || parsed.goalIncluded === true)
  const hasGoal = Boolean((parsed.goalFound === false && !hasRequestGoal) ? false : (hasParsedGoal || hasRequestGoal))
  const explicitGoalCycleCount = parsed.goalCycleCount || (canHydrateRequestGoal ? requestView.goalCycleCount : undefined)
  const goalCycleCount = hasGoal ? (explicitGoalCycleCount || 1) : 0
  const isGoalActive = hasGoal && (isActiveGoalStatus(displayParsed.goalStatus) || (!isClosedGoalStatus(displayParsed.goalStatus) && tone === 'running'))
  const hasStructuredSummary = useMemo(() => hasStructuredPlanSummary(parsed.summary), [parsed.summary])
  const activityLines = useMemo(() => dedupeStrings([
    parsed.message,
    ...parsed.events.map((event) => humanizePlanEvent(event, t)),
    ...Object.entries(parsed.changed || {}).map(([key, value]) => humanizeChangedEntry(key, value, t)),
    !parsed.message && parsed.events.length === 0 && !parsed.changed ? humanizeOperation(displayParsed.operation, t) : null,
    parsed.summary && !hasStructuredSummary && parsed.summary !== parsed.message ? parsed.summary : null,
  ]), [displayParsed.operation, hasStructuredSummary, parsed.changed, parsed.events, parsed.message, parsed.summary, t])
  const primaryActivity = activityLines[0] || humanizeOperation(displayParsed.operation, t) || t(planKey('messages.planStateUpdated'))
  const omittedSummary = !parsed.error && parsed.planIncluded === false && parsed.steps.length === 0 && parsed.todos.length === 0 && displaySteps.length === 0
    ? t(planKey('messages.checklistLivesInComposer'))
    : null
  const fallbackDetailText = parsed.rawText && !activityLines.includes(parsed.rawText) ? parsed.rawText : null
  const fallbackDetailTextForDisplay = fallbackDetailText
  const detailLines = dedupeStrings([
    ...activityLines.slice(1),
    omittedSummary,
    fallbackDetailTextForDisplay,
  ])
  const canExpand = Boolean(parsed.error || detailLines.length > 0 || stepCount > 0 || todoCount > 0 || goalCycleCount > 0)
  const handleToggleExpanded = useCallback(() => {
    setExpanded((value) => !value)
  }, [setExpanded])
  const displayGoalAction = isDisplayableGoalAction(displayParsed.goalAction) ? displayParsed.goalAction : undefined
  const goalLabel = displayParsed.objective || displayParsed.goalStatus || displayGoalAction || t(planKey('messages.goalStateUpdated'))
  const isProcessing = tone === 'running'
  const actionLabel = compactActionLabel(displayParsed.operation, parsed.events, t)
  const targetLabel = compactTargetLabel(block, displayParsed.currentStepIndex, t)
  const callIdLabel = readPlanCallId(block)

  const { mode, chrome } = useToolCallSegmentChrome('token')
  const visualStatus: ToolCallVisualStatus = tone === 'error' ? 'error' : tone === 'interrupted' ? 'interrupted' : tone === 'running' ? 'running' : 'done'
  const chipClassName = chrome.staticChipClassName

  return (
    <div
      className={clsx('my-1', buildToolCallRootClassName(chrome, visualStatus, { interactive: canExpand }))}
      role="region"
      aria-label={t(planKey('aria.planToolOutput'), { operation: displayParsed.operation })}
      data-segment-family="token"
      data-segment-mode={mode}
    >
      <ToolCallSegmentHeader
        chrome={chrome}
        status={visualStatus}
        icon={ClipboardList}
        label={t(planKey('identity'))}
        title={displayParsed.operation}
        canExpand={canExpand}
        expanded={expanded}
        onToggleExpanded={handleToggleExpanded}
        expandLabel={t(planKey('aria.expandTrace'))}
        collapseLabel={t(planKey('aria.collapseTrace'))}
        expandIconSize={12}
      >
        <MetaPill className={chipClassName}>{actionLabel}</MetaPill>
        {targetLabel ? <MetaPill className={chipClassName}>{targetLabel}</MetaPill> : null}
        {callIdLabel ? <MetaPill className={chipClassName}>{callIdLabel}</MetaPill> : null}
        <CountPill className={chipClassName} label={t(planKey('terms.steps'))} count={stepCount} />
        <GoalRuntimePill className={chipClassName} count={goalCycleCount} active={isGoalActive} t={t} />
        <CountPill className={chipClassName} label={t(planKey('terms.todos'))} count={todoCount} />
        <span className={chrome.secondaryLabelClassName}>{displayParsed.title}</span>
      </ToolCallSegmentHeader>

      <div
        className={clsx(chrome.summaryClassName, isProcessing && 'kait-loading-text')}
        data-loading-text={isProcessing ? (parsed.error ? t(planKey('messages.planUpdateFailed')) : primaryActivity) : undefined}
      >
        {parsed.error ? t(planKey('messages.planUpdateFailed')) : primaryActivity}
      </div>

      {canExpand ? (
        <DisclosureMotion open={expanded} className="mt-1.5" bodyClassName="space-y-1.5 border-t border-ide-border/45 pt-1.5 text-[10.5px] leading-4 text-ide-muted">
          {parsed.error ? (
            <div className={buildToolCallErrorRowClassName(chrome)}>
              <div className="flex items-start gap-1.5">
                <AlertCircle size={12} className="mt-0.5 shrink-0" />
                <span className="break-words">{parsed.error}</span>
              </div>
            </div>
          ) : null}

          <TraceGroup title={t(planKey('terms.step'))} count={stepCount}>
            {displaySteps.length > 0 ? displaySteps.map((step, index) => (
              <div key={step.id} className="grid grid-cols-[14px_minmax(0,1fr)] gap-1.5">
                <StepGlyph status={step.status} />
                <span className={clsx('break-words', step.status === 'completed' ? 'text-ide-muted line-through decoration-ide-muted' : 'text-ide-text')}>
                  {index + 1}. {step.text}
                </span>
              </div>
            )) : <div className="text-ide-muted">{t(planKey('messages.stepsTrackedInComposer'), { count: stepCount })}</div>}
          </TraceGroup>

          <TraceGroup title={t(planKey('terms.goal'))} count={goalCycleCount}>
            <div className="grid grid-cols-[14px_minmax(0,1fr)] gap-1.5">
              <GoalMark active={isGoalActive} t={t} size={12} />
              <span className="break-words text-ide-text">{goalLabel}</span>
            </div>
          </TraceGroup>

          <TraceGroup title={t(planKey('terms.todo'))} count={todoCount}>
            {displayTodos.length > 0 ? displayTodos.map((todo: PlanTodo) => (
              <div key={todo.id} className="grid grid-cols-[14px_minmax(0,1fr)] gap-1.5">
                <TodoGlyph done={todo.done} />
                <span className={clsx('break-words', todo.done ? 'text-ide-muted line-through decoration-ide-muted' : 'text-ide-text')}>
                  {todo.text}
                </span>
              </div>
            )) : <div className="text-ide-muted">{t(planKey('messages.todosTrackedInComposer'), { count: todoCount })}</div>}
          </TraceGroup>

          {detailLines.length > 0 ? (
            <div className="space-y-0.5 border-t pt-1.5">
              {detailLines.map((line) => (
                <div key={line} className="break-words">{line}</div>
              ))}
            </div>
          ) : null}
        </DisclosureMotion>
      ) : null}
    </div>
  )
}

export default memo(PlanStyle)
