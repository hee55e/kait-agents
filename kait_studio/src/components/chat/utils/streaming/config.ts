import type { CommunicationMode, StreamReconnectPolicy } from './contracts'

export function getAuthToken(): string | null {
  try {
    return localStorage.getItem('kait_token')
  } catch {
    return null
  }
}

export function buildAuthHeaders(token: string | null): Record<string, string> {
  if (!token) return {}
  return { Authorization: `Bearer ${token}` }
}

export function getCommunicationMode(): CommunicationMode {
  try {
    const mode = localStorage.getItem('kait-communication-mode')
    if (mode === 'sse') return 'sse'
    return 'websocket'
  } catch {
    return 'websocket'
  }
}

const DEFAULT_STREAM_RECONNECT_POLICY: StreamReconnectPolicy = Object.freeze({
  maxAttempts: 5,
  backoffMs: [300, 700, 1500, 3000],
})
const DEFAULT_STREAM_SILENCE_TIMEOUT_MS = 20_000

function readPositiveIntegerEnv(name: string): number | null {
  const raw = String(import.meta.env[name] ?? '').trim()
  if (!raw) return null
  const parsed = Number.parseInt(raw, 10)
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null
}

function readBackoffEnv(name: string): number[] | null {
  const raw = String(import.meta.env[name] ?? '').trim()
  if (!raw) return null
  const values = raw
    .split(',')
    .map((part) => Number.parseInt(part.trim(), 10))
    .filter((value) => Number.isFinite(value) && value >= 0)
  return values.length > 0 ? values : null
}

export function getStreamReconnectPolicy(): StreamReconnectPolicy {
  return {
    maxAttempts:
      readPositiveIntegerEnv('VITE_KAIT_STREAM_RECONNECT_MAX_ATTEMPTS') ??
      DEFAULT_STREAM_RECONNECT_POLICY.maxAttempts,
    backoffMs:
      readBackoffEnv('VITE_KAIT_STREAM_RECONNECT_BACKOFF_MS') ??
      [...DEFAULT_STREAM_RECONNECT_POLICY.backoffMs],
  }
}

export function getStreamSilenceTimeoutMs(): number {
  return (
    readPositiveIntegerEnv('VITE_KAIT_STREAM_SILENCE_TIMEOUT_MS') ??
    DEFAULT_STREAM_SILENCE_TIMEOUT_MS
  )
}

export function setCommunicationMode(mode: CommunicationMode): void {
  try {
    localStorage.setItem('kait-communication-mode', mode)
  } catch {
    // Ignore localStorage access errors
  }
}
