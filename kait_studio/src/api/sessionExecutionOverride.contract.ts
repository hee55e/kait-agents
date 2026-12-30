/**
 * Per-session execution override — HTTP contract.
 *
 * One sparse, revisioned document per personal session: which LLM connection
 * the session runs on (`model_id`, opaque 64-hex id), the reasoning effort for
 * that session, and the session approval mode. A missing field means "inherit":
 * the processor default model/effort and the normal approval policy.
 *
 * The server never sends credentials here; the connection is resolved again at
 * execution time from the opaque model id.
 */

export const SESSION_EXECUTION_OVERRIDE_SCHEMA = 'kait.session-execution-override.v1'

/** 64 lowercase hex characters, opaque to the client. */
export const SESSION_EXECUTION_MODEL_ID_PATTERN = /^[a-f0-9]{64}$/

export const SESSION_APPROVAL_MODES = ['auto_approve'] as const
export type SessionApprovalMode = (typeof SESSION_APPROVAL_MODES)[number]

export interface SessionExecutionOverrideDocument {
  schema: typeof SESSION_EXECUTION_OVERRIDE_SCHEMA
  schema_version: 1
  revision: number
  model_id: string | null
  effort: string | null
  approval_mode: SessionApprovalMode | null
  digest: string
  updated_at: string | null
  updated_by_user_id: string | null
}

export interface SessionExecutionOverrideDocumentResponse {
  document: SessionExecutionOverrideDocument
}

export interface SessionExecutionOverrideUpdateRequest {
  expected_revision: number
  model_id?: string | null
  effort?: string | null
  approval_mode?: SessionApprovalMode | null
}

export interface SessionExecutionModelOption {
  id: string
  provider: string
  model: string
  label: string
}

export interface SessionExecutionEffortOption {
  value: string
  label: string
}

/** Processor defaults shown when the session has no override. */
export interface SessionExecutionDefaults {
  processor_id: string | null
  model: string | null
  provider: string | null
  effort: string | null
  show_reasoning: boolean | null
}

export interface SessionExecutionOptionsResponse {
  defaults: SessionExecutionDefaults
  models: SessionExecutionModelOption[]
  efforts: SessionExecutionEffortOption[]
  approval_modes: SessionApprovalMode[]
}

export interface SessionExecutionOverrideConflictDetail {
  code?: string
  current_revision?: number
  current_document?: SessionExecutionOverrideDocument | null
}

export function isSessionExecutionModelId(value: unknown): value is string {
  return typeof value === 'string' && SESSION_EXECUTION_MODEL_ID_PATTERN.test(value)
}

/** Human effort label, falling back to the raw token. */
export function effortLabel(
  value: string | null | undefined,
  options: SessionExecutionEffortOption[],
): string {
  if (!value) return ''
  return options.find((option) => option.value === value)?.label ?? value
}
