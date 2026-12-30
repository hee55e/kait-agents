import apiClient from '../../api/client'
import { findApprovalRequest, responseFromSavedRequest, submitOnboardingRequest, type ManagerTransportResponse } from './onboardingApproval'
import type { AIInstance, ProcessorUnit } from '../../api/aiCore.contract'
import { invalidateAICatalogResourceCaches } from '../../resources/aiCatalogResource'
import { invalidateProcessorsCache } from '../../resources/processorDiscoveryResource'
import type {
  ActivatedOnboardingResources,
  AIManagerCatalogItem,
  AIManagerHandshake,
  AIManagerWorkflowReceipt,
  OnboardingPreflight,
  OnboardingResourceState,
  OnboardingRoleDefinition,
  SignupSelection,
  AIManagerApplyReceipt,
  OnboardingStoredWorkflow,
} from './onboarding.contract'

interface AIManagerResponse {
  success: boolean
  action: string
  data?: Record<string, unknown>
  error?: {
    code?: string
    message?: string
    retryable?: boolean
  }
  warnings?: string[]
}

import { PROJECT_RESEARCH_CASE, PROJECT_RESEARCH_PROMPT, PROJECT_RESEARCH_ROLE } from './projectResearchSample'

interface ProvisionParams {
  role: Pick<OnboardingRoleDefinition, 'description' | 'category'>
  name: string
  purpose: string
  providerId: string
  modelId: string
  authMode?: string
  toolNames: string[]
  skillNames: string[]
  idempotencyKey: string
  requestDigest?: string
  sample?: true
  signup?: true
  effort?: string
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function unwrapManagerResponse(value: unknown): AIManagerResponse {
  const source = isRecord(value) ? value : {}
  const output = isRecord(source.output) ? source.output : source
  const candidate = isRecord(output.result)
    ? output.result
    : isRecord(output.data) && typeof output.success !== 'boolean'
      ? output.data
      : output
  if (!isRecord(candidate)) {
    throw new Error('AI Manager returned an unreadable response.')
  }
  return candidate as unknown as AIManagerResponse
}

function requireManagerResponse(response: ManagerTransportResponse): AIManagerResponse {
  const payload = unwrapManagerResponse(response)
  if (response.success === false || payload.success === false) {
    const message = payload.error?.message || response.error || 'AI Manager request failed.'
    throw new Error(message)
  }
  return payload
}

async function executeAIManager(inputs: Record<string, unknown>, retryKey: string): Promise<AIManagerResponse> {
  return requireManagerResponse(await submitOnboardingRequest(inputs, retryKey))
}

export async function loadOnboardingPreflight(journey: string): Promise<OnboardingPreflight> {
  // One review at a time. Reloads replay saved results, never a decision or effect.
  const requests = [
    { action: 'handshake' },
    { action: 'catalog', kinds: ['provider', 'model', 'auth_readiness'], limit: 100 },
    { action: 'catalog', kinds: ['tool'], limit: 100 },
    { action: 'catalog', kinds: ['skill'], limit: 100 },
    { action: 'catalog', kinds: ['ai'], limit: 100 },
  ]
  const responses: AIManagerResponse[] = []
  for (const [index, inputs] of requests.entries()) {
    const key = `onboarding:${journey}:preflight:${index}`
    const response = await executeAIManager(inputs, key)
    if (inputs.action === 'catalog') {
      const items = response.data?.items
      if (!Array.isArray(items)) throw new Error('AI Manager returned an invalid catalog page.')
      const combined = [...items]
      const seen = new Set<string>()
      let cursor = response.data?.next_cursor
      let page = 1
      while (typeof cursor === 'string' && cursor) {
        if (seen.has(cursor) || page > 100) throw new Error('Catalog pagination could not complete. No partial catalog was accepted.')
        seen.add(cursor)
        const next = await executeAIManager({ ...inputs, cursor }, `${key}:page:${page}`)
        if (!Array.isArray(next.data?.items)) throw new Error('AI Manager returned an invalid catalog page.')
        combined.push(...next.data.items)
        cursor = next.data.next_cursor
        page += 1
      }
      response.data = { ...response.data, items: combined }
    }
    responses.push(response)
  }
  const [handshakeResponse, ...catalogResponses] = responses
  const handshake = handshakeResponse.data?.handshake
  const catalogPages = catalogResponses.map((response) => response.data?.items)
  if (!isRecord(handshake) || catalogPages.some((items) => !Array.isArray(items))) {
    throw new Error('AI Manager preflight did not return the required handshake and catalog receipts.')
  }
  return {
    handshake: handshake as unknown as AIManagerHandshake,
    catalog: catalogPages.flatMap((items) => (items as unknown[]).filter(isRecord)) as unknown as AIManagerCatalogItem[],
  }
}

export async function loadOnboardingResources(dismissed: boolean, journey: string): Promise<OnboardingResourceState> {
  const preflight = await loadOnboardingPreflight(journey)
  const hasAI = preflight.catalog.some((item) => item.kind === 'ai')
  if (dismissed) return { preflight, shouldShow: false, reason: 'dismissed' }
  if (hasAI) return { preflight, shouldShow: false, reason: 'complete' }
  return { preflight, shouldShow: true, reason: 'first_run' }
}

export async function loadProjectResearchResources(resumeOrForce: boolean): Promise<{ shouldShow: true; reason: 'first_run' } | null> {
  // Only route eligibility here. Neither account needs provider or AI Manager discovery before seeing Studio/the sample.
  if (!resumeOrForce && (await apiClient.listAIInstances(0, 1)).length) return null
  return { shouldShow: true, reason: 'first_run' }
}

export function getCatalogItems(catalog: AIManagerCatalogItem[], kind: AIManagerCatalogItem['kind']): AIManagerCatalogItem[] {
  return catalog.filter((item) => item.kind === kind && item.id)
}

export function providerIdForModel(model: AIManagerCatalogItem): string | null {
  const summary = model.summary || ''
  const match = summary.match(/(?:^|·\s*)provider=([^·]+)/i)
  return match?.[1]?.trim() || null
}

export function authModeForProvider(catalog: AIManagerCatalogItem[], providerId: string): string | undefined {
  const auth = catalog.find((item) => item.kind === 'auth_readiness' && item.id === providerId)
  const summary = auth?.summary || ''
  const first = summary.split('·')[0]?.trim()
  return first && first !== 'available' && first !== 'setup_required' ? first : undefined
}

export function defaultModelForProvider(catalog: AIManagerCatalogItem[], providerId: string): AIManagerCatalogItem | null {
  const models = getCatalogItems(catalog, 'model').filter((item) => providerIdForModel(item) === providerId)
  return models.find((item) => item.readiness === 'ready') || models[0] || null
}

export async function refreshOnboardingCatalogs(): Promise<{
  aiInstances: AIInstance[]
  processors: ProcessorUnit[]
}> {
  invalidateAICatalogResourceCaches()
  invalidateProcessorsCache()
  const [aiInstances, processors] = await Promise.all([
    apiClient.listAIInstances(),
    apiClient.listProcessors(),
  ])
  return { aiInstances, processors }
}

export function workflowIsVerified(workflow: AIManagerWorkflowReceipt | null | undefined): boolean {
  return Boolean(
    workflow
      && workflow.mutation_state === 'applied'
      && workflow.verification_state === 'passed'
      && workflow.verification?.status === 'passed'
      && workflow.receipt?.ai_instance_id,
  )
}

export async function provisionOnboardingAI(params: ProvisionParams): Promise<AIManagerWorkflowReceipt> {
  const retryKey = `create:${params.idempotencyKey}`
  const saved = await findApprovalRequest(retryKey)
  if (params.requestDigest && !saved) {
    throw new Error('No saved approval receipt exists for this workflow. Inspect the existing AI before starting another request.')
  }
  if (saved?.status !== 'completed' && params.signup && (params.providerId === 'openai-codex' || (params.providerId === 'openai' && params.authMode !== 'api_key'))) {
    throw new Error('Legacy ChatGPT creation cannot be restarted. Choose a saved SIWC account instead.')
  }
  const response = saved
    ? requireManagerResponse(responseFromSavedRequest(saved))
    : await executeAIManager({
        action: 'provision',
        operation: 'create',
        target_scope: 'self',
        idempotency_key: params.idempotencyKey,
        spec: {
          graph_mode: 'simple',
          profile: {
            name: params.name,
            description: params.role.description,
            purpose: params.purpose,
            category: params.role.category,
          },
          processor: {
            name: `${params.name} Processor`,
            description: `Primary runtime for ${params.name}.`,
            processor_type: 'llm',
            category: params.role.category,
            provider_ref: params.providerId,
            model_ref: params.modelId,
            ...(params.authMode ? { auth_mode: params.authMode } : {}),
            tool_names: params.toolNames,
            skill_names: params.skillNames,
            ...(params.effort ? { reasoning_effort: params.effort } : {}),
            ...(params.sample || params.signup ? { native_tool_names: [], filter_refs: [] } : {}),
          },
        },
        verification: {
          views: ['summary', 'processor', 'tools', 'skills', 'readiness'],
          smoke_cases: [
            {
              name: params.sample ? PROJECT_RESEARCH_CASE : params.signup ? 'studio_first_result' : 'first_activation',
              input: params.sample ? PROJECT_RESEARCH_PROMPT : params.signup ? `Reply in the language of this purpose: ${params.purpose} In one short sentence, say how you can help.` : 'Confirm your assigned purpose in one short sentence, then state one concrete first action you can take.',
              timeout_seconds: 45,
              max_output_chars: 1200,
            },
          ],
          stop_on_failure: true,
          max_total_timeout_seconds: 90,
        },
      }, retryKey)
  const workflow = response.data?.workflow
  if (!isRecord(workflow)) throw new Error('AI Manager provision did not return a workflow receipt.')
  return workflow as unknown as AIManagerWorkflowReceipt
}

export function provisionProjectResearchAI(params: Pick<ProvisionParams, 'providerId' | 'modelId' | 'authMode' | 'idempotencyKey' | 'requestDigest'>): Promise<AIManagerWorkflowReceipt> {
  return provisionOnboardingAI({
    ...params, role: PROJECT_RESEARCH_ROLE, name: PROJECT_RESEARCH_ROLE.defaultName,
    purpose: PROJECT_RESEARCH_ROLE.purposePlaceholder, toolNames: [], skillNames: [], sample: true,
  })
}

export function provisionStudioSignup(selection: SignupSelection, idempotencyKey: string, requestDigest?: string) {
  return provisionOnboardingAI({ ...selection, role: { description: selection.description, category: 'general' },
    idempotencyKey, requestDigest, toolNames: [], skillNames: [], signup: true })
}

async function runSignupPhase(action: 'plan' | 'apply', key: string, fields: Record<string, unknown>) {
  const retryKey = `${action}:${key}`
  const saved = await findApprovalRequest(retryKey)
  if (saved && (saved.tool_name !== 'ai_manager' || saved.retry_key !== retryKey || saved.raw_args.action !== action
    || (action === 'apply' && Object.entries(fields).some(([key, value]) => saved.raw_args[key] !== value)))) throw new Error('Approval scope mismatch')
  return saved ? requireManagerResponse(responseFromSavedRequest(saved)) : executeAIManager({ action, ...fields }, retryKey)
}

export async function planExplicitSignup(selection: SignupSelection, key: string): Promise<NonNullable<OnboardingStoredWorkflow['plan']>> {
  const runtime = selection.runtime
  if (!runtime) throw new Error('Explicit runtime required')
  const runtimeFields = runtime.kind === 'siwc'
    ? { provider: 'openai-siwc', model: selection.modelId, siwc_account_id: runtime.accountId }
    : { provider: 'custom', model: selection.modelId, custom_connection: {
      base_url: runtime.baseUrl, ...(runtime.keyAlias ? { api_key_env: runtime.keyAlias } : {}),
    } }
  const response = await runSignupPhase('plan', key, {
    operation: 'create', target_scope: 'self', spec: {
      graph_mode: 'simple', profile: { name: selection.name, description: selection.description, purpose: selection.purpose, category: 'general' },
      processor: { name: `${selection.name} Processor`, processor_type: 'llm', category: 'general',
        ...runtimeFields, tool_names: [], skill_names: [], native_tool_names: [], filter_refs: [] },
    },
  })
  const plan = response.data?.plan
  if (response.action !== 'plan' || !isRecord(plan) || typeof plan.plan_id !== 'string' || !plan.plan_id
    || typeof plan.version !== 'number' || !Number.isSafeInteger(plan.version) || plan.version < 1
    || typeof plan.plan_digest !== 'string' || !plan.plan_digest) throw new Error('Invalid plan receipt')
  return { id: plan.plan_id, version: plan.version, digest: plan.plan_digest }
}

export async function applyExplicitSignup(plan: NonNullable<OnboardingStoredWorkflow['plan']>, key: string): Promise<AIManagerApplyReceipt> {
  const response = await runSignupPhase('apply', key, { plan_id: plan.id, plan_version: plan.version, plan_digest: plan.digest })
  const receipt = response.data?.receipt
  if (response.action !== 'apply' || !isRecord(receipt) || receipt.plan_id !== plan.id || receipt.plan_version !== plan.version
    || (receipt.status !== 'applied' && receipt.status !== 'already_applied')
    || typeof receipt.ai_instance_id !== 'string' || !receipt.ai_instance_id) throw new Error('Invalid apply receipt')
  return receipt as unknown as AIManagerApplyReceipt
}

export async function loadCreatedAI(aiId: string) {
  const { aiInstances, processors } = await refreshOnboardingCatalogs()
  const ai = aiInstances.find((item) => item.ai_instance_id === aiId || item.id === aiId)
    || await apiClient.getAIInstance(aiId)
  if (ai.ai_instance_id !== aiId && ai.id !== aiId) throw new Error('Created AI does not match the receipt')
  return { ai, aiInstances, processors }
}

export async function activateProvisionedAI(workflow: AIManagerWorkflowReceipt): Promise<ActivatedOnboardingResources> {
  const aiId = workflow.receipt?.ai_instance_id
  if (!aiId) throw new Error('The verified provision receipt does not identify the created AI.')
  return { ...await loadCreatedAI(aiId), workflow }
}

export function createOnboardingIdempotencyKey(accountKey: string | null, roleId: string): string {
  const owner = (accountKey || 'anonymous').replace(/[^a-z0-9_-]/gi, '_').slice(0, 52)
  const random = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`
  return `studio_onboarding:${owner}:${roleId}:${random}`.slice(0, 160)
}
