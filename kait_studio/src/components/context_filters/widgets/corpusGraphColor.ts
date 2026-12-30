/**
 * Color resolution for the corpus graph canvas.
 *
 * Studio theme tokens are authored in `oklch()` (see `styles/tokens/palette.css`),
 * which `CanvasRenderingContext2D` cannot consume and which no regex can parse.
 * Resolving one requires a DOM probe + `getComputedStyle`, i.e. a forced style
 * recalculation. The graph paint loop touches ~9 colors per node and ~2 per link,
 * so an uncached resolver costs thousands of parses (and potentially thousands of
 * style recalcs) per animation frame.
 *
 * Everything here is therefore cache-first, and the hot path is expected to use
 * `createAlphaRamp` so that per-frame painting is a plain array index.
 */

export interface RGB {
  r: number
  g: number
  b: number
}

const PARSE_CACHE_LIMIT = 512
const STRING_CACHE_LIMIT = 1024

const parseCache = new Map<string, RGB | null>()
const alphaCache = new Map<string, string>()
const mixCache = new Map<string, string>()

const clamp01 = (value: number): number => (value < 0 ? 0 : value > 1 ? 1 : value)

const rememberIn = <T,>(cache: Map<string, T>, key: string, value: T, limit: number): T => {
  if (cache.size >= limit) {
    const oldestKey = cache.keys().next().value
    if (oldestKey !== undefined) cache.delete(oldestKey)
  }
  cache.set(key, value)
  return value
}

const HEX_PATTERN = /^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/
const RGB_PATTERN = /rgba?\s*\(\s*([\d.]+)\s*[,\s]\s*([\d.]+)\s*[,\s]\s*([\d.]+)/i

const parseHex = (color: string): RGB | null => {
  const match = color.match(HEX_PATTERN)
  if (!match) return null

  const hex = match[1]
  if (hex.length === 3) {
    return {
      r: parseInt(hex[0] + hex[0], 16),
      g: parseInt(hex[1] + hex[1], 16),
      b: parseInt(hex[2] + hex[2], 16),
    }
  }

  return {
    r: parseInt(hex.slice(0, 2), 16),
    g: parseInt(hex.slice(2, 4), 16),
    b: parseInt(hex.slice(4, 6), 16),
  }
}

const parseFunctionalRGB = (color: string): RGB | null => {
  const match = color.match(RGB_PATTERN)
  if (!match) return null
  return { r: Number(match[1]), g: Number(match[2]), b: Number(match[3]) }
}

let measureContext: CanvasRenderingContext2D | null | undefined

const getMeasureContext = (): CanvasRenderingContext2D | null => {
  if (measureContext !== undefined) return measureContext

  if (typeof document === 'undefined') {
    measureContext = null
    return null
  }

  const canvas = document.createElement('canvas')
  canvas.width = 1
  canvas.height = 1
  measureContext = canvas.getContext('2d', { willReadFrequently: true })
  return measureContext
}

/**
 * Last resort for `oklch()` / `color-mix()` / named colors.
 *
 * Note this does NOT go through `getComputedStyle`: Chromium serializes a
 * wide-gamut `color` back in its authored space, so an `oklch()` token round-trips
 * as `oklch()` and no regex can read it. Painting one pixel and reading it back is
 * the only path that yields real sRGB bytes for every color syntax the browser
 * supports. Reached only on a cache miss, so the readback happens roughly once per
 * distinct theme token rather than once per draw call.
 */
const resolveViaCanvas = (color: string): RGB | null => {
  const ctx = getMeasureContext()
  if (!ctx) return null

  // Canonical validity probe: an invalid value leaves fillStyle untouched, so it
  // reads back as whichever sentinel was set last. Two sentinels avoid a false
  // negative when the input legitimately equals one of them.
  ctx.fillStyle = '#000000'
  ctx.fillStyle = color
  const againstBlack = ctx.fillStyle
  ctx.fillStyle = '#ffffff'
  ctx.fillStyle = color
  const againstWhite = ctx.fillStyle
  if (againstBlack !== againstWhite) return null

  try {
    ctx.clearRect(0, 0, 1, 1)
    ctx.fillStyle = color
    ctx.fillRect(0, 0, 1, 1)
    const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data
    return { r, g, b }
  } catch {
    // Tainted or unavailable context (jsdom without a canvas backend).
    return null
  }
}

export const parseColorToRGB = (color: string): RGB | null => {
  if (!color) return null

  const cached = parseCache.get(color)
  if (cached !== undefined) return cached

  const parsed = parseHex(color) || parseFunctionalRGB(color) || resolveViaCanvas(color)
  return rememberIn(parseCache, color, parsed, PARSE_CACHE_LIMIT)
}

const linearChannel = (byte: number): number => {
  const channel = byte / 255
  return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4
}

export const getContrastRatio = (first: string, second: string): number => {
  const a = parseColorToRGB(first)
  const b = parseColorToRGB(second)
  if (!a || !b) return 1
  const luminance = ({ r, g, b }: RGB) =>
    0.2126 * linearChannel(r) + 0.7152 * linearChannel(g) + 0.0722 * linearChannel(b)
  const left = luminance(a) + 0.05
  const right = luminance(b) + 0.05
  return Math.max(left, right) / Math.min(left, right)
}

export const rgbToCSS = ({ r, g, b }: RGB, alpha: number = 1): string =>
  `rgba(${Math.round(r)}, ${Math.round(g)}, ${Math.round(b)}, ${clamp01(alpha)})`

export const withAlpha = (color: string, alpha: number = 1): string => {
  const key = `${color}|${alpha}`
  const cached = alphaCache.get(key)
  if (cached !== undefined) return cached

  const rgb = parseColorToRGB(color)
  return rememberIn(alphaCache, key, rgb ? rgbToCSS(rgb, alpha) : color, STRING_CACHE_LIMIT)
}

export const mixColor = (color: string, mixWith: string, amount: number): string => {
  const key = `${color}|${mixWith}|${amount}`
  const cached = mixCache.get(key)
  if (cached !== undefined) return cached

  const source = parseColorToRGB(color)
  const target = parseColorToRGB(mixWith)
  if (!source || !target) return rememberIn(mixCache, key, color, STRING_CACHE_LIMIT)

  const ratio = clamp01(amount)
  return rememberIn(
    mixCache,
    key,
    rgbToCSS({
      r: source.r * (1 - ratio) + target.r * ratio,
      g: source.g * (1 - ratio) + target.g * ratio,
      b: source.b * (1 - ratio) + target.b * ratio,
    }),
    STRING_CACHE_LIMIT
  )
}

/**
 * Normalizes any authored color into a canvas-safe `rgba()` string.
 * Palettes run every entry through this so no `oklch()` literal can leak into the
 * paint loop, where resolving it would cost a style recalculation per draw call.
 */
export const toCanvasColor = (color: string, fallback: string): string => {
  const rgb = parseColorToRGB(color)
  if (rgb) return rgbToCSS(rgb, 1)
  const fallbackRGB = parseColorToRGB(fallback)
  return fallbackRGB ? rgbToCSS(fallbackRGB, 1) : fallback
}

export const readCSSVar = (name: string, fallback: string): string => {
  if (typeof document === 'undefined') return fallback
  const raw = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return raw || fallback
}

export const ALPHA_RAMP_STEPS = 33

export type AlphaRamp = readonly string[]

/**
 * Precomputes `steps` alpha variants of a color so the paint loop can index
 * instead of parsing. Alpha quantization is ~0.03, below the perceptual threshold
 * for the strokes and fills this feeds.
 */
export const createAlphaRamp = (color: string, steps: number = ALPHA_RAMP_STEPS): AlphaRamp => {
  const rgb = parseColorToRGB(color)
  const size = Math.max(2, steps)
  const ramp: string[] = new Array(size)

  for (let index = 0; index < size; index += 1) {
    const alpha = index / (size - 1)
    ramp[index] = rgb ? rgbToCSS(rgb, alpha) : color
  }

  return ramp
}

export const rampAt = (ramp: AlphaRamp, alpha: number): string => {
  const index = Math.round(clamp01(alpha) * (ramp.length - 1))
  return ramp[index]
}

/** Test seam: caches are process-lifetime by design, so tests must be able to reset them. */
export const resetCorpusGraphColorCaches = (): void => {
  parseCache.clear()
  alphaCache.clear()
  mixCache.clear()
}

export const getCorpusGraphColorCacheSizes = () => ({
  parse: parseCache.size,
  alpha: alphaCache.size,
  mix: mixCache.size,
})
