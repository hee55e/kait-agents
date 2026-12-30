const ALLOWED_ERROR_TYPES = new Set([
  'Error',
  'TypeError',
  'RangeError',
  'ReferenceError',
  'SyntaxError',
  'URIError',
  'AbortError',
  'TimeoutError',
  'NetworkError',
])

/**
 * Error.name is mutable and may contain secrets or provider text. Project only
 * a fixed vocabulary into logs; all unknown objects and names fail closed.
 */
export function safeErrorType(error: unknown): string {
  if (!(error instanceof Error)) return 'UnknownError'
  return ALLOWED_ERROR_TYPES.has(error.name) ? error.name : 'Error'
}
