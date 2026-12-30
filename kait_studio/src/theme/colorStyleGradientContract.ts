import type { ColorStyleMode } from './colorStyleContract'

export const COLOR_STYLE_GRADIENT_STORAGE_KEY = 'kait-color-style-gradient-recipes'

export const COLOR_STYLE_GRADIENT_STYLE_IDS = ['aurora', 'fibonacci'] as const
export type GradientColorStyleMode = (typeof COLOR_STYLE_GRADIENT_STYLE_IDS)[number]

export const COLOR_STYLE_GRADIENT_TEMPLATE_IDS = ['mesh', 'halo', 'petal'] as const
export type ColorStyleGradientTemplateId = (typeof COLOR_STYLE_GRADIENT_TEMPLATE_IDS)[number]

const COLOR_STYLE_GRADIENT_STYLE_SET = new Set<GradientColorStyleMode>(COLOR_STYLE_GRADIENT_STYLE_IDS)
const COLOR_STYLE_GRADIENT_TEMPLATE_SET = new Set<ColorStyleGradientTemplateId>(COLOR_STYLE_GRADIENT_TEMPLATE_IDS)

export const COLOR_STYLE_GRADIENT_CONTROL_IDS = [
  'focusAX',
  'focusAY',
  'focusAStop',
  'focusBX',
  'focusBY',
  'focusBStop',
  'softness',
  'blend',
  'interpolation',
  'canvasAngle',
  'canvasMidStop',
  'panelAngle',
  'panelMidStop',
  'chromeAngle',
  'chromeMidStop',
] as const

export type ColorStyleGradientControlId = (typeof COLOR_STYLE_GRADIENT_CONTROL_IDS)[number]

export interface ColorStyleGradientSettings {
  template: ColorStyleGradientTemplateId
  focusAX: number
  focusAY: number
  focusAStop: number
  focusBX: number
  focusBY: number
  focusBStop: number
  softness: number
  blend: number
  interpolation: number
  canvasAngle: number
  canvasMidStop: number
  panelAngle: number
  panelMidStop: number
  chromeAngle: number
  chromeMidStop: number
}

export interface ColorStyleGradientControlDefinition {
  id: ColorStyleGradientControlId
  min: number
  max: number
  step: number
  unit: string
}

const COLOR_STYLE_GRADIENT_CONTROL_DEFINITION_MAP: Readonly<
  Record<ColorStyleGradientControlId, ColorStyleGradientControlDefinition>
> = Object.freeze({
  focusAX: { id: 'focusAX', min: 0, max: 100, step: 1, unit: '%' },
  focusAY: { id: 'focusAY', min: 0, max: 100, step: 1, unit: '%' },
  focusAStop: { id: 'focusAStop', min: 8, max: 90, step: 1, unit: '%' },
  focusBX: { id: 'focusBX', min: 0, max: 100, step: 1, unit: '%' },
  focusBY: { id: 'focusBY', min: 0, max: 100, step: 1, unit: '%' },
  focusBStop: { id: 'focusBStop', min: 8, max: 90, step: 1, unit: '%' },
  softness: { id: 'softness', min: 0, max: 100, step: 1, unit: '%' },
  blend: { id: 'blend', min: 0, max: 100, step: 1, unit: '%' },
  interpolation: { id: 'interpolation', min: 0, max: 100, step: 1, unit: '%' },
  canvasAngle: { id: 'canvasAngle', min: 0, max: 360, step: 1, unit: 'deg' },
  canvasMidStop: { id: 'canvasMidStop', min: 10, max: 90, step: 1, unit: '%' },
  panelAngle: { id: 'panelAngle', min: 0, max: 360, step: 1, unit: 'deg' },
  panelMidStop: { id: 'panelMidStop', min: 10, max: 90, step: 1, unit: '%' },
  chromeAngle: { id: 'chromeAngle', min: 0, max: 360, step: 1, unit: 'deg' },
  chromeMidStop: { id: 'chromeMidStop', min: 10, max: 90, step: 1, unit: '%' },
})

export const COLOR_STYLE_GRADIENT_CONTROLS: readonly ColorStyleGradientControlDefinition[] =
  Object.freeze(COLOR_STYLE_GRADIENT_CONTROL_IDS.map((id) => COLOR_STYLE_GRADIENT_CONTROL_DEFINITION_MAP[id]))

export const COLOR_STYLE_GRADIENT_DEFAULTS: Readonly<
  Record<GradientColorStyleMode, ColorStyleGradientSettings>
> = Object.freeze({
  aurora: Object.freeze({
    template: 'halo',
    focusAX: 18,
    focusAY: 20,
    focusAStop: 46,
    focusBX: 84,
    focusBY: 16,
    focusBStop: 34,
    softness: 68,
    blend: 74,
    interpolation: 46,
    canvasAngle: 214,
    canvasMidStop: 54,
    panelAngle: 176,
    panelMidStop: 46,
    chromeAngle: 148,
    chromeMidStop: 40,
  }),
  fibonacci: Object.freeze({
    template: 'mesh',
    focusAX: 18,
    focusAY: 18,
    focusAStop: 42,
    focusBX: 82,
    focusBY: 14,
    focusBStop: 34,
    softness: 72,
    blend: 62,
    interpolation: 58,
    canvasAngle: 164,
    canvasMidStop: 56,
    panelAngle: 146,
    panelMidStop: 48,
    chromeAngle: 124,
    chromeMidStop: 42,
  }),
})

const COLOR_STYLE_GRADIENT_ACTIVE_ATTR = 'data-color-style-gradient-active'

export const COLOR_STYLE_GRADIENT_ROOT_VARIABLES = [
  '--color-style-gradient-focus-a-x',
  '--color-style-gradient-focus-a-y',
  '--color-style-gradient-focus-a-stop',
  '--color-style-gradient-focus-a-feather-stop',
  '--color-style-gradient-focus-b-x',
  '--color-style-gradient-focus-b-y',
  '--color-style-gradient-focus-b-stop',
  '--color-style-gradient-focus-b-feather-stop',
  '--color-style-gradient-focus-core-blend',
  '--color-style-gradient-focus-feather-blend',
  '--color-style-gradient-ambient-soft-blend',
  '--color-style-gradient-ambient-blend',
  '--color-style-gradient-ambient-strong-blend',
  '--color-style-gradient-canvas-angle',
  '--color-style-gradient-canvas-mid-stop',
  '--color-style-gradient-panel-angle',
  '--color-style-gradient-panel-mid-stop',
  '--color-style-gradient-chrome-angle',
  '--color-style-gradient-chrome-mid-stop',
  '--color-style-gradient-structure-canvas',
  '--color-style-gradient-structure-panel',
  '--color-style-gradient-structure-chrome',
] as const

type GradientStoragePayload = Partial<Record<GradientColorStyleMode, Partial<Record<keyof ColorStyleGradientSettings, unknown>>>>

function readStoredColorStyleGradientPayload(): GradientStoragePayload | null {
  if (typeof window === 'undefined') return null
  try {
    const raw = localStorage.getItem(COLOR_STYLE_GRADIENT_STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null
    return parsed as GradientStoragePayload
  } catch {
    return null
  }
}

const clamp = (value: number, min: number, max: number): number => Math.min(max, Math.max(min, value))
const round = (value: number, digits: number = 2): number => {
  const precision = 10 ** digits
  return Math.round(value * precision) / precision
}

const buildFocusGradientLayer = (params: {
  colorVar: string
  xVar: string
  yVar: string
  spreadVar: string
  featherStopVar: string
}): string => (
  `radial-gradient(circle at ${params.xVar} ${params.yVar}, ` +
  `color-mix(in oklab, ${params.colorVar} var(--color-style-gradient-focus-core-blend), transparent) 0%, ` +
  `color-mix(in oklab, ${params.colorVar} var(--color-style-gradient-focus-feather-blend), transparent) ${params.featherStopVar}, ` +
  `transparent ${params.spreadVar})`
)

const buildConicGradientLayer = (params: {
  angleVar: string
  origin: string
  startColorVar: string
  midColorVar: string
  endColorVar: string
}): string => (
  `conic-gradient(from ${params.angleVar} at ${params.origin}, ` +
  `color-mix(in oklab, ${params.startColorVar} var(--color-style-gradient-ambient-soft-blend), transparent) 0deg, ` +
  `color-mix(in oklab, ${params.midColorVar} var(--color-style-gradient-ambient-blend), transparent) 120deg, ` +
  `color-mix(in oklab, ${params.endColorVar} var(--color-style-gradient-ambient-strong-blend), transparent) 240deg, ` +
  `color-mix(in oklab, ${params.startColorVar} var(--color-style-gradient-ambient-soft-blend), transparent) 360deg)`
)

const buildDiffuseField = (params: {
  origin: string
  startColorVar: string
  midColorVar: string
  endColorVar: string
  midStopVar: string
}): string => (
  `radial-gradient(circle at ${params.origin}, ` +
  `${params.startColorVar} 0%, ` +
  `${params.midColorVar} ${params.midStopVar}, ` +
  `${params.endColorVar} 100%)`
)

const joinLayers = (...layers: string[]): string => layers.join(', ')

const buildTemplateGradientStructures = (
  template: ColorStyleGradientTemplateId,
): Readonly<Record<'canvas' | 'panel' | 'chrome', string>> => {
  const focusAColor = 'var(--color-style-gradient-focus-a-color)'
  const focusBColor = 'var(--color-style-gradient-focus-b-color)'

  const focusACanvas = buildFocusGradientLayer({
    colorVar: focusAColor,
    xVar: 'var(--color-style-gradient-focus-a-x)',
    yVar: 'var(--color-style-gradient-focus-a-y)',
    spreadVar: 'var(--color-style-gradient-focus-a-stop)',
    featherStopVar: 'var(--color-style-gradient-focus-a-feather-stop)',
  })
  const focusBCanvas = buildFocusGradientLayer({
    colorVar: focusBColor,
    xVar: 'var(--color-style-gradient-focus-b-x)',
    yVar: 'var(--color-style-gradient-focus-b-y)',
    spreadVar: 'var(--color-style-gradient-focus-b-stop)',
    featherStopVar: 'var(--color-style-gradient-focus-b-feather-stop)',
  })
  const focusAPanel = buildFocusGradientLayer({
    colorVar: focusAColor,
    xVar: 'var(--color-style-gradient-focus-a-x)',
    yVar: 'calc(var(--color-style-gradient-focus-a-y) + 10%)',
    spreadVar: 'calc(var(--color-style-gradient-focus-a-stop) + 10%)',
    featherStopVar: 'var(--color-style-gradient-focus-a-feather-stop)',
  })
  const focusBPanel = buildFocusGradientLayer({
    colorVar: focusBColor,
    xVar: 'var(--color-style-gradient-focus-b-x)',
    yVar: 'calc(var(--color-style-gradient-focus-b-y) + 12%)',
    spreadVar: 'calc(var(--color-style-gradient-focus-b-stop) + 12%)',
    featherStopVar: 'var(--color-style-gradient-focus-b-feather-stop)',
  })
  const focusAChrome = buildFocusGradientLayer({
    colorVar: focusAColor,
    xVar: 'calc(var(--color-style-gradient-focus-a-x) - 4%)',
    yVar: '50%',
    spreadVar: 'calc(var(--color-style-gradient-focus-a-stop) + 4%)',
    featherStopVar: 'var(--color-style-gradient-focus-a-feather-stop)',
  })
  const focusBChrome = buildFocusGradientLayer({
    colorVar: focusBColor,
    xVar: 'calc(var(--color-style-gradient-focus-b-x) + 4%)',
    yVar: '45%',
    spreadVar: 'calc(var(--color-style-gradient-focus-b-stop) + 4%)',
    featherStopVar: 'var(--color-style-gradient-focus-b-feather-stop)',
  })

  if (template === 'halo') {
    return Object.freeze({
      canvas: joinLayers(
        `radial-gradient(circle at 50% 46%, ` +
          `color-mix(in oklab, ${focusAColor} var(--color-style-gradient-ambient-strong-blend), transparent) 0%, ` +
          `color-mix(in oklab, ${focusAColor} var(--color-style-gradient-ambient-blend), transparent) calc(var(--color-style-gradient-focus-a-stop) + 8%), ` +
          `transparent calc(var(--color-style-gradient-focus-a-stop) + 26%))`,
        focusBCanvas,
        buildConicGradientLayer({
          angleVar: 'var(--color-style-gradient-canvas-angle)',
          origin: '50% 48%',
          startColorVar: 'var(--color-style-gradient-canvas-start)',
          midColorVar: 'var(--color-style-gradient-canvas-mid)',
          endColorVar: 'var(--color-style-gradient-canvas-end)',
        }),
        buildDiffuseField({
          origin: '50% 48%',
          startColorVar: 'var(--color-style-gradient-canvas-start)',
          midColorVar: 'var(--color-style-gradient-canvas-mid)',
          endColorVar: 'var(--color-style-gradient-canvas-end)',
          midStopVar: 'var(--color-style-gradient-canvas-mid-stop)',
        }),
      ),
      panel: joinLayers(
        `radial-gradient(circle at 50% 10%, ` +
          `color-mix(in oklab, ${focusAColor} var(--color-style-gradient-ambient-blend), transparent) 0%, ` +
          `transparent calc(var(--color-style-gradient-focus-a-stop) + 18%))`,
        focusBPanel,
        buildConicGradientLayer({
          angleVar: 'var(--color-style-gradient-panel-angle)',
          origin: '50% 20%',
          startColorVar: 'var(--color-style-gradient-panel-start)',
          midColorVar: 'var(--color-style-gradient-panel-mid)',
          endColorVar: 'var(--color-style-gradient-panel-end)',
        }),
        buildDiffuseField({
          origin: '50% 20%',
          startColorVar: 'var(--color-style-gradient-panel-start)',
          midColorVar: 'var(--color-style-gradient-panel-mid)',
          endColorVar: 'var(--color-style-gradient-panel-end)',
          midStopVar: 'var(--color-style-gradient-panel-mid-stop)',
        }),
      ),
      chrome: joinLayers(
        `radial-gradient(circle at 50% 50%, ` +
          `color-mix(in oklab, ${focusBColor} var(--color-style-gradient-ambient-blend), transparent) 0%, ` +
          `transparent calc(var(--color-style-gradient-focus-b-stop) + 14%))`,
        focusAChrome,
        buildConicGradientLayer({
          angleVar: 'var(--color-style-gradient-chrome-angle)',
          origin: '50% 50%',
          startColorVar: 'var(--color-style-gradient-chrome-start)',
          midColorVar: 'var(--color-style-gradient-chrome-mid)',
          endColorVar: 'var(--color-style-gradient-chrome-end)',
        }),
        buildDiffuseField({
          origin: '50% 50%',
          startColorVar: 'var(--color-style-gradient-chrome-start)',
          midColorVar: 'var(--color-style-gradient-chrome-mid)',
          endColorVar: 'var(--color-style-gradient-chrome-end)',
          midStopVar: 'var(--color-style-gradient-chrome-mid-stop)',
        }),
      ),
    })
  }

  if (template === 'petal') {
    return Object.freeze({
      canvas: joinLayers(
        buildConicGradientLayer({
          angleVar: 'var(--color-style-gradient-canvas-angle)',
          origin: '50% 52%',
          startColorVar: focusAColor,
          midColorVar: 'var(--color-style-gradient-canvas-mid)',
          endColorVar: focusBColor,
        }),
        focusACanvas,
        focusBCanvas,
        buildDiffuseField({
          origin: '50% 52%',
          startColorVar: 'var(--color-style-gradient-canvas-start)',
          midColorVar: 'var(--color-style-gradient-canvas-mid)',
          endColorVar: 'var(--color-style-gradient-canvas-end)',
          midStopVar: 'var(--color-style-gradient-canvas-mid-stop)',
        }),
      ),
      panel: joinLayers(
        buildConicGradientLayer({
          angleVar: 'var(--color-style-gradient-panel-angle)',
          origin: '50% 24%',
          startColorVar: focusAColor,
          midColorVar: 'var(--color-style-gradient-panel-mid)',
          endColorVar: focusBColor,
        }),
        focusAPanel,
        focusBPanel,
        buildDiffuseField({
          origin: '50% 22%',
          startColorVar: 'var(--color-style-gradient-panel-start)',
          midColorVar: 'var(--color-style-gradient-panel-mid)',
          endColorVar: 'var(--color-style-gradient-panel-end)',
          midStopVar: 'var(--color-style-gradient-panel-mid-stop)',
        }),
      ),
      chrome: joinLayers(
        buildConicGradientLayer({
          angleVar: 'var(--color-style-gradient-chrome-angle)',
          origin: '50% 50%',
          startColorVar: focusAColor,
          midColorVar: 'var(--color-style-gradient-chrome-mid)',
          endColorVar: focusBColor,
        }),
        focusAChrome,
        focusBChrome,
        buildDiffuseField({
          origin: '50% 50%',
          startColorVar: 'var(--color-style-gradient-chrome-start)',
          midColorVar: 'var(--color-style-gradient-chrome-mid)',
          endColorVar: 'var(--color-style-gradient-chrome-end)',
          midStopVar: 'var(--color-style-gradient-chrome-mid-stop)',
        }),
      ),
    })
  }

  return Object.freeze({
    canvas: joinLayers(
      focusACanvas,
      focusBCanvas,
      buildConicGradientLayer({
        angleVar: 'var(--color-style-gradient-canvas-angle)',
        origin: '50% 52%',
        startColorVar: 'var(--color-style-gradient-canvas-start)',
        midColorVar: 'var(--color-style-gradient-canvas-mid)',
        endColorVar: 'var(--color-style-gradient-canvas-end)',
      }),
      buildDiffuseField({
        origin: '50% 52%',
        startColorVar: 'var(--color-style-gradient-canvas-start)',
        midColorVar: 'var(--color-style-gradient-canvas-mid)',
        endColorVar: 'var(--color-style-gradient-canvas-end)',
        midStopVar: 'var(--color-style-gradient-canvas-mid-stop)',
      }),
    ),
    panel: joinLayers(
      focusAPanel,
      focusBPanel,
      buildConicGradientLayer({
        angleVar: 'var(--color-style-gradient-panel-angle)',
        origin: '50% 18%',
        startColorVar: 'var(--color-style-gradient-panel-start)',
        midColorVar: 'var(--color-style-gradient-panel-mid)',
        endColorVar: 'var(--color-style-gradient-panel-end)',
      }),
      buildDiffuseField({
        origin: '50% 18%',
        startColorVar: 'var(--color-style-gradient-panel-start)',
        midColorVar: 'var(--color-style-gradient-panel-mid)',
        endColorVar: 'var(--color-style-gradient-panel-end)',
        midStopVar: 'var(--color-style-gradient-panel-mid-stop)',
      }),
    ),
    chrome: joinLayers(
      focusAChrome,
      focusBChrome,
      buildConicGradientLayer({
        angleVar: 'var(--color-style-gradient-chrome-angle)',
        origin: '50% 50%',
        startColorVar: 'var(--color-style-gradient-chrome-start)',
        midColorVar: 'var(--color-style-gradient-chrome-mid)',
        endColorVar: 'var(--color-style-gradient-chrome-end)',
      }),
      buildDiffuseField({
        origin: '50% 50%',
        startColorVar: 'var(--color-style-gradient-chrome-start)',
        midColorVar: 'var(--color-style-gradient-chrome-mid)',
        endColorVar: 'var(--color-style-gradient-chrome-end)',
        midStopVar: 'var(--color-style-gradient-chrome-mid-stop)',
      }),
    ),
  })
}

export function isGradientColorStyle(value: unknown): value is GradientColorStyleMode {
  return typeof value === 'string' && COLOR_STYLE_GRADIENT_STYLE_SET.has(value as GradientColorStyleMode)
}

export function isColorStyleGradientTemplateId(value: unknown): value is ColorStyleGradientTemplateId {
  return typeof value === 'string' && COLOR_STYLE_GRADIENT_TEMPLATE_SET.has(value as ColorStyleGradientTemplateId)
}

export function sanitizeColorStyleGradientSettings(
  colorStyle: GradientColorStyleMode,
  input?: Partial<Record<keyof ColorStyleGradientSettings, unknown>> | null,
): ColorStyleGradientSettings {
  const next = { ...COLOR_STYLE_GRADIENT_DEFAULTS[colorStyle] }

  if (isColorStyleGradientTemplateId(input?.template)) {
    next.template = input.template
  }

  COLOR_STYLE_GRADIENT_CONTROLS.forEach(({ id, min, max }) => {
    const raw = input?.[id]
    if (typeof raw !== 'number' || Number.isNaN(raw)) return
    next[id] = clamp(raw, min, max)
  })

  return next
}

export function readInitialColorStyleGradientSettings(
  colorStyle: GradientColorStyleMode,
): ColorStyleGradientSettings {
  const stored = readStoredColorStyleGradientPayload()?.[colorStyle]
  return sanitizeColorStyleGradientSettings(colorStyle, stored)
}

export function readInitialColorStyleGradientSettingsMap(): Record<
  GradientColorStyleMode,
  ColorStyleGradientSettings
> {
  const stored = readStoredColorStyleGradientPayload()
  return COLOR_STYLE_GRADIENT_STYLE_IDS.reduce<Record<GradientColorStyleMode, ColorStyleGradientSettings>>(
    (acc, colorStyle) => {
      acc[colorStyle] = sanitizeColorStyleGradientSettings(colorStyle, stored?.[colorStyle])
      return acc
    },
    {} as Record<GradientColorStyleMode, ColorStyleGradientSettings>,
  )
}

export function persistColorStyleGradientSettings(
  colorStyle: GradientColorStyleMode,
  settings: ColorStyleGradientSettings,
): void {
  if (typeof window === 'undefined') return
  try {
    const current = readStoredColorStyleGradientPayload() ?? {}
    const next = {
      ...current,
      [colorStyle]: sanitizeColorStyleGradientSettings(colorStyle, settings),
    }
    localStorage.setItem(COLOR_STYLE_GRADIENT_STORAGE_KEY, JSON.stringify(next))
  } catch {
    // Persistence is best-effort; runtime variables remain authoritative for this session.
  }
}

export function buildColorStyleGradientVariableMap(
  settings: ColorStyleGradientSettings,
): Readonly<Record<(typeof COLOR_STYLE_GRADIENT_ROOT_VARIABLES)[number], string>> {
  const softnessRatio = settings.softness / 100
  const blendRatio = settings.blend / 100
  const interpolationRatio = settings.interpolation / 100

  const featherRatio = clamp(
    round(0.82 - softnessRatio * 0.42 + interpolationRatio * 0.24, 4),
    0.18,
    0.92,
  )
  const focusAFeatherStop = round(settings.focusAStop * featherRatio, 1)
  const focusBFeatherStop = round(settings.focusBStop * featherRatio, 1)

  const focusCoreBlend = round(clamp(34 + blendRatio * 50 + interpolationRatio * 8, 18, 96), 1)
  const focusFeatherBlend = round(
    clamp(focusCoreBlend * (0.26 + interpolationRatio * 0.24 - softnessRatio * 0.1), 8, 74),
    1,
  )
  const ambientBlend = round(clamp(10 + blendRatio * 18 + softnessRatio * 6 + interpolationRatio * 4, 8, 40), 1)
  const ambientSoftBlend = round(clamp(ambientBlend * 0.62, 4, 32), 1)
  const ambientStrongBlend = round(clamp(ambientBlend * 1.22, 10, 56), 1)

  const structures = buildTemplateGradientStructures(settings.template)

  return Object.freeze({
    '--color-style-gradient-focus-a-x': `${settings.focusAX}%`,
    '--color-style-gradient-focus-a-y': `${settings.focusAY}%`,
    '--color-style-gradient-focus-a-stop': `${settings.focusAStop}%`,
    '--color-style-gradient-focus-a-feather-stop': `${focusAFeatherStop}%`,
    '--color-style-gradient-focus-b-x': `${settings.focusBX}%`,
    '--color-style-gradient-focus-b-y': `${settings.focusBY}%`,
    '--color-style-gradient-focus-b-stop': `${settings.focusBStop}%`,
    '--color-style-gradient-focus-b-feather-stop': `${focusBFeatherStop}%`,
    '--color-style-gradient-focus-core-blend': `${focusCoreBlend}%`,
    '--color-style-gradient-focus-feather-blend': `${focusFeatherBlend}%`,
    '--color-style-gradient-ambient-soft-blend': `${ambientSoftBlend}%`,
    '--color-style-gradient-ambient-blend': `${ambientBlend}%`,
    '--color-style-gradient-ambient-strong-blend': `${ambientStrongBlend}%`,
    '--color-style-gradient-canvas-angle': `${settings.canvasAngle}deg`,
    '--color-style-gradient-canvas-mid-stop': `${settings.canvasMidStop}%`,
    '--color-style-gradient-panel-angle': `${settings.panelAngle}deg`,
    '--color-style-gradient-panel-mid-stop': `${settings.panelMidStop}%`,
    '--color-style-gradient-chrome-angle': `${settings.chromeAngle}deg`,
    '--color-style-gradient-chrome-mid-stop': `${settings.chromeMidStop}%`,
    '--color-style-gradient-structure-canvas': structures.canvas,
    '--color-style-gradient-structure-panel': structures.panel,
    '--color-style-gradient-structure-chrome': structures.chrome,
  })
}

export function clearColorStyleGradientSettingsFromRoot(root: HTMLElement): void {
  const hadGradientRecipe = root.hasAttribute(COLOR_STYLE_GRADIENT_ACTIVE_ATTR)
    || Boolean(root.style.getPropertyValue('--color-style-gradient-structure-canvas'))

  if (!hadGradientRecipe) {
    return
  }

  COLOR_STYLE_GRADIENT_ROOT_VARIABLES.forEach((variable) => {
    root.style.removeProperty(variable)
  })
  root.removeAttribute(COLOR_STYLE_GRADIENT_ACTIVE_ATTR)
}

export function applyColorStyleGradientSettingsToRoot(
  root: HTMLElement,
  colorStyle: ColorStyleMode,
  input?: Partial<ColorStyleGradientSettings> | null,
): ColorStyleGradientSettings | null {
  if (!isGradientColorStyle(colorStyle)) {
    clearColorStyleGradientSettingsFromRoot(root)
    return null
  }

  const settings = input
    ? sanitizeColorStyleGradientSettings(colorStyle, input)
    : readInitialColorStyleGradientSettings(colorStyle)

  const variableMap = buildColorStyleGradientVariableMap(settings)
  Object.entries(variableMap).forEach(([variable, value]) => {
    root.style.setProperty(variable, value)
  })
  root.setAttribute(COLOR_STYLE_GRADIENT_ACTIVE_ATTR, colorStyle)

  return settings
}
