export interface ConnectorApiErrorResponse {
  detail?: string | unknown
}

export interface ConnectorApiErrorPayload {
  data?: ConnectorApiErrorResponse
}

export interface ConnectorApiError {
  response?: ConnectorApiErrorPayload
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function normalizeMessage(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  return normalized.length > 0 ? normalized : null
}

function stringifyLocation(value: unknown): string | null {
  if (Array.isArray(value)) {
    const parts = value.map((part) => String(part || '').trim()).filter(Boolean)
    return parts.length > 0 ? parts.join('.') : null
  }
  return normalizeMessage(value)
}

function getObjectDetailMessage(detail: Record<string, unknown>): string | null {
  for (const key of ['message', 'error', 'detail', 'reason']) {
    const message = normalizeMessage(detail[key])
    if (message) return message
  }

  const validationErrors = detail.errors || detail.validation_errors
  if (Array.isArray(validationErrors)) {
    const messages = validationErrors
      .map((entry) => getStructuredValidationMessage(entry))
      .filter((message): message is string => Boolean(message))
    if (messages.length > 0) return messages.join('; ')
  }

  return null
}

function getStructuredValidationMessage(entry: unknown): string | null {
  if (!isRecord(entry)) return normalizeMessage(entry)

  const message = normalizeMessage(entry.msg) || normalizeMessage(entry.message) || normalizeMessage(entry.error)
  if (!message) return null

  const location = stringifyLocation(entry.loc || entry.location || entry.path)
  return location ? `${location}: ${message}` : message
}

export function getConnectorApiErrorDetail(error: unknown): string | null {
  if (!error || typeof error !== 'object') return null
  const detail = (error as ConnectorApiError).response?.data?.detail

  const directMessage = normalizeMessage(detail)
  if (directMessage) return directMessage

  if (isRecord(detail)) return getObjectDetailMessage(detail)

  if (Array.isArray(detail)) {
    const messages = detail
      .map((entry) => getStructuredValidationMessage(entry))
      .filter((message): message is string => Boolean(message))
    if (messages.length > 0) return messages.join('; ')
  }

  if (error instanceof Error) {
    return normalizeMessage(error.message)
  }

  return null
}

export function getConnectorApiErrorMessage(error: unknown, fallbackMessage: string): string {
  return getConnectorApiErrorDetail(error) ?? fallbackMessage
}
