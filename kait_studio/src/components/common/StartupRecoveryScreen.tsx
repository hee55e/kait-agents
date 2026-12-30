import { useMemo, useState } from 'react'

const STARTUP_CACHE_KEYS = [
  'kait-canvas-workspace-v1',
  'kait-ui-panel-state',
  'kait-layout-widths',
  'kait-performance-settings',
  'kait-react-scan-enabled',
] as const

const KAIT_PREFIXES = ['kait-', '__kait'] as const
// Viewport tabs are persisted per signed-in account (``kait-viewport-state-v1:account:<id>``),
// so recovery must clear every account's key, not just the legacy unscoped one.
const STARTUP_CACHE_KEY_PREFIXES = ['kait-viewport-state-v1'] as const

function removeKeys(keys: readonly string[]): string[] {
  if (typeof window === 'undefined') return []
  const removed: string[] = []
  const targets = new Set<string>(keys)
  try {
    for (let index = window.localStorage.length - 1; index >= 0; index -= 1) {
      const key = window.localStorage.key(index)
      if (!key) continue
      if (STARTUP_CACHE_KEY_PREFIXES.some((prefix) => key === prefix || key.startsWith(`${prefix}:`))) {
        targets.add(key)
      }
    }
  } catch {
    // ignore storage access failures in recovery mode
  }
  targets.forEach((key) => {
    try {
      if (window.localStorage.getItem(key) === null) return
      window.localStorage.removeItem(key)
      removed.push(key)
    } catch {
      // ignore storage access failures in recovery mode
    }
  })
  return removed
}

function removeAllKaitKeys(): string[] {
  if (typeof window === 'undefined') return []
  const removed: string[] = []
  try {
    for (let index = window.localStorage.length - 1; index >= 0; index -= 1) {
      const key = window.localStorage.key(index)
      if (!key) continue
      if (!KAIT_PREFIXES.some((prefix) => key.startsWith(prefix))) continue
      window.localStorage.removeItem(key)
      removed.push(key)
    }
  } catch {
    // ignore storage access failures in recovery mode
  }
  return removed
}

function buildUrl(overrides: Record<string, string | null>): string {
  if (typeof window === 'undefined') return ''
  const url = new URL(window.location.href)
  Object.entries(overrides).forEach(([key, value]) => {
    if (value === null) {
      url.searchParams.delete(key)
      return
    }
    url.searchParams.set(key, value)
  })
  return url.toString()
}

export default function StartupRecoveryScreen() {
  const [message, setMessage] = useState<string | null>(null)

  const originLabel = useMemo(() => {
    if (typeof window === 'undefined') return ''
    return window.location.origin
  }, [])

  const normalBootUrl = useMemo(
    () => buildUrl({ safeMode: null, safe: null, restoreCanvas: '0', reactScan: null, scan: null }),
    []
  )

  const handleClearStartupCaches = () => {
    const removed = removeKeys(STARTUP_CACHE_KEYS)
    setMessage(
      removed.length > 0
        ? `Removed startup cache keys: ${removed.join(', ')}`
        : 'No startup cache keys were present for this origin.'
    )
  }

  const handleClearAllKaitData = () => {
    const removed = removeAllKaitKeys()
    setMessage(
      removed.length > 0
        ? `Removed KAIT keys: ${removed.join(', ')}`
        : 'No KAIT localStorage keys were present for this origin.'
    )
  }

  return (
    <div className="min-h-screen bg-ide-bg text-ide-text flex items-center justify-center p-6">
      <div className="w-full max-w-2xl rounded-2xl border border-ide-border p-6 space-y-5">
        <div className="space-y-2">
          <h1 className="text-xl font-semibold">Startup Recovery</h1>
          <p className="text-sm text-ide-muted">
            Safe mode bypassed the normal workspace boot path for this origin.
          </p>
          <p className="text-xs text-ide-muted break-all">
            Origin: {originLabel}
          </p>
        </div>

        <div className="space-y-3 text-sm text-ide-muted">
          <p>
            If the normal web app freezes on startup, clear the persisted startup state here first.
          </p>
          <p>
            The recommended path is: clear startup caches, then open the app with canvas restore disabled.
          </p>
        </div>

        <div className="flex flex-wrap gap-3">
          <button
            onClick={handleClearStartupCaches}
            className="px-4 py-2 rounded-lg bg-ide-accent text-black font-medium"
          >
            Clear Startup Caches
          </button>
          <button
            onClick={handleClearAllKaitData}
            className="px-4 py-2 rounded-lg border border-ide-border hover:bg-ide-hover"
          >
            Clear All KAIT Local Data
          </button>
          <a
            href={normalBootUrl}
            className="px-4 py-2 rounded-lg border border-ide-border hover:bg-ide-hover"
          >
            Open Normal App
          </a>
        </div>

        <div className="rounded-xl border border-ide-border p-4 text-xs text-ide-muted space-y-2">
          <p>Recommended boot URL after clearing:</p>
          <code className="block break-all">{normalBootUrl}</code>
        </div>

        {message && (
          <div className="rounded-xl border border-ide-border p-4 text-sm">
            {message}
          </div>
        )}
      </div>
    </div>
  )
}
