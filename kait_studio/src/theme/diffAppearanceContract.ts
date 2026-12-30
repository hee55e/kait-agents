import type { ColorStyleMode } from './colorStyleContract'
import type { ThemeMode } from './themeContract'

export const DIFF_APPEARANCE_STORAGE_KEY = 'kait-diff-appearance'

export const DIFF_APPEARANCE_MODE_VALUES = ['theme-default', 'custom'] as const
export type DiffAppearanceMode = (typeof DIFF_APPEARANCE_MODE_VALUES)[number]

export interface DiffAppearanceSettings {
  mode: DiffAppearanceMode
  insertedTextBackground: string
  insertedTextBorder: string
  removedTextBackground: string
  removedTextBorder: string
  insertedLineBackground: string
  removedLineBackground: string
  gutterInsertedBackground: string
  gutterRemovedBackground: string
  overviewInsertedForeground: string
  overviewRemovedForeground: string
  unchangedRegionBackground: string
  unchangedRegionForeground: string
  unchangedRegionShadow: string
  movedBorder: string
  movedActiveBorder: string
  useHighContrastDiff: boolean
  autoContrastText: boolean
}

export interface DiffCodeSyntaxColors {
  keyword: string
  string: string
  number: string
  comment: string
  function: string
  type: string
  property: string
  operator: string
  punctuation: string
  constant: string
  tag: string
  attribute: string
}

export interface DiffAppearanceAmbientColors {
  editorBackground: string
  editorForeground: string
  editorMutedForeground: string
  panelBackground: string
  panelBorder: string
  accentColor: string
  insertedBaseColor: string
  removedBaseColor: string
  codeSyntax: DiffCodeSyntaxColors
}

export interface ResolvedDiffAppearance {
  settings: DiffAppearanceSettings
  ambient: DiffAppearanceAmbientColors
  theme: ThemeMode
  colorStyle: ColorStyleMode
  accessibilityFallbackApplied: boolean
}

export interface DiffAppearanceControlState {
  insertedBaseColor: string
  removedBaseColor: string
  textHighlightIntensity: number
  lineHighlightIntensity: number
  gutterTintIntensity: number
  unchangedRegionTintIntensity: number
}

export interface DiffAppearanceResolverParams {
  settings: DiffAppearanceSettings
  theme: ThemeMode
  colorStyle: ColorStyleMode
  root?: HTMLElement | null
}

export interface BuildDiffAppearanceFromControlsParams {
  mode: DiffAppearanceMode
  controls: DiffAppearanceControlState
  ambient: DiffAppearanceAmbientColors
  useHighContrastDiff: boolean
  autoContrastText: boolean
}

const DEFAULT_TEXT_HIGHLIGHT_INTENSITY = 72
const DEFAULT_LINE_HIGHLIGHT_INTENSITY = 68
const DEFAULT_GUTTER_TINT_INTENSITY = 72
const DEFAULT_UNCHANGED_REGION_TINT_INTENSITY = 56

const TEXT_BACKGROUND_ALPHA_BASE = 0.03
const TEXT_BACKGROUND_ALPHA_RANGE = 0.23
const TEXT_BORDER_ALPHA_BASE = 0.02
const TEXT_BORDER_ALPHA_RANGE = 0.12
const TEXT_BORDER_HIGH_CONTRAST_BONUS = 0.04
const LINE_BACKGROUND_ALPHA_BASE = 0.04
const LINE_BACKGROUND_ALPHA_RANGE = 0.2
const GUTTER_BACKGROUND_ALPHA_BASE = 0.05
const GUTTER_BACKGROUND_ALPHA_RANGE = 0.28
const OVERVIEW_FOREGROUND_ALPHA_BASE = 0.32
const OVERVIEW_FOREGROUND_ALPHA_RANGE = 0.5
const UNCHANGED_BACKGROUND_ALPHA_BASE = 0.03
const UNCHANGED_BACKGROUND_ALPHA_RANGE = 0.16
const UNCHANGED_SHADOW_ALPHA_BASE = 0.16
const UNCHANGED_SHADOW_ALPHA_RANGE = 0.32

const THEME_DEFAULT_CONTROL_STATE: Readonly<DiffAppearanceControlState> = Object.freeze({
  insertedBaseColor: '#22c55e',
  removedBaseColor: '#ef4444',
  textHighlightIntensity: DEFAULT_TEXT_HIGHLIGHT_INTENSITY,
  lineHighlightIntensity: DEFAULT_LINE_HIGHLIGHT_INTENSITY,
  gutterTintIntensity: DEFAULT_GUTTER_TINT_INTENSITY,
  unchangedRegionTintIntensity: DEFAULT_UNCHANGED_REGION_TINT_INTENSITY,
})

const FALLBACK_AMBIENT_COLORS: Readonly<Record<ThemeMode, DiffAppearanceAmbientColors>> = Object.freeze({
  dark: Object.freeze({
    editorBackground: '#0a0b0d',
    editorForeground: '#d9dde3',
    editorMutedForeground: '#94a3b8',
    panelBackground: '#15181c',
    panelBorder: '#404852',
    accentColor: '#3b82f6',
    insertedBaseColor: '#22c55e',
    removedBaseColor: '#ef4444',
    codeSyntax: Object.freeze({
      keyword: '#ff8a4c',
      string: '#6ee7b7',
      number: '#fbbf24',
      comment: '#7f8ea3',
      function: '#7dd3fc',
      type: '#c4b5fd',
      property: '#93c5fd',
      operator: '#f0b7a4',
      punctuation: '#aeb7c5',
      constant: '#f9a8d4',
      tag: '#f472b6',
      attribute: '#fdba74',
    }),
  }),
  light: Object.freeze({
    editorBackground: '#f8fafc',
    editorForeground: '#0f172a',
    editorMutedForeground: '#64748b',
    panelBackground: '#ffffff',
    panelBorder: '#cbd5e1',
    accentColor: '#0d9488',
    insertedBaseColor: '#16a34a',
    removedBaseColor: '#dc2626',
    codeSyntax: Object.freeze({
      keyword: '#9a3412',
      string: '#047857',
      number: '#a16207',
      comment: '#64748b',
      function: '#0369a1',
      type: '#7c3aed',
      property: '#1d4ed8',
      operator: '#b45309',
      punctuation: '#475569',
      constant: '#be185d',
      tag: '#be123c',
      attribute: '#c2410c',
    }),
  }),
})

type RgbaColor = {
  r: number
  g: number
  b: number
  a: number
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value))
}

function normalizeIntensity(value: number): number {
  return clamp(Number.isFinite(value) ? value : 0, 0, 100)
}

function intensityToRatio(value: number): number {
  return normalizeIntensity(value) / 100
}

function alphaToIntensity(alpha: number, base: number, range: number, fallback: number): number {
  if (!Number.isFinite(alpha)) return fallback
  if (range <= 0) return fallback
  return normalizeIntensity(Math.round(((alpha - base) / range) * 100))
}

function roundChannel(value: number): number {
  return clamp(Math.round(value), 0, 255)
}

function roundAlpha(value: number): number {
  return Math.round(clamp(value, 0, 1) * 1000) / 1000
}

function rgba(r: number, g: number, b: number, a = 1): RgbaColor {
  return {
    r: roundChannel(r),
    g: roundChannel(g),
    b: roundChannel(b),
    a: roundAlpha(a),
  }
}

function serializeColor(color: RgbaColor): string {
  if (color.a >= 0.999) {
    return rgbToHex(color)
  }
  return `rgba(${color.r}, ${color.g}, ${color.b}, ${color.a})`
}

function rgbToHex(color: Pick<RgbaColor, 'r' | 'g' | 'b'>): string {
  return `#${[color.r, color.g, color.b]
    .map((channel) => channel.toString(16).padStart(2, '0'))
    .join('')}`
}

function parseHexColor(value: string): RgbaColor | null {
  const normalized = value.trim().toLowerCase()
  if (!/^#([a-f\d]{3}|[a-f\d]{6})$/i.test(normalized)) return null
  if (normalized.length === 4) {
    return rgba(
      Number.parseInt(normalized[1] + normalized[1], 16),
      Number.parseInt(normalized[2] + normalized[2], 16),
      Number.parseInt(normalized[3] + normalized[3], 16),
      1,
    )
  }
  return rgba(
    Number.parseInt(normalized.slice(1, 3), 16),
    Number.parseInt(normalized.slice(3, 5), 16),
    Number.parseInt(normalized.slice(5, 7), 16),
    1,
  )
}

function parseRgbColor(value: string): RgbaColor | null {
  const normalized = value.trim().toLowerCase()
  const match = normalized.match(/^rgba?\(([^)]+)\)$/)
  if (!match) return null
  const parts = match[1]
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean)
  if (parts.length !== 3 && parts.length !== 4) return null
  const [r, g, b, a = '1'] = parts
  const red = Number.parseFloat(r)
  const green = Number.parseFloat(g)
  const blue = Number.parseFloat(b)
  const alpha = Number.parseFloat(a)
  if (![red, green, blue, alpha].every(Number.isFinite)) return null
  return rgba(red, green, blue, alpha)
}

function parseCssColor(value: string): RgbaColor | null {
  if (!value) return null
  if (value.trim().toLowerCase() === 'transparent') {
    return rgba(0, 0, 0, 0)
  }
  return parseHexColor(value) ?? parseRgbColor(value)
}

function withAlpha(color: RgbaColor, alpha: number): RgbaColor {
  return rgba(color.r, color.g, color.b, alpha)
}

function mixColors(primary: RgbaColor, secondary: RgbaColor, primaryWeight: number): RgbaColor {
  const weight = clamp(primaryWeight, 0, 1)
  const secondaryWeight = 1 - weight
  return rgba(
    primary.r * weight + secondary.r * secondaryWeight,
    primary.g * weight + secondary.g * secondaryWeight,
    primary.b * weight + secondary.b * secondaryWeight,
    primary.a * weight + secondary.a * secondaryWeight,
  )
}

function compositeOver(background: RgbaColor, overlay: RgbaColor): RgbaColor {
  const alpha = overlay.a + background.a * (1 - overlay.a)
  if (alpha <= 0) return rgba(0, 0, 0, 0)
  return rgba(
    ((overlay.r * overlay.a) + (background.r * background.a * (1 - overlay.a))) / alpha,
    ((overlay.g * overlay.a) + (background.g * background.a * (1 - overlay.a))) / alpha,
    ((overlay.b * overlay.a) + (background.b * background.a * (1 - overlay.a))) / alpha,
    alpha,
  )
}

function channelToLinear(channel: number): number {
  const normalized = channel / 255
  return normalized <= 0.03928
    ? normalized / 12.92
    : ((normalized + 0.055) / 1.055) ** 2.4
}

function relativeLuminance(color: RgbaColor): number {
  return (0.2126 * channelToLinear(color.r)) +
    (0.7152 * channelToLinear(color.g)) +
    (0.0722 * channelToLinear(color.b))
}

function contrastRatio(first: RgbaColor, second: RgbaColor): number {
  const lighter = Math.max(relativeLuminance(first), relativeLuminance(second))
  const darker = Math.min(relativeLuminance(first), relativeLuminance(second))
  return (lighter + 0.05) / (darker + 0.05)
}

function pickReadableForeground(background: RgbaColor, preferred: RgbaColor): RgbaColor {
  const white = rgba(255, 255, 255, 1)
  const black = rgba(15, 23, 42, 1)
  if (contrastRatio(preferred, background) >= 4.5) return preferred
  return contrastRatio(white, background) >= contrastRatio(black, background) ? white : black
}

function ensureOverlayTextContrast(
  overlay: RgbaColor,
  background: RgbaColor,
  foreground: RgbaColor,
  targetContrast: number,
): { color: RgbaColor; adjusted: boolean } {
  const startingAlpha = overlay.a
  let alpha = startingAlpha
  while (alpha >= 0) {
    const candidate = withAlpha(overlay, alpha)
    const composite = compositeOver(background, candidate)
    if (contrastRatio(foreground, composite) >= targetContrast) {
      return { color: candidate, adjusted: alpha !== startingAlpha }
    }
    alpha = roundAlpha(alpha - 0.01)
  }
  return { color: withAlpha(overlay, 0), adjusted: startingAlpha > 0 }
}

function ensureIndicatorContrast(
  indicator: RgbaColor,
  background: RgbaColor,
  targetContrast: number,
  fallbackForeground: RgbaColor,
): { color: RgbaColor; adjusted: boolean } {
  const solidIndicator = withAlpha(indicator, 1)
  if (contrastRatio(solidIndicator, background) >= targetContrast) {
    return { color: indicator, adjusted: false }
  }

  let blendWeight = 0.85
  while (blendWeight >= 0) {
    const mixed = mixColors(solidIndicator, fallbackForeground, blendWeight)
    if (contrastRatio(mixed, background) >= targetContrast) {
      return { color: withAlpha(mixed, indicator.a), adjusted: true }
    }
    blendWeight -= 0.05
  }

  return { color: withAlpha(fallbackForeground, indicator.a), adjusted: true }
}

function sanitizeDiffMode(value: unknown): DiffAppearanceMode {
  return value === 'custom' ? 'custom' : 'theme-default'
}

function sanitizeDiffColor(value: unknown, fallback: string): string {
  if (typeof value !== 'string') return fallback
  const trimmed = value.trim()
  return parseCssColor(trimmed) ? trimmed : fallback
}

function sanitizeBoolean(value: unknown, fallback: boolean): boolean {
  return typeof value === 'boolean' ? value : fallback
}

function readCustomPropertyValue(
  root: HTMLElement,
  propertyName: string,
  rootStyle?: CSSStyleDeclaration | null,
): string {
  try {
    return (rootStyle ?? window.getComputedStyle(root)).getPropertyValue(propertyName).trim()
  } catch {
    return ''
  }
}

function resolveCssColor(
  root: HTMLElement | null | undefined,
  expression: string,
  fallback: string,
  rootStyle?: CSSStyleDeclaration | null,
): string {
  if (!root || typeof document === 'undefined' || typeof window === 'undefined') {
    return fallback
  }

  const customPropertyValue = expression.startsWith('var(')
    ? readCustomPropertyValue(root, expression.slice(4, -1).trim(), rootStyle)
    : ''

  const parsedCustomProperty = parseCssColor(customPropertyValue)
  if (parsedCustomProperty) {
    return serializeColor(parsedCustomProperty)
  }

  const probe = document.createElement('span')
  probe.style.color = expression
  probe.style.position = 'fixed'
  probe.style.opacity = '0'
  probe.style.pointerEvents = 'none'
  root.appendChild(probe)
  try {
    const resolved = window.getComputedStyle(probe).color.trim()
    const parsed = parseCssColor(resolved)
    return parsed ? serializeColor(parsed) : fallback
  } finally {
    probe.remove()
  }
}

function resolveDiffAmbientColors(
  theme: ThemeMode,
  root?: HTMLElement | null,
): DiffAppearanceAmbientColors {
  const fallback = FALLBACK_AMBIENT_COLORS[theme]
  const rootStyle = root && typeof window !== 'undefined' ? window.getComputedStyle(root) : null
  const ambientWithoutSyntax = {
    editorBackground: resolveCssColor(root, 'var(--bg-primary)', fallback.editorBackground, rootStyle),
    editorForeground: resolveCssColor(root, 'var(--kait-text-primary)', fallback.editorForeground, rootStyle),
    editorMutedForeground: resolveCssColor(root, 'var(--kait-text-secondary)', fallback.editorMutedForeground, rootStyle),
    panelBackground: resolveCssColor(root, 'var(--panel-bg)', fallback.panelBackground, rootStyle),
    panelBorder: resolveCssColor(root, 'var(--panel-border)', fallback.panelBorder, rootStyle),
    accentColor: resolveCssColor(root, 'var(--accent-primary)', fallback.accentColor, rootStyle),
    insertedBaseColor: resolveCssColor(root, 'var(--status-active)', fallback.insertedBaseColor, rootStyle),
    removedBaseColor: resolveCssColor(root, 'var(--status-error)', fallback.removedBaseColor, rootStyle),
  }
  return {
    ...ambientWithoutSyntax,
    codeSyntax: deriveDiffCodeSyntaxColors(theme, {
      ...ambientWithoutSyntax,
      codeSyntax: fallback.codeSyntax,
    }),
  }
}

function deriveDiffCodeSyntaxColors(
  theme: ThemeMode,
  ambient: DiffAppearanceAmbientColors,
): DiffCodeSyntaxColors {
  const fallback = FALLBACK_AMBIENT_COLORS[theme].codeSyntax
  const accent = parseCssColor(ambient.accentColor) ?? parseCssColor(fallback.function)!
  const insertedBase = parseCssColor(ambient.insertedBaseColor) ?? parseCssColor(fallback.string)!
  const removedBase = parseCssColor(ambient.removedBaseColor) ?? parseCssColor(fallback.keyword)!
  const editorForeground = parseCssColor(ambient.editorForeground) ?? parseCssColor(fallback.punctuation)!
  const editorMuted = parseCssColor(ambient.editorMutedForeground) ?? parseCssColor(fallback.comment)!

  return {
    keyword: serializeColor(mixColors(removedBase, parseCssColor(fallback.keyword)!, theme === 'dark' ? 0.44 : 0.52)),
    string: serializeColor(mixColors(insertedBase, parseCssColor(fallback.string)!, theme === 'dark' ? 0.52 : 0.48)),
    number: fallback.number,
    comment: serializeColor(mixColors(editorMuted, editorForeground, theme === 'dark' ? 0.78 : 0.86)),
    function: serializeColor(mixColors(accent, parseCssColor(fallback.function)!, theme === 'dark' ? 0.5 : 0.44)),
    type: fallback.type,
    property: serializeColor(mixColors(accent, parseCssColor(fallback.property)!, theme === 'dark' ? 0.38 : 0.34)),
    operator: fallback.operator,
    punctuation: serializeColor(mixColors(editorMuted, editorForeground, theme === 'dark' ? 0.42 : 0.5)),
    constant: fallback.constant,
    tag: fallback.tag,
    attribute: fallback.attribute,
  }
}

function buildDefaultDiffControlState(ambient: DiffAppearanceAmbientColors): DiffAppearanceControlState {
  return {
    insertedBaseColor: ambient.insertedBaseColor,
    removedBaseColor: ambient.removedBaseColor,
    textHighlightIntensity: THEME_DEFAULT_CONTROL_STATE.textHighlightIntensity,
    lineHighlightIntensity: THEME_DEFAULT_CONTROL_STATE.lineHighlightIntensity,
    gutterTintIntensity: THEME_DEFAULT_CONTROL_STATE.gutterTintIntensity,
    unchangedRegionTintIntensity: THEME_DEFAULT_CONTROL_STATE.unchangedRegionTintIntensity,
  }
}

function buildDiffAppearanceTokensFromControls(
  params: BuildDiffAppearanceFromControlsParams,
): { settings: DiffAppearanceSettings; adjusted: boolean } {
  const { mode, controls, ambient, useHighContrastDiff, autoContrastText } = params

  const insertedBase = parseCssColor(controls.insertedBaseColor) ?? parseCssColor(ambient.insertedBaseColor) ?? parseHexColor(THEME_DEFAULT_CONTROL_STATE.insertedBaseColor)!
  const removedBase = parseCssColor(controls.removedBaseColor) ?? parseCssColor(ambient.removedBaseColor) ?? parseHexColor(THEME_DEFAULT_CONTROL_STATE.removedBaseColor)!
  const accent = parseCssColor(ambient.accentColor) ?? parseHexColor(FALLBACK_AMBIENT_COLORS.dark.accentColor)!
  const editorBackground = parseCssColor(ambient.editorBackground) ?? parseHexColor(FALLBACK_AMBIENT_COLORS.dark.editorBackground)!
  const editorForeground = parseCssColor(ambient.editorForeground) ?? parseHexColor(FALLBACK_AMBIENT_COLORS.dark.editorForeground)!
  const editorMutedForeground = parseCssColor(ambient.editorMutedForeground) ?? parseHexColor(FALLBACK_AMBIENT_COLORS.dark.editorMutedForeground)!
  const panelBorder = parseCssColor(ambient.panelBorder) ?? parseHexColor(FALLBACK_AMBIENT_COLORS.dark.panelBorder)!

  const textIntensity = intensityToRatio(controls.textHighlightIntensity)
  const lineIntensity = intensityToRatio(controls.lineHighlightIntensity)
  const gutterIntensity = intensityToRatio(controls.gutterTintIntensity)
  const unchangedIntensity = intensityToRatio(controls.unchangedRegionTintIntensity)
  const textContrastTarget = useHighContrastDiff ? 5.5 : 4.5
  const indicatorContrastTarget = useHighContrastDiff ? 4.5 : 3
  const readableForeground = pickReadableForeground(editorBackground, editorForeground)

  let adjusted = false

  const buildTextOverlay = (baseColor: RgbaColor): RgbaColor => {
    const desired = withAlpha(
      baseColor,
      TEXT_BACKGROUND_ALPHA_BASE + (TEXT_BACKGROUND_ALPHA_RANGE * textIntensity) + (useHighContrastDiff ? 0.02 : 0),
    )
    if (!autoContrastText) return desired
    const guarded = ensureOverlayTextContrast(desired, editorBackground, readableForeground, textContrastTarget)
    adjusted = adjusted || guarded.adjusted
    return guarded.color
  }

  const buildLineOverlay = (baseColor: RgbaColor): RgbaColor => {
    const desired = withAlpha(
      baseColor,
      LINE_BACKGROUND_ALPHA_BASE + (LINE_BACKGROUND_ALPHA_RANGE * lineIntensity) + (useHighContrastDiff ? 0.03 : 0),
    )
    if (!autoContrastText) return desired
    const guarded = ensureOverlayTextContrast(desired, editorBackground, readableForeground, textContrastTarget)
    adjusted = adjusted || guarded.adjusted
    return guarded.color
  }

  const buildIndicator = (baseColor: RgbaColor, alpha: number): RgbaColor => {
    const desired = withAlpha(baseColor, alpha)
    const guarded = ensureIndicatorContrast(desired, editorBackground, indicatorContrastTarget, readableForeground)
    adjusted = adjusted || guarded.adjusted
    return guarded.color
  }

  const insertedTextBackground = buildTextOverlay(insertedBase)
  const removedTextBackground = buildTextOverlay(removedBase)
  const insertedLineBackground = buildLineOverlay(insertedBase)
  const removedLineBackground = buildLineOverlay(removedBase)
  const insertedTextBorder = buildIndicator(
    insertedBase,
    TEXT_BORDER_ALPHA_BASE + (TEXT_BORDER_ALPHA_RANGE * textIntensity) + (useHighContrastDiff ? TEXT_BORDER_HIGH_CONTRAST_BONUS : 0),
  )
  const removedTextBorder = buildIndicator(
    removedBase,
    TEXT_BORDER_ALPHA_BASE + (TEXT_BORDER_ALPHA_RANGE * textIntensity) + (useHighContrastDiff ? TEXT_BORDER_HIGH_CONTRAST_BONUS : 0),
  )
  const gutterInsertedBackground = buildIndicator(
    insertedBase,
    GUTTER_BACKGROUND_ALPHA_BASE + (GUTTER_BACKGROUND_ALPHA_RANGE * gutterIntensity) + (useHighContrastDiff ? 0.08 : 0),
  )
  const gutterRemovedBackground = buildIndicator(
    removedBase,
    GUTTER_BACKGROUND_ALPHA_BASE + (GUTTER_BACKGROUND_ALPHA_RANGE * gutterIntensity) + (useHighContrastDiff ? 0.08 : 0),
  )
  const overviewInsertedForeground = buildIndicator(
    insertedBase,
    OVERVIEW_FOREGROUND_ALPHA_BASE + (OVERVIEW_FOREGROUND_ALPHA_RANGE * gutterIntensity) + (useHighContrastDiff ? 0.08 : 0),
  )
  const overviewRemovedForeground = buildIndicator(
    removedBase,
    OVERVIEW_FOREGROUND_ALPHA_BASE + (OVERVIEW_FOREGROUND_ALPHA_RANGE * gutterIntensity) + (useHighContrastDiff ? 0.08 : 0),
  )

  const unchangedBackgroundColor = mixColors(accent, editorBackground, 0.35)
  const unchangedRegionBackground = buildIndicator(
    unchangedBackgroundColor,
    UNCHANGED_BACKGROUND_ALPHA_BASE + (UNCHANGED_BACKGROUND_ALPHA_RANGE * unchangedIntensity) + (useHighContrastDiff ? 0.04 : 0),
  )
  const unchangedRegionShadow = buildIndicator(
    panelBorder,
    UNCHANGED_SHADOW_ALPHA_BASE + (UNCHANGED_SHADOW_ALPHA_RANGE * unchangedIntensity) + (useHighContrastDiff ? 0.08 : 0),
  )

  const unchangedComposite = compositeOver(editorBackground, unchangedRegionBackground)
  const unchangedForegroundColor = useHighContrastDiff
    ? pickReadableForeground(unchangedComposite, readableForeground)
    : (contrastRatio(editorMutedForeground, unchangedComposite) >= 4
      ? editorMutedForeground
      : pickReadableForeground(unchangedComposite, editorMutedForeground))

  const movedBorderBase = mixColors(accent, insertedBase, 0.55)
  const movedActiveBorderBase = mixColors(accent, removedBase, 0.65)
  const movedBorder = buildIndicator(movedBorderBase, useHighContrastDiff ? 0.94 : 0.74)
  const movedActiveBorder = buildIndicator(movedActiveBorderBase, useHighContrastDiff ? 1 : 0.9)

  return {
    settings: {
      mode,
      insertedTextBackground: serializeColor(insertedTextBackground),
      insertedTextBorder: serializeColor(insertedTextBorder),
      removedTextBackground: serializeColor(removedTextBackground),
      removedTextBorder: serializeColor(removedTextBorder),
      insertedLineBackground: serializeColor(insertedLineBackground),
      removedLineBackground: serializeColor(removedLineBackground),
      gutterInsertedBackground: serializeColor(gutterInsertedBackground),
      gutterRemovedBackground: serializeColor(gutterRemovedBackground),
      overviewInsertedForeground: serializeColor(overviewInsertedForeground),
      overviewRemovedForeground: serializeColor(overviewRemovedForeground),
      unchangedRegionBackground: serializeColor(unchangedRegionBackground),
      unchangedRegionForeground: serializeColor(unchangedForegroundColor),
      unchangedRegionShadow: serializeColor(unchangedRegionShadow),
      movedBorder: serializeColor(movedBorder),
      movedActiveBorder: serializeColor(movedActiveBorder),
      useHighContrastDiff,
      autoContrastText,
    },
    adjusted,
  }
}

export function buildDiffAppearanceFromControls(
  params: BuildDiffAppearanceFromControlsParams,
): DiffAppearanceSettings {
  return buildDiffAppearanceTokensFromControls(params).settings
}

export function deriveDiffAppearanceControlState(
  settings: DiffAppearanceSettings,
  ambient?: Partial<DiffAppearanceAmbientColors>,
): DiffAppearanceControlState {
  const insertedLine = parseCssColor(settings.insertedLineBackground)
  const removedLine = parseCssColor(settings.removedLineBackground)
  const insertedText = parseCssColor(settings.insertedTextBackground)
  const gutterInserted = parseCssColor(settings.gutterInsertedBackground)
  const unchangedBackground = parseCssColor(settings.unchangedRegionBackground)
  const fallbackInserted = parseCssColor(ambient?.insertedBaseColor || '') ?? parseHexColor(THEME_DEFAULT_CONTROL_STATE.insertedBaseColor)!
  const fallbackRemoved = parseCssColor(ambient?.removedBaseColor || '') ?? parseHexColor(THEME_DEFAULT_CONTROL_STATE.removedBaseColor)!

  return {
    insertedBaseColor: rgbToHex(insertedLine ?? insertedText ?? fallbackInserted),
    removedBaseColor: rgbToHex(removedLine ?? fallbackRemoved),
    textHighlightIntensity: alphaToIntensity(
      insertedText?.a ?? Number.NaN,
      TEXT_BACKGROUND_ALPHA_BASE,
      TEXT_BACKGROUND_ALPHA_RANGE,
      DEFAULT_TEXT_HIGHLIGHT_INTENSITY,
    ),
    lineHighlightIntensity: alphaToIntensity(
      insertedLine?.a ?? Number.NaN,
      LINE_BACKGROUND_ALPHA_BASE,
      LINE_BACKGROUND_ALPHA_RANGE,
      DEFAULT_LINE_HIGHLIGHT_INTENSITY,
    ),
    gutterTintIntensity: alphaToIntensity(
      gutterInserted?.a ?? Number.NaN,
      GUTTER_BACKGROUND_ALPHA_BASE,
      GUTTER_BACKGROUND_ALPHA_RANGE,
      DEFAULT_GUTTER_TINT_INTENSITY,
    ),
    unchangedRegionTintIntensity: alphaToIntensity(
      unchangedBackground?.a ?? Number.NaN,
      UNCHANGED_BACKGROUND_ALPHA_BASE,
      UNCHANGED_BACKGROUND_ALPHA_RANGE,
      DEFAULT_UNCHANGED_REGION_TINT_INTENSITY,
    ),
  }
}

export function buildThemeDefaultDiffAppearance(params: {
  theme: ThemeMode
  colorStyle: ColorStyleMode
  root?: HTMLElement | null
  useHighContrastDiff?: boolean
  autoContrastText?: boolean
}): DiffAppearanceSettings {
  const ambient = resolveDiffAmbientColors(params.theme, params.root)
  return buildDiffAppearanceFromControls({
    mode: 'theme-default',
    controls: buildDefaultDiffControlState(ambient),
    ambient,
    useHighContrastDiff: params.useHighContrastDiff ?? false,
    autoContrastText: params.autoContrastText ?? true,
  })
}

export function sanitizeDiffAppearanceSettings(
  value: unknown,
  fallback: DiffAppearanceSettings,
): DiffAppearanceSettings {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return fallback
  const record = value as Partial<Record<keyof DiffAppearanceSettings, unknown>>
  return {
    mode: sanitizeDiffMode(record.mode),
    insertedTextBackground: sanitizeDiffColor(record.insertedTextBackground, fallback.insertedTextBackground),
    insertedTextBorder: sanitizeDiffColor(record.insertedTextBorder, fallback.insertedTextBorder),
    removedTextBackground: sanitizeDiffColor(record.removedTextBackground, fallback.removedTextBackground),
    removedTextBorder: sanitizeDiffColor(record.removedTextBorder, fallback.removedTextBorder),
    insertedLineBackground: sanitizeDiffColor(record.insertedLineBackground, fallback.insertedLineBackground),
    removedLineBackground: sanitizeDiffColor(record.removedLineBackground, fallback.removedLineBackground),
    gutterInsertedBackground: sanitizeDiffColor(record.gutterInsertedBackground, fallback.gutterInsertedBackground),
    gutterRemovedBackground: sanitizeDiffColor(record.gutterRemovedBackground, fallback.gutterRemovedBackground),
    overviewInsertedForeground: sanitizeDiffColor(record.overviewInsertedForeground, fallback.overviewInsertedForeground),
    overviewRemovedForeground: sanitizeDiffColor(record.overviewRemovedForeground, fallback.overviewRemovedForeground),
    unchangedRegionBackground: sanitizeDiffColor(record.unchangedRegionBackground, fallback.unchangedRegionBackground),
    unchangedRegionForeground: sanitizeDiffColor(record.unchangedRegionForeground, fallback.unchangedRegionForeground),
    unchangedRegionShadow: sanitizeDiffColor(record.unchangedRegionShadow, fallback.unchangedRegionShadow),
    movedBorder: sanitizeDiffColor(record.movedBorder, fallback.movedBorder),
    movedActiveBorder: sanitizeDiffColor(record.movedActiveBorder, fallback.movedActiveBorder),
    useHighContrastDiff: sanitizeBoolean(record.useHighContrastDiff, fallback.useHighContrastDiff),
    autoContrastText: sanitizeBoolean(record.autoContrastText, fallback.autoContrastText),
  }
}

export function readInitialDiffAppearance(params: {
  theme: ThemeMode
  colorStyle: ColorStyleMode
  root?: HTMLElement | null
}): DiffAppearanceSettings {
  const themeDefault = buildThemeDefaultDiffAppearance(params)
  if (typeof window === 'undefined') return themeDefault

  try {
    const raw = localStorage.getItem(DIFF_APPEARANCE_STORAGE_KEY)
    if (!raw) return themeDefault
    const parsed = JSON.parse(raw) as unknown
    const mode = sanitizeDiffMode((parsed as { mode?: unknown } | null)?.mode)
    const storedHighContrast = sanitizeBoolean((parsed as { useHighContrastDiff?: unknown } | null)?.useHighContrastDiff, themeDefault.useHighContrastDiff)
    const storedAutoContrast = sanitizeBoolean((parsed as { autoContrastText?: unknown } | null)?.autoContrastText, themeDefault.autoContrastText)
    if (mode !== 'custom') {
      return buildThemeDefaultDiffAppearance({
        ...params,
        useHighContrastDiff: storedHighContrast,
        autoContrastText: storedAutoContrast,
      })
    }
    return sanitizeDiffAppearanceSettings(parsed, {
      ...themeDefault,
      mode: 'custom',
      useHighContrastDiff: storedHighContrast,
      autoContrastText: storedAutoContrast,
    })
  } catch {
    return themeDefault
  }
}

export function persistDiffAppearance(settings: DiffAppearanceSettings): void {
  if (typeof window === 'undefined') return
  localStorage.setItem(DIFF_APPEARANCE_STORAGE_KEY, JSON.stringify(settings))
}

export function resolveDiffAppearanceSettings(
  params: DiffAppearanceResolverParams,
): ResolvedDiffAppearance {
  const ambient = resolveDiffAmbientColors(params.theme, params.root)
  if (params.settings.mode === 'theme-default') {
    return {
      settings: buildDiffAppearanceFromControls({
        mode: 'theme-default',
        controls: buildDefaultDiffControlState(ambient),
        ambient,
        useHighContrastDiff: params.settings.useHighContrastDiff,
        autoContrastText: params.settings.autoContrastText,
      }),
      ambient,
      theme: params.theme,
      colorStyle: params.colorStyle,
      accessibilityFallbackApplied: false,
    }
  }

  const sanitizedSettings = sanitizeDiffAppearanceSettings(params.settings, {
    ...buildThemeDefaultDiffAppearance({
      theme: params.theme,
      colorStyle: params.colorStyle,
      root: params.root,
      useHighContrastDiff: params.settings.useHighContrastDiff,
      autoContrastText: params.settings.autoContrastText,
    }),
    mode: 'custom',
  })
  const controlState = deriveDiffAppearanceControlState(sanitizedSettings, ambient)
  const resolvedCustom = buildDiffAppearanceTokensFromControls({
    mode: 'custom',
    controls: controlState,
    ambient,
    useHighContrastDiff: sanitizedSettings.useHighContrastDiff,
    autoContrastText: sanitizedSettings.autoContrastText,
  })
  return {
    settings: resolvedCustom.settings,
    ambient,
    theme: params.theme,
    colorStyle: params.colorStyle,
    accessibilityFallbackApplied: resolvedCustom.adjusted,
  }
}

export function applyResolvedDiffAppearanceToRoot(
  root: HTMLElement,
  resolved: ResolvedDiffAppearance,
): void {
  const controls = deriveDiffAppearanceControlState(resolved.settings, resolved.ambient)

  root.setAttribute('data-diff-appearance-mode', resolved.settings.mode)
  root.setAttribute('data-diff-high-contrast', resolved.settings.useHighContrastDiff ? 'true' : 'false')
  root.style.setProperty('--diff-appearance-inserted-text-background', resolved.settings.insertedTextBackground)
  root.style.setProperty('--diff-appearance-inserted-text-border', resolved.settings.insertedTextBorder)
  root.style.setProperty('--diff-appearance-removed-text-background', resolved.settings.removedTextBackground)
  root.style.setProperty('--diff-appearance-removed-text-border', resolved.settings.removedTextBorder)
  root.style.setProperty('--diff-appearance-inserted-line-background', resolved.settings.insertedLineBackground)
  root.style.setProperty('--diff-appearance-removed-line-background', resolved.settings.removedLineBackground)
  root.style.setProperty('--diff-appearance-gutter-inserted-background', resolved.settings.gutterInsertedBackground)
  root.style.setProperty('--diff-appearance-gutter-removed-background', resolved.settings.gutterRemovedBackground)
  root.style.setProperty('--diff-appearance-overview-inserted-foreground', resolved.settings.overviewInsertedForeground)
  root.style.setProperty('--diff-appearance-overview-removed-foreground', resolved.settings.overviewRemovedForeground)
  root.style.setProperty('--diff-appearance-unchanged-region-background', resolved.settings.unchangedRegionBackground)
  root.style.setProperty('--diff-appearance-unchanged-region-foreground', resolved.settings.unchangedRegionForeground)
  root.style.setProperty('--diff-appearance-unchanged-region-shadow', resolved.settings.unchangedRegionShadow)
  root.style.setProperty('--diff-appearance-moved-border', resolved.settings.movedBorder)
  root.style.setProperty('--diff-appearance-moved-active-border', resolved.settings.movedActiveBorder)
  root.style.setProperty('--diff-appearance-editor-background', resolved.ambient.editorBackground)
  root.style.setProperty('--diff-appearance-editor-foreground', resolved.ambient.editorForeground)
  root.style.setProperty('--diff-appearance-editor-muted-foreground', resolved.ambient.editorMutedForeground)
  root.style.setProperty('--diff-appearance-panel-background', resolved.ambient.panelBackground)
  root.style.setProperty('--diff-appearance-panel-border', resolved.ambient.panelBorder)
  root.style.setProperty('--diff-appearance-inserted-base-color', controls.insertedBaseColor)
  root.style.setProperty('--diff-appearance-removed-base-color', controls.removedBaseColor)
  root.style.setProperty('--diff-appearance-accent-color', resolved.ambient.accentColor)
  root.style.setProperty('--diff-code-keyword', resolved.ambient.codeSyntax.keyword)
  root.style.setProperty('--diff-code-string', resolved.ambient.codeSyntax.string)
  root.style.setProperty('--diff-code-number', resolved.ambient.codeSyntax.number)
  root.style.setProperty('--diff-code-comment', resolved.ambient.codeSyntax.comment)
  root.style.setProperty('--diff-code-function', resolved.ambient.codeSyntax.function)
  root.style.setProperty('--diff-code-type', resolved.ambient.codeSyntax.type)
  root.style.setProperty('--diff-code-property', resolved.ambient.codeSyntax.property)
  root.style.setProperty('--diff-code-operator', resolved.ambient.codeSyntax.operator)
  root.style.setProperty('--diff-code-punctuation', resolved.ambient.codeSyntax.punctuation)
  root.style.setProperty('--diff-code-constant', resolved.ambient.codeSyntax.constant)
  root.style.setProperty('--diff-code-tag', resolved.ambient.codeSyntax.tag)
  root.style.setProperty('--diff-code-attribute', resolved.ambient.codeSyntax.attribute)
}

export function buildDiffAppearancePreviewVars(
  resolved: ResolvedDiffAppearance,
): Record<`--${string}`, string> {
  const controls = deriveDiffAppearanceControlState(resolved.settings, resolved.ambient)

  return {
    '--diff-appearance-editor-background': resolved.ambient.editorBackground,
    '--diff-appearance-editor-foreground': resolved.ambient.editorForeground,
    '--diff-appearance-editor-muted-foreground': resolved.ambient.editorMutedForeground,
    '--diff-appearance-panel-background': resolved.ambient.panelBackground,
    '--diff-appearance-panel-border': resolved.ambient.panelBorder,
    '--diff-appearance-inserted-base-color': controls.insertedBaseColor,
    '--diff-appearance-removed-base-color': controls.removedBaseColor,
    '--diff-appearance-accent-color': resolved.ambient.accentColor,
    '--diff-code-keyword': resolved.ambient.codeSyntax.keyword,
    '--diff-code-string': resolved.ambient.codeSyntax.string,
    '--diff-code-number': resolved.ambient.codeSyntax.number,
    '--diff-code-comment': resolved.ambient.codeSyntax.comment,
    '--diff-code-function': resolved.ambient.codeSyntax.function,
    '--diff-code-type': resolved.ambient.codeSyntax.type,
    '--diff-code-property': resolved.ambient.codeSyntax.property,
    '--diff-code-operator': resolved.ambient.codeSyntax.operator,
    '--diff-code-punctuation': resolved.ambient.codeSyntax.punctuation,
    '--diff-code-constant': resolved.ambient.codeSyntax.constant,
    '--diff-code-tag': resolved.ambient.codeSyntax.tag,
    '--diff-code-attribute': resolved.ambient.codeSyntax.attribute,
    '--diff-appearance-inserted-text-background': resolved.settings.insertedTextBackground,
    '--diff-appearance-inserted-text-border': resolved.settings.insertedTextBorder,
    '--diff-appearance-removed-text-background': resolved.settings.removedTextBackground,
    '--diff-appearance-removed-text-border': resolved.settings.removedTextBorder,
    '--diff-appearance-inserted-line-background': resolved.settings.insertedLineBackground,
    '--diff-appearance-removed-line-background': resolved.settings.removedLineBackground,
    '--diff-appearance-gutter-inserted-background': resolved.settings.gutterInsertedBackground,
    '--diff-appearance-gutter-removed-background': resolved.settings.gutterRemovedBackground,
    '--diff-appearance-overview-inserted-foreground': resolved.settings.overviewInsertedForeground,
    '--diff-appearance-overview-removed-foreground': resolved.settings.overviewRemovedForeground,
    '--diff-appearance-unchanged-region-background': resolved.settings.unchangedRegionBackground,
    '--diff-appearance-unchanged-region-foreground': resolved.settings.unchangedRegionForeground,
    '--diff-appearance-unchanged-region-shadow': resolved.settings.unchangedRegionShadow,
    '--diff-appearance-moved-border': resolved.settings.movedBorder,
    '--diff-appearance-moved-active-border': resolved.settings.movedActiveBorder,
  }
}
