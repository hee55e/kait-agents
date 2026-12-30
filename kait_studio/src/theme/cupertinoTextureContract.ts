export const CUPERTINO_TEXTURE_STORAGE_KEY = 'kait-cupertino-texture-settings'

export const CUPERTINO_TEXTURE_CONTROL_IDS = ['frost', 'edge', 'lift', 'softness'] as const
export type CupertinoTextureControlId = (typeof CUPERTINO_TEXTURE_CONTROL_IDS)[number]

export interface CupertinoTextureSettings {
  frost: number
  edge: number
  lift: number
  softness: number
}

export interface CupertinoTextureControlDefinition {
  id: CupertinoTextureControlId
  min: number
  max: number
  step: number
  unit: string
}

const CUPERTINO_TEXTURE_CONTROL_DEFINITION_MAP: Readonly<
  Record<CupertinoTextureControlId, CupertinoTextureControlDefinition>
> = Object.freeze({
  frost: { id: 'frost', min: 0, max: 100, step: 1, unit: '%' },
  edge: { id: 'edge', min: 0, max: 100, step: 1, unit: '%' },
  lift: { id: 'lift', min: 0, max: 100, step: 1, unit: '%' },
  softness: { id: 'softness', min: 0, max: 100, step: 1, unit: '%' },
})

export const CUPERTINO_TEXTURE_CONTROLS: readonly CupertinoTextureControlDefinition[] = Object.freeze(
  CUPERTINO_TEXTURE_CONTROL_IDS.map((id) => CUPERTINO_TEXTURE_CONTROL_DEFINITION_MAP[id]),
)

export const CUPERTINO_TEXTURE_DEFAULTS: Readonly<CupertinoTextureSettings> = Object.freeze({
  frost: 50,
  edge: 50,
  lift: 50,
  softness: 50,
})

export const CUPERTINO_TEXTURE_ROOT_VARIABLES = [
  '--texture-cupertino-panel-bg',
  '--texture-cupertino-panel-bg-elevated',
  '--texture-cupertino-glass-bg',
  '--texture-cupertino-glass-bg-light',
  '--texture-cupertino-glass-bg-heavy',
  '--texture-cupertino-panel-border',
  '--texture-cupertino-glass-border',
  '--texture-cupertino-glass-border-light',
  '--texture-cupertino-border-default',
  '--texture-cupertino-border-subtle',
  '--texture-cupertino-border-strong',
  '--texture-cupertino-shadow-sm',
  '--texture-cupertino-shadow-md',
  '--texture-cupertino-shadow-lg',
  '--texture-cupertino-shadow-xl',
  '--texture-cupertino-modal-shadow',
  '--texture-cupertino-modal-icon-shadow',
  '--texture-cupertino-panel-ambient-shadow',
  '--texture-cupertino-shadow-glow',
  '--texture-cupertino-radius-sm',
  '--texture-cupertino-radius-md',
  '--texture-cupertino-radius-lg',
  '--texture-cupertino-radius-xl',
  '--texture-cupertino-radius-2xl',
  '--texture-cupertino-radius-node',
  '--texture-cupertino-radius-card',
  '--texture-cupertino-radius-modal',
  '--texture-cupertino-radius-button',
  '--texture-cupertino-radius-input',
  '--texture-cupertino-radius-panel',
  '--texture-cupertino-backdrop-filter-panel',
  '--texture-cupertino-backdrop-filter-overlay',
  '--texture-cupertino-glass-blur',
  '--texture-cupertino-glass-blur-heavy',
  '--texture-cupertino-noise-subtle',
  '--texture-cupertino-noise-light',
  '--texture-cupertino-noise-medium',
  '--texture-cupertino-noise-strong',
  '--texture-cupertino-material-matte',
  '--texture-cupertino-material-satin',
  '--texture-cupertino-material-gloss',
] as const

type CupertinoTextureStoragePayload = Partial<Record<CupertinoTextureControlId, unknown>>

function readStoredCupertinoTextureSettings(): CupertinoTextureStoragePayload | null {
  if (typeof window === 'undefined') return null
  try {
    const raw = localStorage.getItem(CUPERTINO_TEXTURE_STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null
    return parsed as CupertinoTextureStoragePayload
  } catch {
    return null
  }
}

const clamp = (value: number, min: number, max: number): number => Math.min(max, Math.max(min, value))
const round = (value: number, digits: number = 4): number => {
  const precision = 10 ** digits
  return Math.round(value * precision) / precision
}

const alpha = (value: number): string => String(round(value))
const px = (value: number): string => `${round(value, 1)}px`
const percent = (value: number): string => `${round(value, 1)}%`

export function sanitizeCupertinoTextureSettings(
  input?: Partial<Record<CupertinoTextureControlId, unknown>> | null,
): CupertinoTextureSettings {
  const next = { ...CUPERTINO_TEXTURE_DEFAULTS }

  CUPERTINO_TEXTURE_CONTROLS.forEach(({ id, min, max }) => {
    const raw = input?.[id]
    if (typeof raw !== 'number' || Number.isNaN(raw)) return
    next[id] = clamp(raw, min, max)
  })

  return next
}

export function readInitialCupertinoTextureSettings(): CupertinoTextureSettings {
  return sanitizeCupertinoTextureSettings(readStoredCupertinoTextureSettings())
}

export function persistCupertinoTextureSettings(settings: CupertinoTextureSettings): void {
  if (typeof window === 'undefined') return
  try {
    localStorage.setItem(CUPERTINO_TEXTURE_STORAGE_KEY, JSON.stringify(sanitizeCupertinoTextureSettings(settings)))
  } catch {
    // Persistence is best-effort; runtime variables remain authoritative for this session.
  }
}

export function clearCupertinoTextureSettingsFromRoot(root: HTMLElement): void {
  CUPERTINO_TEXTURE_ROOT_VARIABLES.forEach((variable) => {
    root.style.removeProperty(variable)
  })
}

export function applyCupertinoTextureSettingsToRoot(
  root: HTMLElement,
  input?: Partial<CupertinoTextureSettings> | null,
): CupertinoTextureSettings {
  const settings = sanitizeCupertinoTextureSettings(input)

  const frost = settings.frost / 100
  const edge = settings.edge / 100
  const lift = settings.lift / 100
  const softness = settings.softness / 100

  root.style.setProperty(
    '--texture-cupertino-panel-bg',
    `color-mix(in srgb, var(--bg-secondary) ${percent(68 + frost * 20)}, var(--bg-primary))`,
  )
  root.style.setProperty(
    '--texture-cupertino-panel-bg-elevated',
    `color-mix(in srgb, var(--bg-elevated) ${percent(78 + frost * 16)}, var(--bg-primary))`,
  )
  root.style.setProperty(
    '--texture-cupertino-glass-bg',
    `color-mix(in srgb, var(--panel-bg-elevated) ${percent(84 + frost * 12)}, transparent)`,
  )
  root.style.setProperty(
    '--texture-cupertino-glass-bg-light',
    `color-mix(in srgb, var(--panel-bg-elevated) ${percent(74 + frost * 16)}, transparent)`,
  )
  root.style.setProperty(
    '--texture-cupertino-glass-bg-heavy',
    `color-mix(in srgb, var(--panel-bg-elevated) ${percent(90 + frost * 12)}, var(--bg-primary))`,
  )

  root.style.setProperty('--texture-cupertino-panel-border', `oklch(from var(--text-primary) l c h / ${alpha(0.08 + edge * 0.12)})`)
  root.style.setProperty('--texture-cupertino-glass-border', `oklch(from var(--text-primary) l c h / ${alpha(0.06 + edge * 0.12)})`)
  root.style.setProperty('--texture-cupertino-glass-border-light', `oklch(from var(--text-primary) l c h / ${alpha(0.12 + edge * 0.2)})`)
  root.style.setProperty('--texture-cupertino-border-default', `oklch(from var(--text-primary) l c h / ${alpha(0.08 + edge * 0.12)})`)
  root.style.setProperty('--texture-cupertino-border-subtle', `oklch(from var(--text-primary) l c h / ${alpha(0.04 + edge * 0.08)})`)
  root.style.setProperty('--texture-cupertino-border-strong', `oklch(from var(--text-primary) l c h / ${alpha(0.1 + edge * 0.2)})`)

  root.style.setProperty(
    '--texture-cupertino-shadow-sm',
    `0 1px 2px oklch(0 0 0 / ${alpha(0.12 + lift * 0.2)}), 0 6px 14px -10px oklch(0 0 0 / ${alpha(0.26 + lift * 0.48)}), inset 0 1px 0 oklch(1 0 0 / ${alpha(0.08 + lift * 0.2)})`,
  )
  root.style.setProperty(
    '--texture-cupertino-shadow-md',
    `0 12px 28px -18px oklch(0 0 0 / ${alpha(0.24 + lift * 0.62)}), 0 2px 6px oklch(0 0 0 / ${alpha(0.08 + lift * 0.2)}), inset 0 1px 0 oklch(1 0 0 / ${alpha(0.08 + lift * 0.16)})`,
  )
  root.style.setProperty(
    '--texture-cupertino-shadow-lg',
    `0 24px 48px -24px oklch(0 0 0 / ${alpha(0.3 + lift * 0.64)}), 0 8px 18px -8px oklch(0 0 0 / ${alpha(0.12 + lift * 0.32)}), inset 0 1px 0 oklch(1 0 0 / ${alpha(0.08 + lift * 0.12)})`,
  )
  root.style.setProperty(
    '--texture-cupertino-shadow-xl',
    `0 32px 72px -28px oklch(0 0 0 / ${alpha(0.36 + lift * 0.64)}), 0 10px 24px -10px oklch(0 0 0 / ${alpha(0.16 + lift * 0.32)}), inset 0 1px 0 oklch(1 0 0 / ${alpha(0.06 + lift * 0.12)})`,
  )
  root.style.setProperty(
    '--texture-cupertino-modal-shadow',
    `0 18px 46px -20px oklch(0 0 0 / ${alpha(0.25 + lift * 0.6)}), 0 2px 8px oklch(0 0 0 / ${alpha(0.08 + lift * 0.24)})`,
  )
  root.style.setProperty(
    '--texture-cupertino-modal-icon-shadow',
    `inset 0 1px 0 oklch(1 0 0 / ${alpha(0.1 + lift * 0.24)}), 0 2px 10px oklch(0 0 0 / ${alpha(0.06 + lift * 0.24)})`,
  )
  root.style.setProperty(
    '--texture-cupertino-panel-ambient-shadow',
    `0 24px 64px -48px oklch(from var(--accent-primary) l c h / ${alpha(0.22 + lift * 0.4)})`,
  )
  root.style.setProperty(
    '--texture-cupertino-shadow-glow',
    `0 0 28px oklch(from var(--accent-primary) l c h / ${alpha(0.08 + lift * 0.2)})`,
  )

  root.style.setProperty('--texture-cupertino-radius-sm', px(6 + softness * 8))
  root.style.setProperty('--texture-cupertino-radius-md', px(10 + softness * 8))
  root.style.setProperty('--texture-cupertino-radius-lg', px(12 + softness * 12))
  root.style.setProperty('--texture-cupertino-radius-xl', px(16 + softness * 16))
  root.style.setProperty('--texture-cupertino-radius-2xl', px(20 + softness * 16))
  root.style.setProperty('--texture-cupertino-radius-node', px(12 + softness * 12))
  root.style.setProperty('--texture-cupertino-radius-card', px(14 + softness * 12))
  root.style.setProperty('--texture-cupertino-radius-modal', px(16 + softness * 16))
  root.style.setProperty('--texture-cupertino-radius-button', px(10 + softness * 8))
  root.style.setProperty('--texture-cupertino-radius-input', px(10 + softness * 8))
  root.style.setProperty('--texture-cupertino-radius-panel', px(14 + softness * 12))

  root.style.setProperty('--texture-cupertino-backdrop-filter-panel', `blur(${round(10 + frost * 12, 1)}px) saturate(${round(110 + frost * 30, 1)}%)`)
  root.style.setProperty('--texture-cupertino-backdrop-filter-overlay', `blur(${round(8 + frost * 8, 1)}px) saturate(${round(100 + frost * 20, 1)}%)`)
  root.style.setProperty('--texture-cupertino-glass-blur', `blur(${round(6 + frost * 8, 1)}px) saturate(${round(102 + frost * 20, 1)}%)`)
  root.style.setProperty('--texture-cupertino-glass-blur-heavy', `blur(${round(10 + frost * 12, 1)}px) saturate(${round(108 + frost * 24, 1)}%)`)
  root.style.setProperty('--texture-cupertino-noise-subtle', alpha(0.006 + frost * 0.008))
  root.style.setProperty('--texture-cupertino-noise-light', alpha(0.012 + frost * 0.012))
  root.style.setProperty('--texture-cupertino-noise-medium', alpha(0.02 + frost * 0.02))
  root.style.setProperty('--texture-cupertino-noise-strong', alpha(0.03 + frost * 0.03))
  root.style.setProperty('--texture-cupertino-material-matte', alpha(0.008 + frost * 0.008))
  root.style.setProperty('--texture-cupertino-material-satin', alpha(0.004 + frost * 0.008))
  root.style.setProperty('--texture-cupertino-material-gloss', alpha(0.01 + frost * 0.02))

  return settings
}
