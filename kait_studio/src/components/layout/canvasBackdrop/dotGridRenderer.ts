/**
 * Pure rendering core for the workspace canvas dot-grid backdrop.
 *
 * SSOT for the "subtle" (은은하게) proximity dot grid: grid layout math, level-of-detail
 * spacing, theme-color parsing/lerping, and the single draw entrypoint. This module is
 * framework-agnostic and side-effect free (apart from writing to the provided 2D context),
 * so the geometry and color logic stay unit-testable without a DOM/canvas.
 *
 * The React/rAF/pointer/theme wiring lives in `useCanvasDotGridBackdrop.ts`; the mount
 * lives in `WorkspaceCanvasBackdrop.tsx`. Keep this file purely computational.
 */

export interface DotGridView {
  x: number
  y: number
  scale: number
}

/** Quantize one CSS coordinate to the nearest physical pixel without allocating a view object. */
export function snapCanvasCoordinateToDevicePixel(value: number, dpr: number): number {
  const safeDpr = dpr > 0 && Number.isFinite(dpr) ? dpr : 1
  return Number.isFinite(value) ? Math.round(value * safeDpr) / safeDpr : 0
}

/**
 * Resolve the single visual view used by DOM canvas layers and the dot-grid backdrop.
 * Translation is quantized to physical pixels and scale follows the stage's four-decimal
 * transform contract, preventing fractional DPR drift between independently painted layers.
 */
export function snapCanvasViewToDevicePixels(view: DotGridView, dpr: number): DotGridView {
  const scale = Number.isFinite(view.scale) ? Number(view.scale.toFixed(4)) : 1
  return {
    x: snapCanvasCoordinateToDevicePixel(view.x, dpr),
    y: snapCanvasCoordinateToDevicePixel(view.y, dpr),
    scale,
  }
}

export interface DotGridSize {
  width: number
  height: number
}

export interface DotGridPointer {
  x: number
  y: number
}

export interface Rgba {
  r: number
  g: number
  b: number
  a: number
}

export interface DotGridColors {
  base: Rgba
  active: Rgba
}

export interface DotGridConfig {
  /** World-space spacing between dots at scale 1, in CSS px. */
  baseSpacing: number
  /** Below this on-screen spacing the grid doubles (LOD), keeping density readable when zoomed out. */
  minScreenSpacing: number
  /** Above this on-screen spacing the grid halves, keeping the texture present when zoomed in. */
  maxScreenSpacing: number
  /** Resting dot radius, in CSS px (screen-constant so dots stay crisp at any zoom). */
  baseRadius: number
  /** Extra radius added at full proximity activation. */
  addRadius: number
  /** Screen-space radius of the proximity falloff around the pointer, in CSS px. */
  hoverRadius: number
  /** Per-frame lerp factor for the global hover intensity (fade in/out smoothness). */
  intensityEase: number
  /** Falloff sharpness inside the hover radius (higher = tighter focus on the nearest dots). */
  activationExponent: number
  /** Resting dot opacity applied to the theme ink color. */
  baseAlpha: number
  /** Fully-activated dot opacity applied to the theme ink color. */
  activeAlpha: number
  /** Multiplier applied to both alphas in light themes (dark ink on near-white reads heavier). */
  lightAlphaScale: number
}

/**
 * The "은은하게" (subtle, recommended) tuning. Wide gentle falloff, restrained darkening and
 * growth — a quiet spatial reference that only whispers where the cursor is, never competing
 * with canvas content. This constant is the single place to retune the feel.
 */
export const SUBTLE_DOT_GRID_CONFIG: DotGridConfig = {
  baseSpacing: 26,
  minScreenSpacing: 18,
  maxScreenSpacing: 64,
  baseRadius: 1.1,
  addRadius: 1.05,
  hoverRadius: 118,
  intensityEase: 0.16,
  activationExponent: 2,
  baseAlpha: 0.22,
  activeAlpha: 0.55,
  lightAlphaScale: 0.6,
}

/** Theme-neutral mid-gray fallback used until real tokens resolve (or if parsing fails). */
export const FALLBACK_DOT_GRID_COLORS: DotGridColors = {
  base: { r: 130, g: 130, b: 130, a: 0.22 },
  active: { r: 96, g: 96, b: 96, a: 0.5 },
}

export interface DotGridLayout {
  spacing: number
  startX: number
  startY: number
  cols: number
  rows: number
}

const clamp01 = (value: number): number => (value < 0 ? 0 : value > 1 ? 1 : value)

const clampByte = (value: number): number => {
  if (!Number.isFinite(value)) return 0
  if (value < 0) return 0
  if (value > 255) return 255
  return Math.round(value)
}

/**
 * Resolve the on-screen dot spacing for a given zoom, applying level-of-detail so the grid
 * never becomes an unreadable smear when zoomed out or a sparse scatter when zoomed in.
 */
export function resolveDotSpacing(scale: number, config: DotGridConfig): number {
  const safeScale = scale > 0 && Number.isFinite(scale) ? scale : 1
  let spacing = config.baseSpacing * safeScale
  if (!Number.isFinite(spacing) || spacing <= 0) return config.baseSpacing
  let guard = 0
  while (spacing < config.minScreenSpacing && guard < 24) {
    spacing *= 2
    guard += 1
  }
  guard = 0
  while (spacing > config.maxScreenSpacing && guard < 24) {
    spacing /= 2
    guard += 1
  }
  return spacing
}

/**
 * Compute the visible grid window in screen space. Dots live in world space (they pan and
 * scale with content); this projects them through the view transform and clips to the
 * viewport, yielding only the first dot position and the visible col/row counts — no
 * per-dot allocation, so it is cheap to call every frame.
 */
export function getDotGridLayout(view: DotGridView, size: DotGridSize, config: DotGridConfig): DotGridLayout {
  const spacing = resolveDotSpacing(view.scale, config)
  if (size.width <= 0 || size.height <= 0 || spacing <= 0) {
    return { spacing, startX: 0, startY: 0, cols: 0, rows: 0 }
  }
  const firstCol = Math.ceil((0 - view.x) / spacing)
  const firstRow = Math.ceil((0 - view.y) / spacing)
  const startX = view.x + firstCol * spacing
  const startY = view.y + firstRow * spacing
  const cols = startX > size.width ? 0 : Math.floor((size.width - startX) / spacing) + 1
  const rows = startY > size.height ? 0 : Math.floor((size.height - startY) / spacing) + 1
  return {
    spacing,
    startX,
    startY,
    cols: Math.max(0, cols),
    rows: Math.max(0, rows),
  }
}

/** Proximity activation (0..1) for a dot at `distance` from the pointer, scaled by hover intensity. */
export function computeActivation(distance: number, config: DotGridConfig, intensity: number): number {
  if (intensity <= 0 || distance >= config.hoverRadius) return 0
  const proximity = 1 - distance / config.hoverRadius
  return clamp01(intensity) * Math.pow(proximity, config.activationExponent)
}

/** One eased step of the global hover intensity toward its target, snapping when close. */
export function stepIntensity(current: number, target: number, ease: number): number {
  const next = current + (target - current) * ease
  if (Math.abs(target - next) < 0.002) return target
  return next
}

const DEG_TO_RAD = Math.PI / 180

const srgbFromLinear = (linear: number): number => {
  const sign = linear < 0 ? -1 : 1
  const abs = Math.abs(linear)
  const encoded = abs <= 0.0031308 ? 12.92 * abs : 1.055 * Math.pow(abs, 1 / 2.4) - 0.055
  return sign * encoded
}

/** Convert an Oklab triplet (L in 0..1, a/b roughly -0.4..0.4) to 0-255 sRGB channels. */
const oklabToRgb255 = (lightness: number, a: number, b: number): [number, number, number] => {
  const l_ = lightness + 0.3963377774 * a + 0.2158037573 * b
  const m_ = lightness - 0.1055613458 * a - 0.0638541728 * b
  const s_ = lightness - 0.0894841775 * a - 1.2914855480 * b
  const l = l_ * l_ * l_
  const m = m_ * m_ * m_
  const s = s_ * s_ * s_
  const r = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
  const g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
  const blue = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
  return [srgbFromLinear(r) * 255, srgbFromLinear(g) * 255, srgbFromLinear(blue) * 255]
}

const parseComponent = (token: string, percentReference: number): number => {
  if (token === 'none') return 0
  if (token.endsWith('%')) return (parseFloat(token) / 100) * percentReference
  return parseFloat(token)
}

const parseAlphaToken = (token: string | undefined): number => {
  if (token === undefined) return 1
  const trimmed = token.trim()
  if (!trimmed || trimmed === 'none') return 1
  if (trimmed.endsWith('%')) return clamp01(parseFloat(trimmed) / 100)
  return clamp01(parseFloat(trimmed))
}

const splitColorBody = (body: string): { parts: string[]; alpha: number } => {
  const [mainPart, alphaPart] = body.split('/')
  const parts = mainPart.trim().split(/\s+/).filter(Boolean)
  return { parts, alpha: parseAlphaToken(alphaPart) }
}

const parseHexColor = (value: string): Rgba | null => {
  let hex = value.slice(1)
  if (hex.length === 3 || hex.length === 4) {
    hex = hex.split('').map((char) => char + char).join('')
  }
  if (hex.length !== 6 && hex.length !== 8) return null
  const r = parseInt(hex.slice(0, 2), 16)
  const g = parseInt(hex.slice(2, 4), 16)
  const b = parseInt(hex.slice(4, 6), 16)
  const a = hex.length === 8 ? parseInt(hex.slice(6, 8), 16) / 255 : 1
  if ([r, g, b].some((channel) => Number.isNaN(channel))) return null
  return { r: clampByte(r), g: clampByte(g), b: clampByte(b), a: clamp01(a) }
}

/**
 * Parse the string returned by `getComputedStyle(...).color` (or a token value) into rgba.
 *
 * Chromium preserves the authored color space in computed `color`, so KAIT's oklch/oklab
 * palette tokens arrive as `oklch(...)` / `oklab(...)` — those are converted to sRGB here,
 * alongside `rgb()/rgba()`, `color(srgb ...)`, and hex. Returns null on anything unrecognized
 * so callers fall back to a safe, visible default rather than a mangled color.
 */
export function parseRgba(value: string | null | undefined): Rgba | null {
  if (!value) return null
  const trimmed = value.trim()
  const lower = trimmed.toLowerCase()

  if (lower.startsWith('#')) return parseHexColor(trimmed)

  const open = trimmed.indexOf('(')
  const close = trimmed.lastIndexOf(')')
  if (open === -1 || close <= open) return null
  const fn = lower.slice(0, open)
  const body = trimmed.slice(open + 1, close)

  if (fn === 'oklch' || fn === 'oklab') {
    const { parts, alpha } = splitColorBody(body)
    if (parts.length < 3) return null
    const lightness = parseComponent(parts[0], 1)
    if (fn === 'oklch') {
      const chroma = parseComponent(parts[1], 0.4)
      const hue = parts[2] === 'none' ? 0 : parseFloat(parts[2])
      const [r, g, b] = oklabToRgb255(lightness, chroma * Math.cos(hue * DEG_TO_RAD), chroma * Math.sin(hue * DEG_TO_RAD))
      return { r: clampByte(r), g: clampByte(g), b: clampByte(b), a: alpha }
    }
    const [r, g, b] = oklabToRgb255(lightness, parseComponent(parts[1], 0.4), parseComponent(parts[2], 0.4))
    return { r: clampByte(r), g: clampByte(g), b: clampByte(b), a: alpha }
  }

  if (fn === 'color') {
    // e.g. color(srgb 0.9 0.9 0.9 / 0.2) — first token is the color space keyword.
    const { parts, alpha } = splitColorBody(body)
    const channels = parts.slice(1).map((token) => parseComponent(token, 1))
    if (channels.length < 3 || channels.some((channel) => !Number.isFinite(channel))) return null
    return {
      r: clampByte(channels[0] * 255),
      g: clampByte(channels[1] * 255),
      b: clampByte(channels[2] * 255),
      a: alpha,
    }
  }

  if (fn === 'rgb' || fn === 'rgba') {
    const numbers = (body.match(/-?\d*\.?\d+(?:e-?\d+)?/gi) || []).map(Number)
    if (numbers.length < 3 || numbers.slice(0, 3).some((channel) => !Number.isFinite(channel))) return null
    const [r, g, b, a] = numbers
    return { r: clampByte(r), g: clampByte(g), b: clampByte(b), a: numbers.length >= 4 ? clamp01(a) : 1 }
  }

  return null
}

/**
 * Collapse a near-neutral theme ink to a pure gray of equal perceived lightness (Rec.709
 * luma). KAIT color-style palettes tint `--text-primary` with a small hue/chroma, which would
 * make the dot grid drift warm/cool per palette; neutralizing keeps the grid a consistent
 * neutral while still following theme lightness (light dots in dark mode, dark in light).
 */
export function neutralizeRgb(color: Rgba): Rgba {
  const luma = Math.round(0.2126 * color.r + 0.7152 * color.g + 0.0722 * color.b)
  const gray = luma < 0 ? 0 : luma > 255 ? 255 : luma
  return { r: gray, g: gray, b: gray, a: color.a }
}

/**
 * Build resting/active dot colors from one theme ink color plus the config's alpha knobs.
 * `alphaScale` (default 1) attenuates both alphas — used to soften the grid in light themes.
 */
export function buildDotColorsFromInk(ink: Rgba, config: DotGridConfig, alphaScale = 1): DotGridColors {
  const scale = alphaScale > 0 && Number.isFinite(alphaScale) ? alphaScale : 1
  return {
    base: { r: ink.r, g: ink.g, b: ink.b, a: clamp01(config.baseAlpha * scale) },
    active: { r: ink.r, g: ink.g, b: ink.b, a: clamp01(config.activeAlpha * scale) },
  }
}

/** Linear interpolation between two colors, including alpha. */
export function lerpRgba(base: Rgba, active: Rgba, t: number): Rgba {
  const clamped = clamp01(t)
  return {
    r: base.r + (active.r - base.r) * clamped,
    g: base.g + (active.g - base.g) * clamped,
    b: base.b + (active.b - base.b) * clamped,
    a: base.a + (active.a - base.a) * clamped,
  }
}

/** Serialize a color to a canvas-ready `rgba()` string. */
export function rgbaToStyle(color: Rgba): string {
  const alpha = Number(clamp01(color.a).toFixed(3))
  return `rgba(${clampByte(color.r)}, ${clampByte(color.g)}, ${clampByte(color.b)}, ${alpha})`
}

export interface DrawDotGridParams {
  ctx: CanvasRenderingContext2D
  size: DotGridSize
  dpr: number
  view: DotGridView
  pointer: DotGridPointer | null
  intensity: number
  colors: DotGridColors
  config: DotGridConfig
}

/**
 * Draw the full backdrop for one frame.
 *
 * Two passes for efficiency: a single batched fill for all resting dots (everything outside
 * the hover radius), then a small per-dot pass only for dots inside the hover radius (~a few
 * hundred at most). The caller gates this behind an idle-aware rAF loop, so at rest the last
 * painted frame — a plain static grid — simply persists with zero ongoing cost.
 */
export function drawDotGrid(params: DrawDotGridParams): void {
  const { ctx, size, dpr, view, pointer, intensity, colors, config } = params
  const safeDpr = dpr > 0 && Number.isFinite(dpr) ? dpr : 1
  ctx.setTransform(safeDpr, 0, 0, safeDpr, 0, 0)
  ctx.clearRect(0, 0, size.width, size.height)
  if (size.width <= 0 || size.height <= 0) return

  const visualView = snapCanvasViewToDevicePixels(view, safeDpr)
  const layout = getDotGridLayout(visualView, size, config)
  if (layout.cols <= 0 || layout.rows <= 0) return

  const hasPointer = pointer !== null && intensity > 0.001
  const hoverRadiusSq = config.hoverRadius * config.hoverRadius
  const twoPi = Math.PI * 2

  ctx.fillStyle = rgbaToStyle(colors.base)
  ctx.beginPath()
  for (let row = 0; row < layout.rows; row += 1) {
    const y = layout.startY + row * layout.spacing
    for (let col = 0; col < layout.cols; col += 1) {
      const x = layout.startX + col * layout.spacing
      if (hasPointer && pointer) {
        const dx = x - pointer.x
        const dy = y - pointer.y
        if (dx * dx + dy * dy < hoverRadiusSq) continue
      }
      ctx.moveTo(x + config.baseRadius, y)
      ctx.arc(x, y, config.baseRadius, 0, twoPi)
    }
  }
  ctx.fill()

  if (!hasPointer || !pointer) return

  for (let row = 0; row < layout.rows; row += 1) {
    const y = layout.startY + row * layout.spacing
    for (let col = 0; col < layout.cols; col += 1) {
      const x = layout.startX + col * layout.spacing
      const dx = x - pointer.x
      const dy = y - pointer.y
      const distSq = dx * dx + dy * dy
      if (distSq >= hoverRadiusSq) continue
      const activation = computeActivation(Math.sqrt(distSq), config, intensity)
      if (activation <= 0) {
        ctx.fillStyle = rgbaToStyle(colors.base)
        ctx.beginPath()
        ctx.arc(x, y, config.baseRadius, 0, twoPi)
        ctx.fill()
        continue
      }
      ctx.fillStyle = rgbaToStyle(lerpRgba(colors.base, colors.active, activation))
      ctx.beginPath()
      ctx.arc(x, y, config.baseRadius + activation * config.addRadius, 0, twoPi)
      ctx.fill()
    }
  }
}
