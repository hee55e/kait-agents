const ESC_CHAR = String.fromCharCode(27)
const CTRL_C_CHAR = String.fromCharCode(3)

const DEVICE_ATTR_RESPONSE_ESC_RE = new RegExp(`${ESC_CHAR}\\[\\?[0-9;]*c`, 'g')
const DEVICE_ATTR_RESPONSE_INLINE_RE = /\[\?[0-9;]*c(?:\^C)?/g
const DEVICE_ATTR_RESPONSE_CARET_RE = /\^\[\[?\?[0-9;]*c(?:\^C)?/g
const PRIVATE_MODE_RESPONSE_ESC_RE = new RegExp(`${ESC_CHAR}\\[\\?[0-9;]*[hl]`, 'g')
const PRIVATE_MODE_RESPONSE_INLINE_RE = /\[\?[0-9;]*[hl]/g
const PRIVATE_MODE_RESPONSE_CARET_RE = /\^\[\[?\?[0-9;]*[hl]/g
const CARET_CTRL_C_LINE_RE = /(?:^|[\r\n])\^C(?=[\r\n]|$)/g
const RAW_CTRL_C_RE = new RegExp(CTRL_C_CHAR, 'g')
const POTENTIAL_DEVICE_ATTR_INLINE_PREFIX_RE = /^\[(?:\??[0-9;]*(?:(?:c(?:\^C?)?)|[hl])?)?$/
const POTENTIAL_DEVICE_ATTR_CARET_PREFIX_RE = /^\^\[\[?(?:\??[0-9;]*(?:(?:c(?:\^C?)?)|[hl])?)?$/
const POTENTIAL_DEVICE_ATTR_ESC_PREFIX_RE = new RegExp(`^${ESC_CHAR}\\[(?:\\??[0-9;]*(?:[chl])?)?$`)
const STARTUP_DEVICE_RESPONSE_ESC_EXACT_RE = new RegExp(`^${ESC_CHAR}\\[\\?[0-9;]*c$`)
const STARTUP_DEVICE_RESPONSE_ESC_LEADING_RE = new RegExp(`^${ESC_CHAR}\\[\\?[0-9;]*c`)
const STARTUP_DEVICE_RESPONSE_ESC_PREFIX_RE = new RegExp(`^${ESC_CHAR}(?:\\[(?:\\??[0-9;]*)?)?$`)

export interface StartupNoiseOutputGuardState {
  active: boolean
  processedChars: number
  pending: string
}

export interface StartupGeneratedInputGuardState {
  active: boolean
  pending: string
}

export function createStartupNoiseOutputGuardState(pending = ''): StartupNoiseOutputGuardState {
  return {
    active: true,
    processedChars: 0,
    pending,
  }
}

export function createStartupGeneratedInputGuardState(): StartupGeneratedInputGuardState {
  return {
    active: true,
    pending: '',
  }
}

export function stripKnownStartupTerminalNoise(chunk: string): { text: string; removed: boolean } {
  if (!chunk) return { text: chunk, removed: false }
  const sanitized = chunk
    .replace(DEVICE_ATTR_RESPONSE_ESC_RE, '')
    .replace(DEVICE_ATTR_RESPONSE_INLINE_RE, '')
    .replace(DEVICE_ATTR_RESPONSE_CARET_RE, '')
    .replace(PRIVATE_MODE_RESPONSE_ESC_RE, '')
    .replace(PRIVATE_MODE_RESPONSE_INLINE_RE, '')
    .replace(PRIVATE_MODE_RESPONSE_CARET_RE, '')
    .replace(CARET_CTRL_C_LINE_RE, (match) => match.startsWith('\r') || match.startsWith('\n') ? match[0] : '')
    .replace(RAW_CTRL_C_RE, '')
  return { text: sanitized, removed: sanitized !== chunk }
}

export function splitStartupNoiseSafeChunk(chunk: string): { safe: string; pending: string } {
  if (!chunk) return { safe: '', pending: '' }

  const scanChars = Math.min(24, chunk.length)
  const scanStart = chunk.length - scanChars
  for (let index = scanStart; index < chunk.length; index += 1) {
    const suffix = chunk.slice(index)
    const isPotentialPrefix = (
      POTENTIAL_DEVICE_ATTR_INLINE_PREFIX_RE.test(suffix)
      || POTENTIAL_DEVICE_ATTR_CARET_PREFIX_RE.test(suffix)
      || POTENTIAL_DEVICE_ATTR_ESC_PREFIX_RE.test(suffix)
    )
    if (isPotentialPrefix) {
      return {
        safe: chunk.slice(0, index),
        pending: suffix,
      }
    }
  }

  return { safe: chunk, pending: '' }
}

export function normalizeInitialTerminalOutput(output: string): { visible: string; pending: string } {
  if (!output) return { visible: '', pending: '' }
  const sanitized = stripKnownStartupTerminalNoise(output).text
  const split = splitStartupNoiseSafeChunk(sanitized)
  return {
    visible: split.safe,
    pending: split.pending,
  }
}

export function sanitizeStartupTerminalOutputChunk(
  chunk: string,
  state: StartupNoiseOutputGuardState,
  maxChars: number
): string {
  if (!chunk) return ''

  let nextChunk = chunk
  if (state.active) {
    state.processedChars += chunk.length
    const combined = `${state.pending}${chunk}`
    const sanitized = stripKnownStartupTerminalNoise(combined).text
    const split = splitStartupNoiseSafeChunk(sanitized)
    nextChunk = split.safe
    state.pending = split.pending
    if (state.processedChars >= maxChars) {
      state.active = false
      if (state.pending) {
        nextChunk += state.pending
        state.pending = ''
      }
    }
  }

  return nextChunk
}

export function filterStartupGeneratedInput(
  data: string,
  state: StartupGeneratedInputGuardState
): { forward: string; removed: boolean } {
  if (!data) return { forward: '', removed: false }
  if (!state.active) return { forward: data, removed: false }

  const combined = `${state.pending}${data}`
  state.pending = ''

  if (STARTUP_DEVICE_RESPONSE_ESC_EXACT_RE.test(combined)) {
    return { forward: '', removed: true }
  }

  if (STARTUP_DEVICE_RESPONSE_ESC_PREFIX_RE.test(combined)) {
    state.pending = combined
    return { forward: '', removed: false }
  }

  const leadingStartupResponse = combined.match(STARTUP_DEVICE_RESPONSE_ESC_LEADING_RE)?.[0] ?? ''
  if (leadingStartupResponse) {
    state.active = false
    return {
      forward: combined.slice(leadingStartupResponse.length),
      removed: true,
    }
  }

  state.active = false
  return { forward: combined, removed: false }
}
