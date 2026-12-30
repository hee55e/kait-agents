import type { AIInstance, ProcessorUnit } from '../../api/aiCore.contract'

export type OnboardingRoleId =
  | 'partner'
  | 'assistant'
  | 'worker'
  | 'orchestrator'
  | 'designer'
  | 'custom'

export type OnboardingStepId = 'define' | 'assemble' | 'connect' | 'prove' | 'complete'

export type AIManagerCatalogKind =
  | 'provider'
  | 'model'
  | 'auth_readiness'
  | 'context_filter'
  | 'tool'
  | 'skill'
  | 'ai'

export interface OnboardingRoleDefinition {
  id: OnboardingRoleId
  eyebrow: string
  title: string
  shortTitle: string
  description: string
  fit: string
  defaultName: string
  category: string
  purposePlaceholder: string
  capabilityHints: string[]
}

export interface AIManagerCatalogItem {
  kind: AIManagerCatalogKind
  id?: string
  name: string
  summary?: string
  readiness?: 'ready' | 'not_ready' | 'unknown'
  tags?: string[]
}

export interface AIManagerHandshake {
  contract_version: string
  filesystem_contract_version: string
  implementation_version: string
  implementation_digest: string
  filesystem_implementation_digest: string
  implementation_digest_available?: boolean
  implementation_digest_scope?: 'source_file'
  handler_manifest_version: string
  filesystem_handler_manifest_version: string
  loaded_at: string
  process_id: number
  supported_actions: string[]
  contract_actions: string[]
  supported_processor_fields: string[]
  restart_required: boolean
  restart_reasons: string[]
}

export interface AIManagerVerificationCheck {
  name?: string
  kind?: string
  status?: string
  message?: string
  output_summary?: string
  failure_reason?: string
  [key: string]: unknown
}

export interface AIManagerVerificationResult {
  schema: string
  status: 'passed' | 'failed'
  total: number
  passed: number
  failed: number
  checks: AIManagerVerificationCheck[]
  observation_budget_seconds: number
  smoke_identities_reserved: number
  truncated?: boolean
  omitted_count?: number
}

export interface AIManagerPlanSummary {
  plan_id: string
  version: number
  plan_digest: string
  current_state_fingerprint: string
  preconditions?: string[]
  operations?: string[]
}

export interface AIManagerApplyReceipt {
  plan_id: string
  plan_version: number
  status: 'applied' | 'already_applied'
  replayed: boolean
  ai_instance_id?: string
  processor_id?: string
}

export interface AIManagerWorkflowFailure {
  stage?: string
  code?: string
  message?: string
  retryable?: boolean
  restart_required?: boolean
}

export interface AIManagerWorkflowReceipt {
  idempotency_key: string
  request_digest: string
  stage: string
  mutation_state: string
  verification_state: string
  replayed: boolean
  operation: string
  plan?: AIManagerPlanSummary
  receipt?: AIManagerApplyReceipt
  verification?: AIManagerVerificationResult
  failure?: AIManagerWorkflowFailure
  continuation: {
    action: 'provision'
    idempotency_key: string
    request_digest: string
  }
  truncated?: boolean
  omitted_count?: number
}

export interface OnboardingPreflight {
  handshake: AIManagerHandshake
  catalog: AIManagerCatalogItem[]
}

export interface OnboardingResourceState {
  preflight: OnboardingPreflight
  shouldShow: boolean
  reason: 'first_run' | 'dismissed' | 'complete'
}

export interface ActivatedOnboardingResources {
  ai: AIInstance
  aiInstances: AIInstance[]
  processors: ProcessorUnit[]
  workflow: AIManagerWorkflowReceipt
}

export type SignupRuntime =
  | { kind: 'siwc'; accountId: string }
  | { kind: 'managed'; baseUrl: string; keyAlias?: string; local: boolean }

export interface SignupSelection {
  version: 1
  name: string
  description: string
  purpose: string
  providerId: string
  modelId: string
  authMode: string
  effort?: string
  runtime?: SignupRuntime
}

export interface OnboardingStoredWorkflow {
  idempotencyKey: string
  requestDigest?: string
  aiInstanceId?: string
  processorId?: string
  signup?: SignupSelection
  plan?: { id: string; version: number; digest: string }
  sample?: { version: 1; providerId: string; modelId: string; authMode?: string }
}

export interface OnboardingStorageState {
  status: 'in_progress' | 'completed' | 'skipped'
  updatedAt: string
  workflow?: OnboardingStoredWorkflow
}
