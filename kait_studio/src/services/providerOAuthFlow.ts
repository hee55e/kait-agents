import { useCallback, useLayoutEffect, useMemo, useRef } from 'react'

import apiClient from '../api/client'
import type { ProviderCredentialOAuthProfile } from '../api/providerCredentials.contract'

export const PROVIDER_OAUTH_CALLBACK_STORAGE_KEY = 'kait_provider_oauth_callback'
export const PROVIDER_OAUTH_REFRESH_EVENT = 'kait:provider-oauth-refresh'

export interface ProviderOAuthRefreshEvent {
  type: 'oauth_callback'
  status: 'success' | 'error'
  provider?: string
  message?: string
}

export interface ProviderOAuthDeviceFlow {
  state: string
  verification_uri?: string
  verification_uri_complete?: string
  user_code?: string
  interval?: number
  expires_at?: number
}

export interface ProviderOAuthStartProjection extends ProviderOAuthDeviceFlow {
  profile_id?: string
  authorization_url?: string
  flow?: string
}

interface StartProviderOAuthFlowOptions {
  provider: string
  profileId?: string | null
  authMode?: string | null
  intent?: 'connect' | 'add' | 'reauth' | null
}

interface ProviderOAuthDevicePollingOptions {
  provider: string
  flow: ProviderOAuthDeviceFlow
  onSuccess?: () => void
  onError?: (message: string) => void
}

interface ProviderOAuthProfileLoadScope {
  provider?: string | null
  authMode?: string | null
  enabled: boolean
  ownerKey?: string | null
}

interface ProviderOAuthProfileLoadOptions {
  onProfiles: (profiles: ProviderCredentialOAuthProfile[]) => void
  onError?: (error: unknown) => void
}

export interface ProviderOAuthProfileLoadLifecycle {
  loadProfiles: (options: ProviderOAuthProfileLoadOptions) => Promise<'published' | 'stale' | 'error'>
}

type ProviderOAuthRefreshListener = (event: ProviderOAuthRefreshEvent) => void

function stringValue(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value.trim() : undefined
}

function numberValue(value: unknown): number | undefined {
  const numeric = Number(value)
  return Number.isFinite(numeric) ? numeric : undefined
}

function parseProviderOAuthProfiles(value: unknown): ProviderCredentialOAuthProfile[] {
  if (!value || typeof value !== 'object') return []
  const profiles = (value as { profiles?: unknown }).profiles
  return Array.isArray(profiles) ? profiles as ProviderCredentialOAuthProfile[] : []
}

export function useProviderOAuthProfileLoadLifecycle(
  scope: ProviderOAuthProfileLoadScope,
): ProviderOAuthProfileLoadLifecycle {
  const generationRef = useRef(0)
  const mountedRef = useRef(false)
  const { provider, authMode, enabled, ownerKey } = scope
  const requestScope = useMemo(() => ({ provider: provider || '', authMode: authMode || null, enabled, ownerKey }), [provider, authMode, enabled, ownerKey])
  const scopeRef = useRef(requestScope)

  useLayoutEffect(() => {
    scopeRef.current = requestScope
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      generationRef.current += 1
    }
  }, [requestScope])

  const loadProfiles = useCallback(async (options: ProviderOAuthProfileLoadOptions): Promise<'published' | 'stale' | 'error'> => {
    if (!mountedRef.current || scopeRef.current !== requestScope || !requestScope.enabled || !requestScope.provider) return 'stale'
    const generation = generationRef.current + 1
    generationRef.current = generation
    try {
      const response = await apiClient.getProviderOAuthProfiles(requestScope.provider, requestScope.authMode)
      if (
        !mountedRef.current
        || generationRef.current !== generation
        || scopeRef.current !== requestScope
      ) return 'stale'
      options.onProfiles(parseProviderOAuthProfiles(response))
      return 'published'
    } catch (error) {
      if (
        !mountedRef.current
        || generationRef.current !== generation
        || scopeRef.current !== requestScope
      ) return 'stale'
      options.onError?.(error)
      return 'error'
    }
  }, [requestScope])

  return { loadProfiles }
}

function parseProviderOAuthRefreshEvent(value: unknown): ProviderOAuthRefreshEvent | null {
  if (!value || typeof value !== 'object') return null
  const candidate = value as Record<string, unknown>
  if (candidate.type !== 'oauth_callback') return null
  const status = candidate.status === 'success' ? 'success' : candidate.status === 'error' ? 'error' : null
  if (!status) return null
  return {
    type: 'oauth_callback',
    status,
    ...(stringValue(candidate.provider) ? { provider: stringValue(candidate.provider) } : {}),
    ...(stringValue(candidate.message) ? { message: stringValue(candidate.message) } : {}),
  }
}

function parseProviderOAuthStartProjection(value: unknown): ProviderOAuthStartProjection {
  const candidate = value && typeof value === 'object' ? value as Record<string, unknown> : {}
  const state = stringValue(candidate.state)
  if (!state) throw new Error('OAuth start response did not include a state token')
  return {
    state,
    ...(stringValue(candidate.profile_id) ? { profile_id: stringValue(candidate.profile_id) } : {}),
    ...(stringValue(candidate.authorization_url) ? { authorization_url: stringValue(candidate.authorization_url) } : {}),
    ...(stringValue(candidate.verification_uri) ? { verification_uri: stringValue(candidate.verification_uri) } : {}),
    ...(stringValue(candidate.verification_uri_complete) ? { verification_uri_complete: stringValue(candidate.verification_uri_complete) } : {}),
    ...(stringValue(candidate.user_code) ? { user_code: stringValue(candidate.user_code) } : {}),
    ...(stringValue(candidate.flow) ? { flow: stringValue(candidate.flow) } : {}),
    ...(numberValue(candidate.interval) !== undefined ? { interval: numberValue(candidate.interval) } : {}),
    ...(numberValue(candidate.expires_at) !== undefined ? { expires_at: numberValue(candidate.expires_at) } : {}),
  }
}

function notifyListener(listener: ProviderOAuthRefreshListener, value: unknown): void {
  const event = parseProviderOAuthRefreshEvent(value)
  if (event) listener(event)
}

export function notifyProviderOAuthRefresh(event: ProviderOAuthRefreshEvent): void {
  if (typeof window === 'undefined') return
  window.dispatchEvent(new CustomEvent(PROVIDER_OAUTH_REFRESH_EVENT, { detail: event }))
}

export function subscribeProviderOAuthRefresh(listener: ProviderOAuthRefreshListener): () => void {
  if (typeof window === 'undefined') return () => undefined

  const handleRefresh = (event: Event) => {
    notifyListener(listener, (event as CustomEvent<unknown>).detail)
  }
  const handleMessage = (event: MessageEvent<unknown>) => {
    notifyListener(listener, event.data)
  }
  const handleStorage = (event: StorageEvent) => {
    if (event.key !== PROVIDER_OAUTH_CALLBACK_STORAGE_KEY) return
    const raw = event.newValue || event.oldValue
    if (!raw) return
    try {
      notifyListener(listener, JSON.parse(raw))
    } catch {
      // Ignore malformed cross-window fallback payloads.
    }
  }

  window.addEventListener(PROVIDER_OAUTH_REFRESH_EVENT, handleRefresh)
  window.addEventListener('message', handleMessage)
  window.addEventListener('storage', handleStorage)
  return () => {
    window.removeEventListener(PROVIDER_OAUTH_REFRESH_EVENT, handleRefresh)
    window.removeEventListener('message', handleMessage)
    window.removeEventListener('storage', handleStorage)
  }
}

export async function startProviderOAuthFlow(
  options: StartProviderOAuthFlowOptions,
): Promise<ProviderOAuthStartProjection> {
  const response = await apiClient.startProviderOAuth(
    options.provider,
    options.profileId || null,
    options.authMode || null,
    options.intent || null,
  )
  return parseProviderOAuthStartProjection(response)
}

export async function completeProviderOAuthFlow(
  provider: string,
  state: string,
  redirectUrl: string,
): Promise<void> {
  await apiClient.completeProviderOAuth(provider, state, redirectUrl)
  notifyProviderOAuthRefresh({ type: 'oauth_callback', status: 'success', provider })
}

function describeUnrecoverablePollError(error: unknown): string | null {
  const status = (error as { response?: { status?: unknown } } | null | undefined)?.response?.status
  if (typeof status !== 'number') return null
  // Transient: request timeout, throttling, or a server-side fault.
  if (status === 408 || status === 429 || status >= 500) return null
  if (status < 400) return null
  const detail = (error as { response?: { data?: { detail?: unknown } } } | null | undefined)
    ?.response?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail.trim()
  return `OAuth authentication failed (HTTP ${status}).`
}

export function subscribeProviderOAuthDevicePolling(
  options: ProviderOAuthDevicePollingOptions,
): () => void {
  let stopped = false
  let timer: ReturnType<typeof setTimeout> | null = null
  const baseDelayMs = Math.max(2, options.flow.interval || 2) * 1000

  const finish = (event: ProviderOAuthRefreshEvent) => {
    if (stopped) return
    stopped = true
    if (timer) clearTimeout(timer)
    notifyProviderOAuthRefresh(event)
    if (event.status === 'success') options.onSuccess?.()
    else options.onError?.(event.message || 'OAuth authentication failed')
  }

  const schedule = (delayMs: number) => {
    if (stopped) return
    timer = setTimeout(() => { void poll() }, delayMs)
  }

  const poll = async () => {
    if (stopped) return
    if (options.flow.expires_at && Date.now() > options.flow.expires_at) {
      finish({
        type: 'oauth_callback',
        status: 'error',
        provider: options.provider,
        message: 'OAuth authentication timed out.',
      })
      return
    }
    try {
      const response = await apiClient.pollProviderOAuth(options.provider, options.flow.state)
      const result = response && typeof response === 'object' ? response as Record<string, unknown> : {}
      if (result.status === 'success') {
        finish({ type: 'oauth_callback', status: 'success', provider: options.provider })
        return
      }
      if (result.status === 'error') {
        finish({
          type: 'oauth_callback',
          status: 'error',
          provider: options.provider,
          message: stringValue(result.message) || 'OAuth authentication failed',
        })
        return
      }
      const retryAfterMs = Math.max(0, numberValue(result.retry_after_seconds) || 0) * 1000
      schedule(Math.max(baseDelayMs, retryAfterMs))
    } catch (error) {
      // A rejected poll (expired or unknown state, revoked attempt) can never
      // succeed by retrying. Swallowing it left the owner watching a spinner
      // with no message at all, so surface it and stop. Network faults and
      // throttling stay retryable.
      const fatal = describeUnrecoverablePollError(error)
      if (fatal) {
        finish({
          type: 'oauth_callback',
          status: 'error',
          provider: options.provider,
          message: fatal,
        })
        return
      }
      schedule(baseDelayMs)
    }
  }

  schedule(baseDelayMs)
  return () => {
    stopped = true
    if (timer) clearTimeout(timer)
  }
}
