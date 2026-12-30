import { useEffect, useState } from 'react'

import type { AiMotionAvatar } from '../../api/aiMotionAvatar.contract'
import { resolveMediaUrlForRender } from '../../utils/mediaUrl'
import { readContentRect, type MotionAvatarRect } from './motionAvatarLayout'

/**
 * PetDex sprite sheets pad the character with large transparent margins, so
 * drawing the full cell makes the pet look tiny and float. An avatar may declare
 * an explicit `content_rect` override, but the sprite is only ever an example —
 * to render *any* sheet correctly we auto-detect the character's tight bounding
 * box (unioned across every non-empty frame so animation motion is preserved).
 *
 * Detection reads pixels via an offscreen canvas. Assets are same-origin in the
 * packaged app and behind the Vite proxy in dev, but we still request CORS and
 * fall back to the full frame if the read is ever tainted or fails — the display
 * canvas never sets crossOrigin, so the pet always renders regardless.
 */

const PAD = 4
const SAMPLE_STEP = 2
const ALPHA_THRESHOLD = 10
const MIN_CELL_PIXELS = 40 // ignore essentially-empty cells

type Detection = MotionAvatarRect | null

const cache = new Map<string, Detection>()
const inflight = new Map<string, Promise<Detection>>()
const listeners = new Set<() => void>()

function notify() {
  listeners.forEach((listener) => listener())
}

function hasExplicitContentRect(avatar: AiMotionAvatar | null | undefined): boolean {
  const r = avatar?.content_rect
  return Boolean(
    r &&
    typeof r.x === 'number' && typeof r.y === 'number' &&
    typeof r.width === 'number' && typeof r.height === 'number' &&
    r.width > 0 && r.height > 0,
  )
}

function intPositive(value: unknown, fallback: number): number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? Math.floor(value) : fallback
}

function detectFromImage(image: HTMLImageElement, avatar: AiMotionAvatar): Detection {
  const fw = intPositive(avatar.frame_width, 192)
  const fh = intPositive(avatar.frame_height, 208)
  const cols = intPositive(avatar.columns, 1)
  const rows = intPositive(avatar.rows, 1)
  const canvas = document.createElement('canvas')
  canvas.width = image.naturalWidth || fw * cols
  canvas.height = image.naturalHeight || fh * rows
  const ctx = canvas.getContext('2d', { willReadFrequently: true })
  if (!ctx) return null
  ctx.drawImage(image, 0, 0)

  let data: Uint8ClampedArray
  try {
    data = ctx.getImageData(0, 0, canvas.width, canvas.height).data
  } catch {
    return null // tainted cross-origin canvas — caller falls back to full frame
  }

  const W = canvas.width
  let minX = fw, minY = fh, maxX = -1, maxY = -1
  for (let cy = 0; cy < rows; cy += 1) {
    for (let cx = 0; cx < cols; cx += 1) {
      let cMinX = fw, cMinY = fh, cMaxX = -1, cMaxY = -1, count = 0
      for (let y = 0; y < fh; y += SAMPLE_STEP) {
        const py = cy * fh + y
        if (py >= canvas.height) break
        for (let x = 0; x < fw; x += SAMPLE_STEP) {
          const px = cx * fw + x
          if (px >= W) break
          if (data[(py * W + px) * 4 + 3] > ALPHA_THRESHOLD) {
            count += 1
            if (x < cMinX) cMinX = x
            if (x > cMaxX) cMaxX = x
            if (y < cMinY) cMinY = y
            if (y > cMaxY) cMaxY = y
          }
        }
      }
      if (count >= MIN_CELL_PIXELS) {
        if (cMinX < minX) minX = cMinX
        if (cMinY < minY) minY = cMinY
        if (cMaxX > maxX) maxX = cMaxX
        if (cMaxY > maxY) maxY = cMaxY
      }
    }
  }

  if (maxX < 0 || maxY < 0) return null
  const x = Math.max(0, minX - PAD)
  const y = Math.max(0, minY - PAD)
  const width = Math.min(fw - x, maxX - minX + 1 + PAD * 2)
  const height = Math.min(fh - y, maxY - minY + 1 + PAD * 2)
  // If the character already fills the cell there is nothing to crop.
  if (width >= fw - PAD && height >= fh - PAD) return null
  return { x, y, width, height }
}

function beginDetection(url: string, avatar: AiMotionAvatar): void {
  if (cache.has(url) || inflight.has(url)) return
  const promise = new Promise<Detection>((resolve) => {
    const image = new Image()
    image.crossOrigin = 'anonymous'
    image.decoding = 'async'
    image.onload = () => {
      try {
        resolve(detectFromImage(image, avatar))
      } catch {
        resolve(null)
      }
    }
    image.onerror = () => resolve(null)
    image.src = url
  }).then((rect) => {
    cache.set(url, rect)
    inflight.delete(url)
    notify()
    return rect
  })
  inflight.set(url, promise)
}

/**
 * Resolve the character crop for an avatar: explicit `content_rect` wins, then a
 * detected box (once available), otherwise the full frame. Re-renders when async
 * detection completes.
 */
export function useResolvedContentRect(avatar: AiMotionAvatar | null | undefined): MotionAvatarRect {
  const [, forceRender] = useState(0)
  const explicit = hasExplicitContentRect(avatar)
  const url = !explicit && avatar ? resolveMediaUrlForRender(avatar.asset_url) : null

  useEffect(() => {
    if (!url || typeof document === 'undefined' || !avatar) return undefined
    if (cache.has(url)) return undefined
    beginDetection(url, avatar)
    const listener = () => forceRender((n) => n + 1)
    listeners.add(listener)
    return () => {
      listeners.delete(listener)
    }
  }, [avatar, url])

  if (explicit || !url) return readContentRect(avatar)
  const detected = cache.get(url)
  return detected ?? readContentRect(avatar)
}
