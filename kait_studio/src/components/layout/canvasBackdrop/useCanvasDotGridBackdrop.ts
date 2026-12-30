import { useEffect, useRef, type MutableRefObject, type RefObject } from 'react'

import {
  FALLBACK_DOT_GRID_COLORS,
  SUBTLE_DOT_GRID_CONFIG,
  buildDotColorsFromInk,
  drawDotGrid,
  neutralizeRgb,
  parseRgba,
  stepIntensity,
  type DotGridColors,
  type DotGridConfig,
  type DotGridPointer,
  type DotGridSize,
  type DotGridView,
} from './dotGridRenderer'

/**
 * CSS custom property (declared on `.workspace-canvas-viewport`) that owns the dot ink color.
 * A plain theme color — resting/active opacity is applied in JS from the config's alpha knobs.
 */
const DOT_INK_VAR = 'var(--workspace-canvas-dot-ink)'

/** Root attributes whose mutation implies a theme change worth re-resolving colors for. */
const THEME_ATTRIBUTE_FILTER = ['class', 'style', 'data-theme', 'data-mode', 'data-color-style', 'data-texture']

/** Frames of no view/pointer/intensity change before the loop parks itself (last frame persists). */
const IDLE_FRAME_LIMIT = 6

export interface UseCanvasDotGridBackdropOptions {
  canvasRef: RefObject<HTMLCanvasElement | null>
  /** Hidden probe element used to resolve token colors via `getComputedStyle`. */
  probeRef: RefObject<HTMLElement | null>
  /** The pan/zoom viewport element — source of pointer/wheel events (canvas is pointer-events:none). */
  viewportRef: RefObject<HTMLElement | null>
  /** Live view transform (updated imperatively during pan); read every frame to stay in lockstep. */
  viewRef: MutableRefObject<DotGridView>
  /** Committed view state — changing it re-wakes the loop for programmatic focus/zoom/reset. */
  viewSignal: DotGridView
  /** Optional same-frame paint channel for parent-owned pan frames outside the viewport. */
  invalidateRef?: MutableRefObject<(() => void) | null>
  config?: DotGridConfig
}

/**
 * Drives the workspace canvas dot-grid backdrop.
 *
 * Reads `viewRef` each animation frame so the grid tracks imperative pans without React
 * re-renders, resolves dot colors from theme tokens (re-resolving on theme mutations), and
 * runs an idle-gated rAF loop that fully parks when nothing is moving — leaving the last
 * static grid painted at zero ongoing cost, per the canvas perf invariants.
 */
export function useCanvasDotGridBackdrop(options: UseCanvasDotGridBackdropOptions): void {
  const { canvasRef, probeRef, viewportRef, viewRef, viewSignal, invalidateRef } = options

  const configRef = useRef<DotGridConfig>(options.config ?? SUBTLE_DOT_GRID_CONFIG)
  configRef.current = options.config ?? SUBTLE_DOT_GRID_CONFIG

  // Imperative machinery is created once on mount and reads refs, so a mount-only effect keeps
  // stable closures. `wakeRef` exposes the wake fn to the separate view/theme re-wake effect.
  const wakeRef = useRef<() => void>(() => {})

  useEffect(() => {
    const canvas = canvasRef.current
    const viewport = viewportRef.current
    if (!canvas || !viewport) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return

    const pointer = { value: null as DotGridPointer | null }
    const size: DotGridSize = { width: 0, height: 0 }
    const colors = { value: FALLBACK_DOT_GRID_COLORS as DotGridColors }
    let dpr = 1
    let intensity = 0
    let rafId: number | null = null
    let running = false
    let idleFrames = 0
    let revision = 0
    let lastSignature = ''

    const measure = (): void => {
      const rect = canvas.getBoundingClientRect()
      dpr = window.devicePixelRatio > 0 ? window.devicePixelRatio : 1
      size.width = rect.width
      size.height = rect.height
      const backingWidth = Math.max(1, Math.round(rect.width * dpr))
      const backingHeight = Math.max(1, Math.round(rect.height * dpr))
      if (canvas.width !== backingWidth) canvas.width = backingWidth
      if (canvas.height !== backingHeight) canvas.height = backingHeight
    }

    const resolveColors = (): void => {
      const probe = probeRef.current ?? canvas
      const previous = probe.style.color
      probe.style.color = DOT_INK_VAR
      const ink = parseRgba(getComputedStyle(probe).color)
      probe.style.color = previous
      const isLightTheme = document.documentElement.getAttribute('data-theme') === 'light'
      const alphaScale = isLightTheme ? configRef.current.lightAlphaScale : 1
      colors.value = ink
        ? buildDotColorsFromInk(neutralizeRgb(ink), configRef.current, alphaScale)
        : FALLBACK_DOT_GRID_COLORS
    }

    const stop = (): void => {
      running = false
      if (rafId !== null) {
        cancelAnimationFrame(rafId)
        rafId = null
      }
    }

    const paintFrame = (advanceIntensity: boolean): boolean => {
      const view = viewRef.current
      const config = configRef.current

      const target = pointer.value ? 1 : 0
      if (advanceIntensity) {
        intensity = stepIntensity(intensity, target, config.intensityEase)
      }

      // Park purely on visual stability: when the frame the loop would paint is identical for
      // IDLE_FRAME_LIMIT frames (view still, intensity settled, pointer at rest), stop and let
      // the last painted frame persist. Any wake source (pointer move, pan/zoom, resize, theme)
      // restarts the loop. This also parks while the cursor rests motionless over the canvas.
      const pointerKey = pointer.value ? `${pointer.value.x.toFixed(1)},${pointer.value.y.toFixed(1)}` : 'none'
      const signature = `${revision}|${view.x}|${view.y}|${view.scale}|${size.width}x${size.height}|${intensity.toFixed(3)}|${pointerKey}`
      if (signature !== lastSignature) {
        drawDotGrid({
          ctx,
          size,
          dpr,
          view,
          pointer: pointer.value,
          intensity,
          colors: colors.value,
          config,
        })
        lastSignature = signature
        idleFrames = 0
        return true
      }

      idleFrames += 1
      return idleFrames <= IDLE_FRAME_LIMIT
    }

    const loop = (): void => {
      rafId = null
      if (!paintFrame(true)) {
        running = false
        return
      }
      rafId = requestAnimationFrame(loop)
    }

    const wake = (): void => {
      idleFrames = 0
      if (running) return
      running = true
      rafId = requestAnimationFrame(loop)
    }

    const paintNow = (): void => {
      idleFrames = 0
      paintFrame(false)
      if (running) return
      running = true
      rafId = requestAnimationFrame(loop)
    }

    wakeRef.current = wake
    if (invalidateRef) invalidateRef.current = paintNow

    const updatePointerFromEvent = (event: PointerEvent): void => {
      const rect = canvas.getBoundingClientRect()
      pointer.value = { x: event.clientX - rect.left, y: event.clientY - rect.top }
      wake()
    }
    const clearPointer = (): void => {
      pointer.value = null
      wake()
    }

    const onPointerMove = (event: PointerEvent): void => updatePointerFromEvent(event)
    const onPointerLeave = (): void => clearPointer()
    const onWheel = (): void => wake()

    viewport.addEventListener('pointermove', onPointerMove)
    viewport.addEventListener('pointerleave', onPointerLeave)
    viewport.addEventListener('pointercancel', onPointerLeave)
    viewport.addEventListener('wheel', onWheel, { passive: true })

    const resizeObserver = new ResizeObserver(() => {
      measure()
      revision += 1
      wake()
    })
    resizeObserver.observe(canvas)

    const themeObserver = new MutationObserver(() => {
      resolveColors()
      revision += 1
      wake()
    })
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: THEME_ATTRIBUTE_FILTER })
    if (document.body) {
      themeObserver.observe(document.body, { attributes: true, attributeFilter: THEME_ATTRIBUTE_FILTER })
    }

    const colorScheme = window.matchMedia?.('(prefers-color-scheme: dark)')
    const onSchemeChange = (): void => {
      resolveColors()
      revision += 1
      wake()
    }
    colorScheme?.addEventListener?.('change', onSchemeChange)

    const onWindowResize = (): void => {
      measure()
      revision += 1
      wake()
    }
    window.addEventListener('resize', onWindowResize)

    measure()
    resolveColors()
    wake()

    return () => {
      stop()
      wakeRef.current = () => {}

      if (invalidateRef?.current === paintNow) invalidateRef.current = null
      viewport.removeEventListener('pointermove', onPointerMove)
      viewport.removeEventListener('pointerleave', onPointerLeave)
      viewport.removeEventListener('pointercancel', onPointerLeave)
      viewport.removeEventListener('wheel', onWheel)
      resizeObserver.disconnect()
      themeObserver.disconnect()
      colorScheme?.removeEventListener?.('change', onSchemeChange)
      window.removeEventListener('resize', onWindowResize)
    }
    // Mount-only: all inputs are refs (stable). View/theme re-wakes are handled below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Re-wake the parked loop when the committed view changes (programmatic focus/zoom/reset,
  // and every frame of the focus animation, which commits view state).
  useEffect(() => {
    wakeRef.current()
  }, [viewSignal])
}
