import { buildAuthHeaders } from './config'

interface BaseAuthFetchOptions extends Omit<RequestInit, 'headers'> {
  token: string | null
  headers?: HeadersInit
}

interface AuthJsonFetchOptions extends BaseAuthFetchOptions {
  jsonBody: unknown
}

function mergeHeaders(
  token: string | null,
  headers?: HeadersInit,
  includeJsonContentType = false
): Headers {
  const merged = new Headers(headers)
  const authHeaders = buildAuthHeaders(token)

  for (const [key, value] of Object.entries(authHeaders)) {
    if (!merged.has(key)) {
      merged.set(key, value)
    }
  }

  if (includeJsonContentType && !merged.has('Content-Type')) {
    merged.set('Content-Type', 'application/json')
  }

  return merged
}

export async function authFetch(url: string, options: BaseAuthFetchOptions): Promise<Response> {
  const { token, headers, ...requestOptions } = options
  return fetch(url, {
    ...requestOptions,
    headers: mergeHeaders(token, headers, false),
  })
}

export async function authFetchJson(
  url: string,
  options: AuthJsonFetchOptions
): Promise<Response> {
  const { token, headers, jsonBody, ...requestOptions } = options
  return fetch(url, {
    ...requestOptions,
    headers: mergeHeaders(token, headers, true),
    body: JSON.stringify(jsonBody),
  })
}

function pickErrorDetail(payload: unknown): string | null {
  if (!payload || typeof payload !== 'object') return null
  const record = payload as Record<string, unknown>

  const candidates = [record.detail, record.message, record.error]
  for (const candidate of candidates) {
    if (typeof candidate === 'string' && candidate.trim().length > 0) {
      return candidate.trim()
    }
  }

  return null
}

export async function readErrorDetail(response: Response): Promise<string | null> {
  try {
    const payload = await response.clone().json()
    const detail = pickErrorDetail(payload)
    if (detail) return detail
  } catch {
    // Ignore JSON parse errors
  }

  try {
    const text = await response.text()
    if (text.trim().length > 0) {
      return text.trim()
    }
  } catch {
    // Ignore body read errors
  }

  return null
}
