/**
 * Diagnose why an embedded media element failed to render.
 *
 * `<img onError>` reports that decoding failed but never why, so a missing
 * file, a permission error, a dead host and a corrupt payload all collapse into
 * the same broken icon. This service performs one bounded probe per failed URL
 * and maps the observed transport result onto a stable reason code that the UI
 * can explain to the reader.
 *
 * The probe is deliberately narrow: it runs only after a render has already
 * failed, it is deduplicated per URL, and it is time bounded. A successful
 * response means the bytes were reachable, so the remaining explanation is a
 * decode/format failure rather than a transport one.
 */

export type MediaFailureReason =
  | 'not_found'
  | 'unauthorized'
  | 'forbidden'
  | 'server_error'
  | 'http_error'
  | 'network'
  | 'timeout'
  | 'decode'
  | 'unsupported'
  | 'unknown'

export interface MediaFailureDiagnosis {
  reason: MediaFailureReason
  /** HTTP status observed by the probe, when the probe reached a server. */
  status?: number
  /** Raw technical detail kept for inspection, never used as the display copy. */
  detail?: string
}

const PROBE_TIMEOUT_MS = 4000
const PROBEABLE_URL_PATTERN = /^https?:\/\//i
/** Bytes already reached the browser, so only decoding can have failed. */
const INLINE_BYTES_PATTERN = /^(?:blob:|data:)/i

const diagnosisCache = new Map<string, Promise<MediaFailureDiagnosis>>()

function reasonForStatus(status: number): MediaFailureReason {
  if (status === 404 || status === 410) return 'not_found'
  if (status === 401) return 'unauthorized'
  if (status === 403) return 'forbidden'
  if (status >= 500) return 'server_error'
  return 'http_error'
}

function isAbortError(error: unknown): boolean {
  if (!(error instanceof Error)) return false
  return error.name === 'AbortError' || error.name === 'TimeoutError'
}

function describeError(error: unknown): string {
  if (error instanceof Error) return error.message
  if (typeof error === 'string') return error
  return ''
}

async function probe(url: string): Promise<MediaFailureDiagnosis> {
  if (typeof fetch !== 'function') return { reason: 'unknown' }

  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), PROBE_TIMEOUT_MS)
  try {
    // HEAD answers status and content-type without transferring the body again.
    const response = await fetch(url, {
      method: 'HEAD',
      cache: 'no-store',
      signal: controller.signal,
    })
    if (!response.ok) {
      return {
        reason: reasonForStatus(response.status),
        status: response.status,
        detail: `HTTP ${response.status}`,
      }
    }
    const contentType = response.headers.get('content-type') || ''
    return {
      reason: 'decode',
      status: response.status,
      detail: `HTTP ${response.status} ${contentType}`.trim(),
    }
  } catch (error) {
    if (isAbortError(error)) return { reason: 'timeout', detail: 'probe timed out' }
    return { reason: 'network', detail: describeError(error) || undefined }
  } finally {
    clearTimeout(timer)
  }
}

/**
 * Resolve the failure reason for a media URL that already failed to render.
 *
 * Repeated failures for the same URL share one probe result, so a page with the
 * same broken image in several places still costs a single request.
 */
export function diagnoseMediaFailure(url: string): Promise<MediaFailureDiagnosis> {
  const trimmed = typeof url === 'string' ? url.trim() : ''
  if (!trimmed) return Promise.resolve({ reason: 'unknown' })
  if (INLINE_BYTES_PATTERN.test(trimmed)) return Promise.resolve({ reason: 'decode' })

  // A same-origin path such as `/files/...` is the normal internal case, so it
  // must be probed too; resolve it against the document origin first.
  let target = trimmed
  if (!PROBEABLE_URL_PATTERN.test(target)) {
    if (!target.startsWith('/')) return Promise.resolve({ reason: 'unsupported' })
    const origin = typeof window !== 'undefined' ? window.location?.origin : ''
    if (!origin || origin === 'null' || !/^https?:/i.test(origin)) {
      return Promise.resolve({ reason: 'unsupported' })
    }
    target = `${origin}${target}`
  }

  const cached = diagnosisCache.get(target)
  if (cached) return cached

  const pending = probe(target)
  diagnosisCache.set(target, pending)
  return pending
}

/**
 * Derive a diagnosis from an error raised while fetching media bytes directly.
 *
 * The authenticated file API reports the transport status inside its message,
 * so a failed local read can still explain itself without a second request.
 */
export function diagnoseMediaFailureFromError(error: unknown): MediaFailureDiagnosis {
  const message = describeError(error)
  const match = /\b(4\d{2}|5\d{2})\b/.exec(message)
  if (match) {
    const status = Number.parseInt(match[1], 10)
    return { reason: reasonForStatus(status), status, detail: message }
  }
  return { reason: 'unknown', detail: message || undefined }
}

/** Test seam: forget cached probes so a suite can exercise a URL again. */
export function resetMediaFailureDiagnosisCache(): void {
  diagnosisCache.clear()
}
