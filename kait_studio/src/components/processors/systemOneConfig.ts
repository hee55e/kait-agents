import type { TranslationKey } from '../../locales'

export type SystemOneJsonPrimitive = string | number | boolean | null
export type SystemOneJsonValue =
  | SystemOneJsonPrimitive
  | SystemOneJsonValue[]
  | { [key: string]: SystemOneJsonValue }

export type SystemOneContent = string | SystemOneJsonValue[] | { [key: string]: SystemOneJsonValue }

export type SystemOneState = SystemOneContent
export type SystemOneQuestionType = 'choice' | 'score' | 'noul'

interface SystemOneQuestionBase {
  type: SystemOneQuestionType
  instructions: SystemOneContent
}

export interface SystemOneChoiceQuestion extends SystemOneQuestionBase {
  type: 'choice'
  criteria: Record<string, SystemOneContent | null>
}

export interface SystemOneScoreQuestion extends SystemOneQuestionBase {
  type: 'score'
  criteria: SystemOneContent[]
}

export interface SystemOneNoulQuestion extends SystemOneQuestionBase {
  type: 'noul'
  criteria?: {
    true?: SystemOneContent | null
    false?: SystemOneContent | null
  } | null
}

export type SystemOneQuestion =
  | SystemOneChoiceQuestion
  | SystemOneScoreQuestion
  | SystemOneNoulQuestion

export interface SystemOneConfig {
  provider: 'typesafe'
  model: string
  connector_id: 'typesafe'
  state_source: 'input' | 'override'
  state?: SystemOneState
  questions: Record<string, SystemOneQuestion>
  timeout: number
}

export interface SystemOneValidationIssue {
  path: string
  code:
    | 'required'
    | 'fixed_value'
    | 'invalid_type'
    | 'invalid_question'
    | 'invalid_criteria_count'
    | 'forbidden'
  message: string
}

export interface SystemOnePreset {
  id: 'customer_support_routing' | 'document_relevance' | 'npc_state_action'
  nameKey: string
  descriptionKey: string
  config: SystemOneConfig
}

const DEFAULT_TIMEOUT_SECONDS = 60
const FIXED_PROVIDER = 'typesafe'
const FIXED_MODEL = 'jev-latest'
const FIXED_CONNECTOR_ID = 'typesafe'

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isJsonValue(value: unknown): value is SystemOneJsonValue {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return true
  if (typeof value === 'number') return Number.isFinite(value)
  if (Array.isArray(value)) return value.every(isJsonValue)
  if (!isRecord(value)) return false
  return Object.values(value).every(isJsonValue)
}

function isSystemOneContent(value: unknown): value is SystemOneContent {
  return typeof value === 'string'
    || (Array.isArray(value) && value.every(isJsonValue))
    || (isRecord(value) && Object.values(value).every(isJsonValue))
}

export function isSystemOneState(value: unknown): value is SystemOneState {
  return isSystemOneContent(value)
}

function cloneJsonValue<T extends SystemOneJsonValue>(value: T): T {
  return structuredClone(value)
}

export function createSystemOneQuestion(type: SystemOneQuestionType): SystemOneQuestion {
  switch (type) {
    case 'choice':
      return {
        type,
        instructions: 'Choose the best matching option.',
        criteria: {
          option_a: null,
          option_b: null,
        },
      }
    case 'score':
      return {
        type,
        instructions: 'Score the state using the ordered levels below.',
        criteria: ['Lowest level', 'Highest level'],
      }
    case 'noul':
      return {
        type,
        instructions: 'Estimate the probability that the condition is true.',
        criteria: {
          true: 'Evidence supports the condition.',
          false: 'Evidence does not support the condition.',
        },
      }
  }
}

export const SYSTEM_ONE_DEFAULT_CONFIG: SystemOneConfig = {
  provider: FIXED_PROVIDER,
  model: FIXED_MODEL,
  connector_id: FIXED_CONNECTOR_ID,
  state_source: 'input',
  questions: {
    decision: createSystemOneQuestion('choice'),
  },
  timeout: DEFAULT_TIMEOUT_SECONDS,
}

function readQuestion(value: unknown): SystemOneQuestion | null {
  if (!isRecord(value)) return null
  const type = value.type
  const instructions = value.instructions
  if (type !== 'choice' && type !== 'score' && type !== 'noul') return null
  if (!isSystemOneContent(instructions)) return null

  if (type === 'choice') {
    if (!isRecord(value.criteria)) return null
    const criteria: Record<string, SystemOneContent | null> = Object.create(null)
    for (const [key, criterion] of Object.entries(value.criteria)) {
      if (criterion !== null && !isSystemOneContent(criterion)) return null
      criteria[key] = cloneJsonValue(criterion as SystemOneContent | null)
    }
    return { type, instructions: cloneJsonValue(instructions), criteria }
  }

  if (type === 'score') {
    if (!Array.isArray(value.criteria) || !value.criteria.every(isSystemOneContent)) return null
    return {
      type,
      instructions: cloneJsonValue(instructions),
      criteria: value.criteria.map((item) => cloneJsonValue(item)),
    }
  }

  if (value.criteria === undefined) {
    return { type, instructions: cloneJsonValue(instructions) }
  }
  if (value.criteria === null) return { type, instructions: cloneJsonValue(instructions), criteria: null }
  if (!isRecord(value.criteria)) return null
  const criteria: SystemOneNoulQuestion['criteria'] = {}
  if (Object.prototype.hasOwnProperty.call(value.criteria, 'true')) {
    if (value.criteria.true !== null && !isSystemOneContent(value.criteria.true)) return null
    criteria.true = cloneJsonValue(value.criteria.true as SystemOneContent | null)
  }
  if (Object.prototype.hasOwnProperty.call(value.criteria, 'false')) {
    if (value.criteria.false !== null && !isSystemOneContent(value.criteria.false)) return null
    criteria.false = cloneJsonValue(value.criteria.false as SystemOneContent | null)
  }
  return { type, instructions: cloneJsonValue(instructions), criteria }
}

export function normalizeSystemOneConfig(value: unknown): SystemOneConfig {
  const raw = isRecord(value) ? value : {}
  const questions: Record<string, SystemOneQuestion> = Object.create(null)
  if (isRecord(raw.questions)) {
    for (const [questionId, questionValue] of Object.entries(raw.questions)) {
      const question = readQuestion(questionValue)
      if (question) questions[questionId] = question
    }
  }

  const stateSource = raw.state_source === 'override' ? 'override' : 'input'
  const timeout = typeof raw.timeout === 'number' && Number.isFinite(raw.timeout)
    ? raw.timeout
    : DEFAULT_TIMEOUT_SECONDS
  const normalized: SystemOneConfig = {
    provider: FIXED_PROVIDER,
    model: typeof raw.model === 'string' ? raw.model : FIXED_MODEL,
    connector_id: FIXED_CONNECTOR_ID,
    state_source: stateSource,
    questions: isRecord(raw.questions)
      ? questions
      : structuredClone(SYSTEM_ONE_DEFAULT_CONFIG.questions),
    timeout,
  }
  if (stateSource === 'override' && isSystemOneState(raw.state)) {
    normalized.state = structuredClone(raw.state)
  }
  return normalized
}

export function validateSystemOneConfig(value: unknown, t?: (key: TranslationKey, params?: Record<string, string | number>) => string): SystemOneValidationIssue[] {
  const message = (key: string, fallback: string, params?: Record<string, string | number>) => t ? t(`processorEditor.systemOne.validation.${key}` as TranslationKey, params) : fallback
  const issues: SystemOneValidationIssue[] = []
  if (!isRecord(value)) {
    return [{ path: 'config', code: 'invalid_type', message: message('configObject', 'System One config must be a JSON object.') }]
  }

  for (const [key, expected] of [
    ['provider', FIXED_PROVIDER],
    ['connector_id', FIXED_CONNECTOR_ID],
  ] as const) {
    if (value[key] !== expected) {
      issues.push({ path: key, code: 'fixed_value', message: message('fixed', `${key} must be ${expected}.`, { field: key, expected }) })
    }
  }

  if (typeof value.model !== 'string' || !value.model.trim()) {
    issues.push({ path: 'model', code: 'required', message: message('modelRequired', 'A model alias or version ID is required.') })
  }
  const allowedFields = new Set(['provider', 'model', 'connector_id', 'state_source', 'state', 'questions', 'timeout', 'processor_type', 'error_handling', 'max_retries', 'skills'])
  for (const key of Object.keys(value)) {
    if (!allowedFields.has(key)) issues.push({ path: key, code: 'forbidden', message: message('unsupportedSetting', 'Unsupported processor setting.') })
  }

  if (value.state_source !== 'input' && value.state_source !== 'override') {
    issues.push({ path: 'state_source', code: 'invalid_type', message: message('stateSource', 'state_source must be input or override.') })
  }
  if (value.state_source === 'input' && Object.prototype.hasOwnProperty.call(value, 'state')) {
    issues.push({ path: 'state', code: 'forbidden', message: message('inputState', 'state is only allowed when state_source is override.') })
  }
  if (value.state_source === 'override' && !isSystemOneState(value.state)) {
    issues.push({ path: 'state', code: 'invalid_type', message: message('stateValue', 'Override state must be a string, object, or array.') })
  }

  if (typeof value.timeout !== 'number' || !Number.isInteger(value.timeout) || value.timeout < 1 || value.timeout > 60) {
    issues.push({ path: 'timeout', code: 'invalid_type', message: message('timeout', 'timeout must be an integer from 1 to 60 seconds.') })
  }

  if (!isRecord(value.questions) || Object.keys(value.questions).length === 0) {
    issues.push({ path: 'questions', code: 'required', message: message('questions', 'At least one keyed question is required.') })
    return issues
  }

  for (const [questionId, questionValue] of Object.entries(value.questions)) {
    const path = `questions.${questionId || '<empty>'}`
    if (!questionId.trim()) {
      issues.push({ path, code: 'required', message: message('questionId', 'Question IDs cannot be blank.') })
    }
    if (!isRecord(questionValue)) {
      issues.push({ path, code: 'invalid_question', message: message('questionObject', 'Question must be an object.') })
      continue
    }
    for (const key of Object.keys(questionValue)) {
      if (!['type', 'instructions', 'criteria'].includes(key)) issues.push({ path: `${path}.${key}`, code: 'forbidden', message: message('unsupportedQuestion', 'Unsupported question property.') })
    }
    const type = questionValue.type
    if (type !== 'choice' && type !== 'score' && type !== 'noul') {
      issues.push({ path: `${path}.type`, code: 'invalid_question', message: message('questionType', 'Question type must be choice, score, or noul.') })
      continue
    }
    if (!isSystemOneContent(questionValue.instructions)) {
      issues.push({ path: `${path}.instructions`, code: 'required', message: message('instructions', 'instructions must be a string, JSON object, or JSON array.') })
    }

    if (type === 'choice') {
      if (!isRecord(questionValue.criteria)) {
        issues.push({ path: `${path}.criteria`, code: 'invalid_type', message: message('choiceObject', 'Choice criteria must be a keyed object.') })
      } else {
        const entries = Object.entries(questionValue.criteria)
        if (entries.length < 1 || entries.length > 255) {
          issues.push({ path: `${path}.criteria`, code: 'invalid_criteria_count', message: message('choiceCount', 'Choice requires 1 to 255 options.') })
        }
        for (const [option, description] of entries) {
          if (!option.trim() || (description !== null && !isSystemOneContent(description))) {
            issues.push({ path: `${path}.criteria.${option}`, code: 'invalid_type', message: message('choiceValue', 'Choice option names must be non-blank and descriptions must be strings, JSON objects, JSON arrays, or null.') })
          }
        }
      }
    }

    if (type === 'score') {
      if (!Array.isArray(questionValue.criteria)) {
        issues.push({ path: `${path}.criteria`, code: 'invalid_type', message: message('scoreArray', 'Score criteria must be an ordered array.') })
      } else {
        if (questionValue.criteria.length < 2 || questionValue.criteria.length > 10) {
          issues.push({ path: `${path}.criteria`, code: 'invalid_criteria_count', message: message('scoreCount', 'Score requires 2 to 10 ordered levels.') })
        }
        questionValue.criteria.forEach((criterion, index) => {
          if (!isSystemOneContent(criterion)) {
            issues.push({ path: `${path}.criteria.${index}`, code: 'invalid_type', message: message('scoreValue', 'Score levels must be strings, JSON objects, or JSON arrays.') })
          }
        })
      }
    }

    if (type === 'noul' && questionValue.criteria !== undefined && questionValue.criteria !== null) {
      if (!isRecord(questionValue.criteria)) {
        issues.push({ path: `${path}.criteria`, code: 'invalid_type', message: message('noulObject', 'Noul criteria must be an object with true/false descriptions.') })
      } else {
        for (const [criterionKey, criterion] of Object.entries(questionValue.criteria)) {
          if ((criterionKey !== 'true' && criterionKey !== 'false') || (criterion !== null && !isSystemOneContent(criterion))) {
            issues.push({ path: `${path}.criteria.${criterionKey}`, code: 'invalid_type', message: message('noulValue', 'Noul criteria only supports true and false descriptions as strings, JSON objects, JSON arrays, or null.') })
          }
        }
      }
    }
  }

  return issues
}

export function canonicalizeSystemOneConfig(value: unknown): SystemOneConfig {
  const issues = validateSystemOneConfig(value)
  if (issues.length > 0) {
    throw new Error(issues.map((issue) => `${issue.path}: ${issue.message}`).join('\n'))
  }
  // Save validated data without trimming opaque IDs or replacing version pins.
  return structuredClone(value) as SystemOneConfig
}

export const SYSTEM_ONE_PRESETS: readonly SystemOnePreset[] = [
  {
    id: 'customer_support_routing',
    nameKey: 'processorEditor.systemOne.presets.customerSupport.name',
    descriptionKey: 'processorEditor.systemOne.presets.customerSupport.description',
    config: {
      provider: FIXED_PROVIDER,
      model: FIXED_MODEL,
      connector_id: FIXED_CONNECTOR_ID,
      state_source: 'input',
      timeout: DEFAULT_TIMEOUT_SECONDS,
      questions: {
        route: {
          type: 'choice',
          instructions: 'Route the customer request to the best support queue.',
          criteria: {
            billing: 'Charges, invoices, refunds, subscriptions, or payment methods.',
            technical: 'Product errors, setup failures, bugs, or integration issues.',
            account: 'Access, identity, permissions, security, or profile changes.',
          },
        },
        urgency: {
          type: 'score',
          instructions: 'Score urgency from 0 (routine) to 3 (critical).',
          criteria: [
            'Routine question with no operational impact.',
            'Limited inconvenience with a workaround.',
            'Material business impact or blocked workflow.',
            'Critical outage, security risk, or immediate financial harm.',
          ],
        },
        needs_human: {
          type: 'noul',
          instructions: 'Estimate the probability that a human support specialist is required.',
          criteria: {
            true: 'Policy exception, sensitive account action, or unresolved high-impact issue.',
            false: 'The request can be handled safely through normal automated guidance.',
          },
        },
      },
    },
  },
  {
    id: 'document_relevance',
    nameKey: 'processorEditor.systemOne.presets.documentRelevance.name',
    descriptionKey: 'processorEditor.systemOne.presets.documentRelevance.description',
    config: {
      provider: FIXED_PROVIDER,
      model: FIXED_MODEL,
      connector_id: FIXED_CONNECTOR_ID,
      state_source: 'input',
      timeout: DEFAULT_TIMEOUT_SECONDS,
      questions: {
        relevance: {
          type: 'choice',
          instructions: 'Classify how the document relates to the stated research need.',
          criteria: {
            directly_relevant: 'The document directly answers the central question.',
            partially_relevant: 'The document provides useful supporting context or evidence.',
            not_relevant: 'The document does not materially address the research need.',
          },
        },
        evidence_strength: {
          type: 'score',
          instructions: 'Score evidence strength from 0 (unsupported) to 3 (strong).',
          criteria: [
            'No usable evidence.',
            'Weak, indirect, or anecdotal evidence.',
            'Relevant evidence with meaningful limitations.',
            'Direct, well-supported, and decision-useful evidence.',
          ],
        },
        include: {
          type: 'noul',
          instructions: 'Estimate the probability that this document should be included in the working set.',
        },
      },
    },
  },
  {
    id: 'npc_state_action',
    nameKey: 'processorEditor.systemOne.presets.npcStateAction.name',
    descriptionKey: 'processorEditor.systemOne.presets.npcStateAction.description',
    config: {
      provider: FIXED_PROVIDER,
      model: FIXED_MODEL,
      connector_id: FIXED_CONNECTOR_ID,
      state_source: 'input',
      timeout: DEFAULT_TIMEOUT_SECONDS,
      questions: {
        action: {
          type: 'choice',
          instructions: 'Choose the most coherent next NPC action from the current world state.',
          criteria: {
            engage: { goal: 'Approach and interact', risk: 'Acceptable' },
            observe: { goal: 'Gather more information', risk: 'Low' },
            retreat: { goal: 'Create distance from danger', risk: 'High' },
          },
        },
        danger: {
          type: 'score',
          instructions: 'Score perceived danger from 0 (safe) to 4 (lethal).',
          criteria: ['Safe', 'Uneasy', 'Threatening', 'Severe danger', 'Lethal danger'],
        },
        can_act: {
          type: 'noul',
          instructions: 'Estimate the probability that the NPC can act now.',
          criteria: {
            true: ['Conscious', 'Not restrained', 'Has a valid action'],
            false: ['Incapacitated', 'Restrained', 'No valid action'],
          },
        },
      },
    },
  },
] as const

