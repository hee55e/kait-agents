export interface RegistryLogger {
  debugEnabled: boolean
  info: (message: string, payload?: unknown) => void
  warn: (message: string, ...args: unknown[]) => void
}

interface DebugResolutionInput {
  explicitFlag?: string
  isDev: boolean
  mode?: string
}

interface LoggerOptions {
  debugEnabled?: boolean
  infoSink?: (...args: unknown[]) => void
  warnSink?: (...args: unknown[]) => void
}

const TRUE_FLAGS = new Set(['1', 'true', 'on', 'yes'])
const FALSE_FLAGS = new Set(['0', 'false', 'off', 'no'])

export function resolveRegistryDebugEnabled(input: DebugResolutionInput): boolean {
  const explicit = normalizeFlag(input.explicitFlag)
  if (explicit && TRUE_FLAGS.has(explicit)) return true
  if (explicit && FALSE_FLAGS.has(explicit)) return false

  const mode = String(input.mode || '').toLowerCase()
  if (mode === 'test') return false
  return Boolean(input.isDev)
}

export function createRegistryLogger(options: LoggerOptions = {}): RegistryLogger {
  const debugEnabled = options.debugEnabled ?? resolveRegistryDebugEnabled(readEnv())
  const infoSink = options.infoSink || ((...args: unknown[]) => console.log(...args))
  const warnSink = options.warnSink || ((...args: unknown[]) => console.warn(...args))

  return {
    debugEnabled,
    info: (message: string, payload?: unknown) => {
      if (!debugEnabled) return
      if (payload === undefined) {
        infoSink(message)
        return
      }
      infoSink(message, payload)
    },
    warn: (message: string, ...args: unknown[]) => {
      warnSink(message, ...args)
    },
  }
}

function normalizeFlag(flag: string | undefined): string {
  return String(flag || '').trim().toLowerCase()
}

function readEnv(): DebugResolutionInput {
  const env = (
    (import.meta as unknown as { env?: Record<string, unknown> }).env || {}
  ) as Record<string, unknown>

  const mode = typeof env['MODE'] === 'string' ? (env['MODE'] as string) : undefined
  const explicit = typeof env['VITE_BLOCK_REGISTRY_DEBUG'] === 'string'
    ? (env['VITE_BLOCK_REGISTRY_DEBUG'] as string)
    : undefined
  const isDev = Boolean(env['DEV'])

  return {
    explicitFlag: explicit,
    isDev,
    mode,
  }
}
