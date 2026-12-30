import type { AskQuestion } from '../contracts/sse'
import { translate, type Locale, type TranslationKey } from '../../../locales'

type UnknownRecord = Record<string, unknown>

export type HitlRiskLevel = 'high' | 'moderate' | 'safe'

/** interrupt_type === 'question': an ASK decision, not an approval gate. */
export const HITL_INPUT_TYPE_QUESTION = 'question'

export interface HitlNormalizedIntent {
  prompt: string
  reason?: string
  toolName?: string
  toolArgs?: UnknownRecord | string
  riskLevel?: HitlRiskLevel
  inputType: string
  choices: string[]
  /**
   * ASK question set. Authoritative for inputType 'question'; `choices` is only
   * a degraded flat projection of the first question's labels.
   */
  questions: AskQuestion[]
  pendingOutput?: unknown
  checkpointId?: string
  resumeToken?: string
  sessionId?: string
  executionId?: string
  status?: string
  statusMessage?: string
}

export interface HitlIntentSummary {
  title: string
  action: string
  target?: string
  method?: string
  reason?: string
}

const TOOL_ACTION_RULES: Array<[RegExp, TranslationKey]> = [
  [/(delete|remove|unlink|drop|purge|(?:^|[_-])rm(?:$|[_-]))/, 'chat.hitl.intent.delete'],
  [/(write|edit|update|modify|replace|patch)/, 'chat.hitl.intent.modify'],
  [/(create|new|mkdir|touch|generate|init)/, 'chat.hitl.intent.create'],
  [/(move|rename|relocate)/, 'chat.hitl.intent.move'],
  [/(copy|duplicate|clone)/, 'chat.hitl.intent.copy'],
  [/(read|list|ls|cat|search|find|scan|inspect)/, 'chat.hitl.intent.read'],
  [/(exec|run|shell|terminal|command|bash|powershell)/, 'chat.hitl.intent.execute'],
]

const TARGET_HINT_KEYS = new Set([
  'path',
  'file',
  'filepath',
  'file_path',
  'target',
  'target_path',
  'destination',
  'dest',
  'directory',
  'dir',
  'url',
  'uri',
  'resource',
  'resource_id',
  'name',
  'key',
  'id',
])

const METHOD_HINT_KEYS = new Set([
  'command',
  'cmd',
  'script',
  'query',
  'pattern',
  'action',
  'mode',
  'operation',
])

function isRecord(value: unknown): value is UnknownRecord {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function pickValue(source: UnknownRecord, keys: string[]): unknown {
  for (const key of keys) {
    if (key in source) return source[key]
  }
  return undefined
}

function pickString(source: UnknownRecord, keys: string[]): string | undefined {
  const value = pickValue(source, keys)
  if (typeof value !== 'string') return undefined
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : undefined
}

function normalizeStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value
    .filter((item): item is string => typeof item === 'string')
    .map((item) => item.trim())
    .filter((item) => item.length > 0)
}

function normalizeInputType(raw: unknown): string {
  if (typeof raw !== 'string') return 'approval'
  const normalized = raw.trim().toLowerCase()
  return normalized || 'approval'
}

/**
 * Shared ASK question normalizer. Every surface that carries a question payload
 * (stream event, runtime actionability projection, card) has to agree on which
 * questions are answerable, otherwise one surface renders options another one
 * already dropped.
 */
export function normalizeAskQuestions(raw: unknown): AskQuestion[] {
  if (!Array.isArray(raw)) return []
  const questions: AskQuestion[] = []
  for (const item of raw) {
    if (!isRecord(item)) continue
    const question = typeof item.question === 'string' ? item.question.trim() : ''
    const header = typeof item.header === 'string' ? item.header.trim() : ''
    if (!question || !header || !Array.isArray(item.options)) continue

    const options = item.options
      .filter(isRecord)
      .map((option) => ({
        label: typeof option.label === 'string' ? option.label.trim() : '',
        description: typeof option.description === 'string' ? option.description.trim() : '',
      }))
      .filter((option) => option.label.length > 0)

    // 선택지가 없는 질문은 오너가 답할 수 없다. 빈 모달을 띄우느니 통째로 버리고
    // 승인 카드로 떨어지게 두는 편이 낫다.
    if (options.length === 0) continue

    questions.push({
      question,
      header,
      multi_select: item.multi_select === true,
      options,
    })
  }
  return questions
}

export function normalizeRiskLevel(raw: unknown): HitlRiskLevel | undefined {
  if (typeof raw !== 'string') return undefined
  const normalized = raw.trim().toLowerCase()
  if (normalized === 'high' || normalized === 'moderate' || normalized === 'safe') {
    return normalized
  }
  if (normalized === 'medium') return 'moderate'
  if (normalized === 'low') return 'safe'
  return undefined
}

function normalizeToolArgs(raw: unknown): UnknownRecord | string | undefined {
  if (isRecord(raw)) return raw
  if (typeof raw !== 'string') return undefined
  const trimmed = raw.trim()
  return trimmed.length > 0 ? trimmed : undefined
}

function tryParseJsonObject(raw: string): UnknownRecord | null {
  try {
    const parsed = JSON.parse(raw)
    return isRecord(parsed) ? parsed : null
  } catch {
    return null
  }
}

function findNamedString(
  value: unknown,
  keys: Set<string>,
  depth = 0
): string | undefined {
  if (depth > 3) return undefined
  if (typeof value === 'string') return undefined
  if (Array.isArray(value)) {
    for (const item of value) {
      const nested = findNamedString(item, keys, depth + 1)
      if (nested) return nested
    }
    return undefined
  }
  if (!isRecord(value)) return undefined

  for (const [key, fieldValue] of Object.entries(value)) {
    if (!keys.has(key.toLowerCase())) continue
    if (typeof fieldValue !== 'string') continue
    const trimmed = fieldValue.trim()
    if (trimmed.length > 0) return trimmed
  }

  for (const fieldValue of Object.values(value)) {
    const nested = findNamedString(fieldValue, keys, depth + 1)
    if (nested) return nested
  }
  return undefined
}

function truncate(value: string, maxLength = 120): string {
  if (value.length <= maxLength) return value
  return `${value.slice(0, maxLength - 1)}…`
}

function inferAction(toolName: string | undefined, inputType: string, locale: Locale): string {
  // 질문은 도구 이름으로 행위를 추론하면 안 된다. 그렇게 하면 ask 도구가
  // "Run ask"로 표시돼서, 실행 승인을 요구하는 것처럼 읽힌다.
  if (inputType === HITL_INPUT_TYPE_QUESTION) return translate('chat.hitl.intent.answer', locale)

  if (!toolName) {
    if (inputType === 'input') return translate('chat.hitl.intent.submitInput', locale)
    if (inputType === 'choice') return translate('chat.hitl.intent.selectOption', locale)
    return translate('chat.hitl.intent.approvePending', locale)
  }

  const normalized = toolName.toLowerCase()
  for (const [pattern, actionLabel] of TOOL_ACTION_RULES) {
    if (pattern.test(normalized)) return translate(actionLabel, locale)
  }
  return translate('chat.hitl.intent.runTool', locale, { tool: toolName })
}

function inferTitle(inputType: string, toolName: string | undefined, locale: Locale): string {
  if (inputType === HITL_INPUT_TYPE_QUESTION) return translate('chat.hitl.intent.decisionNeeded', locale)
  if (inputType === 'input') return translate('chat.hitl.intent.inputNeeded', locale)
  if (inputType === 'choice') return translate('chat.hitl.intent.choiceNeeded', locale)
  if (toolName) return translate('chat.hitl.intent.reviewExecution', locale)
  return translate('chat.hitl.intent.reviewApproval', locale)
}

function extractTarget(toolArgs?: UnknownRecord | string): string | undefined {
  if (!toolArgs) return undefined
  if (typeof toolArgs === 'string') {
    const parsed = tryParseJsonObject(toolArgs)
    if (!parsed) return undefined
    const target = findNamedString(parsed, TARGET_HINT_KEYS)
    return target ? truncate(target) : undefined
  }
  const target = findNamedString(toolArgs, TARGET_HINT_KEYS)
  return target ? truncate(target) : undefined
}

function extractMethod(toolArgs?: UnknownRecord | string): string | undefined {
  if (!toolArgs) return undefined
  if (typeof toolArgs === 'string') {
    return truncate(toolArgs, 160)
  }
  const method = findNamedString(toolArgs, METHOD_HINT_KEYS)
  return method ? truncate(method, 160) : undefined
}

export function normalizeHitlIntent(
  source: UnknownRecord | null | undefined,
  locale: Locale = 'en'
): HitlNormalizedIntent {
  const payload = isRecord(source) ? source : {}
  const inputType = normalizeInputType(
    pickValue(payload, ['interrupt_type', 'interruptType', 'input_type', 'inputType'])
  )
  const rawToolArgs = pickValue(payload, [
    'tool_args',
    'toolArgs',
    'skeleton_args',
    'skeletonArgs',
  ])

  return {
    prompt: pickString(payload, ['message', 'prompt']) || translate('chat.hitl.intent.approvalRequired', locale),
    reason: pickString(payload, ['reason', 'message', 'prompt']),
    toolName: pickString(payload, ['tool_name', 'toolName']),
    toolArgs: normalizeToolArgs(rawToolArgs),
    riskLevel: normalizeRiskLevel(pickValue(payload, ['risk_level', 'riskLevel'])),
    inputType,
    choices: normalizeStringList(payload.choices),
    questions: normalizeAskQuestions(pickValue(payload, ['questions'])),
    pendingOutput: pickValue(payload, ['pending_output', 'pendingOutput']),
    checkpointId: pickString(payload, ['checkpoint_id', 'checkpointId']),
    resumeToken: pickString(payload, ['resume_token', 'resumeToken']),
    sessionId: pickString(payload, ['session_id', 'sessionId']),
    executionId: pickString(payload, ['execution_id', 'executionId']),
    status: pickString(payload, ['status']),
    statusMessage: pickString(payload, ['status_message', 'statusMessage']),
  }
}

export function buildHitlIntentSummary(intent: HitlNormalizedIntent, locale: Locale = 'en'): HitlIntentSummary {
  return {
    title: inferTitle(intent.inputType, intent.toolName, locale),
    action: inferAction(intent.toolName, intent.inputType, locale),
    target: extractTarget(intent.toolArgs),
    method: extractMethod(intent.toolArgs),
    reason: intent.reason,
  }
}
