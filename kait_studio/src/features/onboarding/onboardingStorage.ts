import { SIGNUP_KEY_ALIAS, signupBaseUrl, validManagedModel } from './signupManagedConnection'
import type { OnboardingStorageState, OnboardingStoredWorkflow } from './onboarding.contract'

const UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i

const ONBOARDING_STORAGE_PREFIX = 'kait-studio-onboarding-v2'

function storageKey(accountId: string | null | undefined): string {
  return `${ONBOARDING_STORAGE_PREFIX}:${accountId || 'anonymous'}`
}

function isWorkflow(value: unknown): value is OnboardingStoredWorkflow {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const source = value as Record<string, unknown>
  if (typeof source.idempotencyKey !== 'string' || !source.idempotencyKey.trim()) return false
  if (source.signup !== undefined) {
    const signup = source.signup as Partial<NonNullable<OnboardingStoredWorkflow['signup']>> | null
    const runtime = signup?.runtime
    const plan = source.plan as NonNullable<OnboardingStoredWorkflow['plan']> | undefined
    if (plan !== undefined && (!runtime || !plan || typeof plan.id !== 'string' || !plan.id || typeof plan.digest !== 'string' || !plan.digest || !Number.isSafeInteger(plan.version) || plan.version < 1)) return false
    if (runtime !== undefined) {
      if (!runtime || !signup) return false
      if (runtime.kind === 'siwc') {
        if (signup.providerId !== 'openai-siwc' || signup.authMode !== 'siwc' || typeof runtime.accountId !== 'string' || !UUID.test(runtime.accountId)) return false
      } else if (runtime.kind !== 'managed' || signup.providerId !== 'custom' || signup.authMode !== 'managed' || typeof runtime.local !== 'boolean'
        || typeof runtime.baseUrl !== 'string' || signupBaseUrl(runtime.baseUrl, runtime.local) !== runtime.baseUrl
        || typeof signup.modelId !== 'string' || !validManagedModel(signup.modelId)
        || (runtime.keyAlias !== undefined && (typeof runtime.keyAlias !== 'string' || !SIGNUP_KEY_ALIAS.test(runtime.keyAlias)))) return false
    }
    return source.sample === undefined && signup?.version === 1
      && [signup.name, signup.description, signup.purpose, signup.providerId, signup.modelId, signup.authMode]
        .every(entry => typeof entry === 'string' && entry.trim().length > 0)
      && (signup.effort === undefined || typeof signup.effort === 'string')
  }
  if (source.sample === undefined) return true
  const sample = source.sample as Partial<NonNullable<OnboardingStoredWorkflow['sample']>> | null
  return sample?.version === 1 && typeof sample.providerId === 'string' && Boolean(sample.providerId)
    && typeof sample.modelId === 'string' && Boolean(sample.modelId)
    && (sample.authMode === undefined || typeof sample.authMode === 'string')
}

function isStorageState(value: unknown): value is OnboardingStorageState {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const source = value as Record<string, unknown>
  const validStatus = source.status === 'in_progress' || source.status === 'completed' || source.status === 'skipped'
  return validStatus && typeof source.updatedAt === 'string' && (source.workflow === undefined || isWorkflow(source.workflow))
}

export function readOnboardingStorage(accountId: string | null | undefined): OnboardingStorageState | null {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.localStorage.getItem(storageKey(accountId))
    if (!raw) return null
    const parsed = JSON.parse(raw) as unknown
    return isStorageState(parsed) ? parsed : null
  } catch {
    return null
  }
}

export function writeOnboardingStorage(
  accountId: string | null | undefined,
  status: OnboardingStorageState['status'],
  workflow?: OnboardingStoredWorkflow,
): void {
  if (typeof window === 'undefined') return
  try {
    // Project only known fields; never serialize untyped connection data.
    if (workflow?.signup?.runtime) {
      if (!isWorkflow(workflow)) return
      const { version, name, description, purpose, providerId, modelId, authMode, runtime } = workflow.signup
      const { idempotencyKey, aiInstanceId, processorId, plan } = workflow
      workflow = { idempotencyKey, aiInstanceId, processorId, ...(plan ? { plan: { id: plan.id, version: plan.version, digest: plan.digest } } : {}),
        signup: { version, name, description, purpose, providerId, modelId, authMode, runtime: runtime.kind === 'siwc'
          ? { kind: 'siwc', accountId: runtime.accountId }
          : { kind: 'managed', local: runtime.local, baseUrl: runtime.baseUrl, ...(runtime.keyAlias ? { keyAlias: runtime.keyAlias } : {}) } } }
    }
    const payload: OnboardingStorageState = {
      status,
      updatedAt: new Date().toISOString(),
      ...(workflow ? { workflow } : {}),
    }
    window.localStorage.setItem(storageKey(accountId), JSON.stringify(payload))
  } catch {
    // This cache only resumes the idempotent backend workflow. Backend state stays authoritative.
  }
}

export function clearOnboardingStorage(accountId: string | null | undefined): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.removeItem(storageKey(accountId))
  } catch {
    // no-op
  }
}
