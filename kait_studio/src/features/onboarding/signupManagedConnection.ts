export const SIGNUP_KEY_ALIAS = /^[A-Z][A-Z0-9_]{0,127}$/

// A deliberately narrower UI subset; AI Manager still authorizes the exact
// canonical endpoint and encrypted owner alias on both plan and apply.
export function signupBaseUrl(raw: string, local: boolean): string | null {
  if (raw.length > 2048) return null
  const parts = /^(https?):\/\/(\[[0-9a-f:]+\]|[a-z0-9.-]+)(?::([0-9]{1,5}))?(\/[A-Za-z0-9_./~-]*)?$/i.exec(raw)
  if (!parts || parts[0] !== raw) return null
  const [, rawScheme, host, port, path = ''] = parts
  const scheme = rawScheme.toLowerCase()
  if (port !== undefined && (+port < 1 || +port > 65535)) return null
  const segments = path.replace(/\/$/, '').split('/').slice(1)
  if (segments.some(segment => !segment || segment === '.' || segment === '..') || /\/(?:chat\/completions|responses|completions)\/?$/i.test(path)) return null
  if (local) {
    if (!port) return null
    if (host.startsWith('[')) {
      try { if (new URL(`${scheme}://${host}`).hostname !== '[::1]') return null } catch { return null }
      return `${scheme}://[::1]:${+port}${path.replace(/\/$/, '')}`
    }
    const octets = host.split('.')
    if (octets.length !== 4 || octets[0] !== '127' || octets.some(n => !/^(?:0|[1-9][0-9]{0,2})$/.test(n) || +n > 255)) return null
  } else if (scheme !== 'https' || !/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(host)
    || /\.(?:localhost|local|internal)$/i.test(host)) return null
  return `${scheme}://${host.toLowerCase()}${port && (local || +port !== 443) ? `:${+port}` : ''}${path.replace(/\/$/, '')}`
}

export function validManagedModel(model: string): boolean {
  // Control characters are exactly what this rejects; the range is the check, not an accident.
  // eslint-disable-next-line no-control-regex
  return model.length > 0 && model.length <= 200 && model === model.trim() && !/[\x00-\x1f\x7f]/.test(model) && !/^custom\//i.test(model)
}
