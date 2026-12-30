export const PAPER_TEXTURE_STORAGE_KEY = 'kait-paper-texture-settings'

export const PAPER_TEXTURE_CONTROL_IDS = ['grain', 'edge', 'smudge', 'softness'] as const
export type PaperTextureControlId = (typeof PAPER_TEXTURE_CONTROL_IDS)[number]

export interface PaperTextureSettings {
  grain: number
  edge: number
  smudge: number
  softness: number
}

export interface PaperTextureControlDefinition {
  id: PaperTextureControlId
  min: number
  max: number
  step: number
  unit: string
}

const PAPER_TEXTURE_CONTROL_DEFINITION_MAP: Readonly<
  Record<PaperTextureControlId, PaperTextureControlDefinition>
> = Object.freeze({
  grain: { id: 'grain', min: 0, max: 100, step: 1, unit: '%' },
  edge: { id: 'edge', min: 0, max: 100, step: 1, unit: '%' },
  smudge: { id: 'smudge', min: 0, max: 100, step: 1, unit: '%' },
  softness: { id: 'softness', min: 0, max: 100, step: 1, unit: '%' },
})

export const PAPER_TEXTURE_CONTROLS: readonly PaperTextureControlDefinition[] = Object.freeze(
  PAPER_TEXTURE_CONTROL_IDS.map((id) => PAPER_TEXTURE_CONTROL_DEFINITION_MAP[id]),
)

export const PAPER_TEXTURE_DEFAULTS: Readonly<PaperTextureSettings> = Object.freeze({
  grain: 40,
  edge: 34,
  smudge: 50,
  softness: 25,
})

export const PAPER_TEXTURE_ROOT_VARIABLES = [
  '--texture-paper-noise-subtle',
  '--texture-paper-noise-light',
  '--texture-paper-border-width',
  '--texture-paper-border-ink',
  '--texture-paper-shadow-sm-opacity',
  '--texture-paper-shadow-md-opacity',
  '--texture-paper-radius-sm',
  '--texture-paper-radius-md',
  '--texture-paper-radius-lg',
] as const

type PaperTextureStoragePayload = Partial<Record<PaperTextureControlId, unknown>>

function readStoredPaperTextureSettings(): PaperTextureStoragePayload | null {
  if (typeof window === 'undefined') return null
  try {
    const raw = localStorage.getItem(PAPER_TEXTURE_STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null
    return parsed as PaperTextureStoragePayload
  } catch {
    return null
  }
}

const clamp = (value: number, min: number, max: number): number => Math.min(max, Math.max(min, value))

const round = (value: number, digits: number = 4): number => {
  const precision = 10 ** digits
  return Math.round(value * precision) / precision
}

export function sanitizePaperTextureSettings(
  input?: Partial<Record<PaperTextureControlId, unknown>> | null,
): PaperTextureSettings {
  const next = { ...PAPER_TEXTURE_DEFAULTS }

  PAPER_TEXTURE_CONTROLS.forEach(({ id, min, max }) => {
    const raw = input?.[id]
    if (typeof raw !== 'number' || Number.isNaN(raw)) return
    next[id] = clamp(raw, min, max)
  })

  return next
}

export function readInitialPaperTextureSettings(): PaperTextureSettings {
  return sanitizePaperTextureSettings(readStoredPaperTextureSettings())
}

export function persistPaperTextureSettings(settings: PaperTextureSettings): void {
  if (typeof window === 'undefined') return
  try {
    localStorage.setItem(PAPER_TEXTURE_STORAGE_KEY, JSON.stringify(sanitizePaperTextureSettings(settings)))
  } catch {
    // Persistence is best-effort; runtime variables remain authoritative for this session.
  }
}

export function clearPaperTextureSettingsFromRoot(root: HTMLElement): void {
  PAPER_TEXTURE_ROOT_VARIABLES.forEach((variable) => {
    root.style.removeProperty(variable)
  })
}

export function applyPaperTextureSettingsToRoot(
  root: HTMLElement,
  input?: Partial<PaperTextureSettings> | null,
): PaperTextureSettings {
  const settings = sanitizePaperTextureSettings(input)

  const grainRatio = settings.grain / 100
  const edgeRatio = settings.edge / 100
  const smudgeRatio = settings.smudge / 100
  const softnessRatio = settings.softness / 100

  const noiseSubtle = round(0.02 + grainRatio * 0.075)
  const noiseLight = round(0.04 + grainRatio * 0.09)
  const borderWidth = `${round(1 + edgeRatio * 1.5, 2)}px`
  const borderInk = `${round(62 + edgeRatio * 38, 1)}%`
  const shadowSmOpacity = round(0.06 + smudgeRatio * 0.18)
  const shadowMdOpacity = round(0.08 + smudgeRatio * 0.22)
  const radiusSm = `${round(1 + softnessRatio * 4, 1)}px`
  const radiusMd = `${round(2 + softnessRatio * 5, 1)}px`
  const radiusLg = `${round(3 + softnessRatio * 7, 1)}px`

  root.style.setProperty('--texture-paper-noise-subtle', String(noiseSubtle))
  root.style.setProperty('--texture-paper-noise-light', String(noiseLight))
  root.style.setProperty('--texture-paper-border-width', borderWidth)
  root.style.setProperty('--texture-paper-border-ink', borderInk)
  root.style.setProperty('--texture-paper-shadow-sm-opacity', String(shadowSmOpacity))
  root.style.setProperty('--texture-paper-shadow-md-opacity', String(shadowMdOpacity))
  root.style.setProperty('--texture-paper-radius-sm', radiusSm)
  root.style.setProperty('--texture-paper-radius-md', radiusMd)
  root.style.setProperty('--texture-paper-radius-lg', radiusLg)

  return settings
}
