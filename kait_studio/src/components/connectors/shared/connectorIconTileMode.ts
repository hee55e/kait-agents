import { useEffect, useReducer } from 'react'

/**
 * Runtime classification of connector icon artwork.
 *
 * 'tile'  — the image owns its background (edge ring is opaque, e.g. a brand
 *           app icon like Higgsfield's lime square). Render it full-bleed and
 *           let the artwork be the tile.
 * 'glyph' — the image is a logo mark with transparent surroundings. Render it
 *           on the neutral white backdrop tile.
 *
 * Classification samples an inset edge ring (inset clears baked rounded
 * corners) on a small canvas. Cross-origin images without CORS headers cannot
 * be pixel-read (the anonymous load errors, e.g. higgsfield.ai/favicon.ico);
 * for those a plain reload confirms the image renders, then a URL prior
 * applies: favicon-style assets are designed as standalone square marks and
 * count as 'tile', anything else keeps the safe 'glyph' backdrop.
 */

type IconTileMode = 'tile' | 'glyph'

const SAMPLE_SIZE = 32
const EDGE_INSET = 4
const OPAQUE_ALPHA_THRESHOLD = 16
const TILE_OPAQUE_RATIO = 0.95

const modeCache = new Map<string, IconTileMode>()
const listenersByUrl = new Map<string, Set<() => void>>()
const inFlight = new Set<string>()

function edgeRingPoints(size: number, inset: number): Array<[number, number]> {
  const min = inset
  const max = size - 1 - inset
  const points: Array<[number, number]> = []
  for (const step of [0, 0.2, 0.4, 0.6, 0.8, 1]) {
    const v = Math.round(min + (max - min) * step)
    points.push([v, min], [v, max], [min, v], [max, v])
  }
  return points
}

function resolveMode(url: string, mode: IconTileMode): void {
  modeCache.set(url, mode)
  inFlight.delete(url)
  const listeners = listenersByUrl.get(url)
  listenersByUrl.delete(url)
  listeners?.forEach((listener) => listener())
}

function classifyByPixels(image: HTMLImageElement): IconTileMode {
  const canvas = document.createElement('canvas')
  canvas.width = SAMPLE_SIZE
  canvas.height = SAMPLE_SIZE
  const ctx = canvas.getContext('2d', { willReadFrequently: true })
  if (!ctx) return 'glyph'
  ctx.clearRect(0, 0, SAMPLE_SIZE, SAMPLE_SIZE)
  ctx.drawImage(image, 0, 0, SAMPLE_SIZE, SAMPLE_SIZE)
  const pixels = ctx.getImageData(0, 0, SAMPLE_SIZE, SAMPLE_SIZE).data
  const points = edgeRingPoints(SAMPLE_SIZE, EDGE_INSET)
  const opaqueCount = points.reduce((count, [x, y]) => {
    const alpha = pixels[((y * SAMPLE_SIZE) + x) * 4 + 3]
    return alpha > OPAQUE_ALPHA_THRESHOLD ? count + 1 : count
  }, 0)
  return opaqueCount / points.length >= TILE_OPAQUE_RATIO ? 'tile' : 'glyph'
}

function isFaviconStyleUrl(url: string): boolean {
  try {
    const pathname = new URL(url, window.location.origin).pathname.toLowerCase()
    return pathname.includes('favicon') || pathname.endsWith('.ico')
  } catch {
    return false
  }
}

function classifyIconTileMode(url: string): void {
  if (modeCache.has(url) || inFlight.has(url)) return
  if (typeof document === 'undefined' || typeof Image === 'undefined') {
    resolveMode(url, 'glyph')
    return
  }
  inFlight.add(url)

  const corsImage = new Image()
  corsImage.crossOrigin = 'anonymous'
  corsImage.onload = () => {
    let mode: IconTileMode = 'glyph'
    try {
      mode = classifyByPixels(corsImage)
    } catch {
      // Tainted canvas or decode issue — neutral backdrop is safe.
    }
    resolveMode(url, mode)
  }
  corsImage.onerror = () => {
    // Anonymous load failed (usually a host without CORS headers). Confirm the
    // image still renders with a plain load, then fall back to the URL prior.
    const plainImage = new Image()
    plainImage.onload = () => resolveMode(url, isFaviconStyleUrl(url) ? 'tile' : 'glyph')
    plainImage.onerror = () => resolveMode(url, 'glyph')
    plainImage.src = url
  }
  corsImage.src = url
}

/**
 * True once the icon at iconUrl is known to own its own background tile.
 * Returns false while unknown (neutral backdrop), then flips after the
 * one-time classification resolves; results are cached for the session.
 */
export function useConnectorIconOwnsTile(iconUrl: string | null | undefined): boolean {
  const [, forceRender] = useReducer((count: number) => count + 1, 0)

  useEffect(() => {
    if (!iconUrl || modeCache.has(iconUrl)) return
    let alive = true
    const listener = () => {
      if (alive) forceRender()
    }
    let listeners = listenersByUrl.get(iconUrl)
    if (!listeners) {
      listeners = new Set()
      listenersByUrl.set(iconUrl, listeners)
    }
    listeners.add(listener)
    classifyIconTileMode(iconUrl)
    return () => {
      alive = false
      listenersByUrl.get(iconUrl)?.delete(listener)
    }
  }, [iconUrl])

  return Boolean(iconUrl) && modeCache.get(iconUrl as string) === 'tile'
}
