import { useEffect, useRef } from 'react'
import { usePerformanceStore, type PerformanceSettings } from '../stores/performanceStore'
import { telemetry } from '../services/telemetry'
import { isElectron } from '../utils/platform'
import {
  recordStartupFrame,
  startStartupLongTaskObserver,
  type StartupTimingSnapshot,
} from '../utils/startupTiming'

interface UsePerformanceMonitorOptions {
  enabled?: boolean
  enableFrameMetrics?: boolean
}

function setRootStyleProperty(rootStyle: CSSStyleDeclaration, key: string, value: string): void {
  if (rootStyle.getPropertyValue(key) !== value) {
    rootStyle.setProperty(key, value)
  }
}

function removeRootStyleProperty(rootStyle: CSSStyleDeclaration, key: string): void {
  if (rootStyle.getPropertyValue(key)) {
    rootStyle.removeProperty(key)
  }
}

function setRootAttribute(root: HTMLElement, key: string, value: string): void {
  if (root.getAttribute(key) !== value) {
    root.setAttribute(key, value)
  }
}

function removeRootAttribute(root: HTMLElement, key: string): void {
  if (root.hasAttribute(key)) {
    root.removeAttribute(key)
  }
}

function applyPerformanceSettingsToRoot(settings: PerformanceSettings): void {
  const rootElement = document.documentElement
  const rootStyle = rootElement.style

  // Blur Logic
  if (settings.enableBlur) {
    if (settings.qualityPreset === 'ultra') {
      setRootStyleProperty(rootStyle, '--glass-blur', 'blur(20px) saturate(1.3)')
      setRootStyleProperty(rootStyle, '--glass-blur-heavy', 'blur(40px) saturate(1.5)')
    } else {
      setRootStyleProperty(rootStyle, '--glass-blur', 'blur(10px) saturate(1.1)')
      setRootStyleProperty(rootStyle, '--glass-blur-heavy', 'blur(20px) saturate(1.2)')
    }
  } else {
    setRootStyleProperty(rootStyle, '--glass-blur', 'none')
    setRootStyleProperty(rootStyle, '--glass-blur-heavy', 'none')
  }

  // Shadow Logic
  if (settings.enableShadows) {
    removeRootStyleProperty(rootStyle, '--panel-shadow')
  } else {
    setRootStyleProperty(rootStyle, '--panel-shadow', 'none')
  }

  // Animation Logic
  if (settings.enableAnimations) {
    removeRootStyleProperty(rootStyle, '--anim-duration')
    removeRootStyleProperty(rootStyle, '--transition-fast')
  } else {
    setRootStyleProperty(rootStyle, '--anim-duration', '0s')
    setRootStyleProperty(rootStyle, '--transition-fast', '0s')
  }

  // Quality Attribute for CSS Selectors
  setRootAttribute(rootElement, 'data-quality', settings.qualityPreset)

  // DOM Depth Debugger
  if (settings.debugDOMDepth) {
    setRootAttribute(rootElement, 'data-debug-depth', 'true')
  } else {
    removeRootAttribute(rootElement, 'data-debug-depth')
  }
}

function scheduleAfterNextPresentedFrame(callback: () => void): () => void {
  if (typeof window === 'undefined' || typeof window.requestAnimationFrame !== 'function') {
    callback()
    return () => {}
  }

  let frameId: number | null = null
  let timeoutId: number | null = null

  frameId = window.requestAnimationFrame(() => {
    frameId = null
    timeoutId = window.setTimeout(() => {
      timeoutId = null
      callback()
    }, 0)
  })

  return () => {
    if (frameId !== null) {
      window.cancelAnimationFrame(frameId)
      frameId = null
    }
    if (timeoutId !== null) {
      window.clearTimeout(timeoutId)
      timeoutId = null
    }
  }
}

export function usePerformanceMonitor(options: UsePerformanceMonitorOptions = {}) {
  const {
    enabled = true,
    enableFrameMetrics = enabled,
  } = options

  const updateMetrics = usePerformanceStore((state) => state.updateMetrics)
  const setLatestStartupPerformance = usePerformanceStore((state) => state.setLatestStartupPerformance)

  const frameCountRef = useRef(0)
  const lastTimeRef = useRef(0)
  const animationFrameId = useRef<number | undefined>(undefined)
  const intervalRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const cancelScheduledRootApplyRef = useRef<(() => void) | null>(null)

  // Electron 기본 성능 프리셋 Apply (최초 실행 시)
  useEffect(() => {
    if (!enabled) return
    if (!isElectron()) return
    if (typeof localStorage === 'undefined') return
    const storageKey = 'kait-performance-settings'
    if (localStorage.getItem(storageKey)) return
    usePerformanceStore.getState().setQualityPreset('medium')
  }, [enabled])

  // Inject Platform Attribute once
  useEffect(() => {
    if (!enabled) return
    document.documentElement.setAttribute('data-platform', isElectron() ? 'electron' : 'web')
  }, [enabled])

  // 1-2. FPS/Telemetry loops (pause when window is hidden)
  useEffect(() => {
    if (!enabled || !enableFrameMetrics) return
    const stopFrameLoop = () => {
      if (animationFrameId.current) {
        cancelAnimationFrame(animationFrameId.current)
        animationFrameId.current = undefined
      }
    }

    const startFrameLoop = () => {
      if (animationFrameId.current) return
      const loop = (frameAtMs: number) => {
        frameCountRef.current++
        recordStartupFrame(frameAtMs)
        animationFrameId.current = requestAnimationFrame(loop)
      }
      animationFrameId.current = requestAnimationFrame(loop)
    }

    const stopMetricsLoop = () => {
      if (intervalRef.current) {
        clearInterval(intervalRef.current)
        intervalRef.current = null
      }
    }

    const startMetricsLoop = () => {
      if (intervalRef.current) return
      intervalRef.current = setInterval(() => {
        const now = performance.now()
        const delta = now - lastTimeRef.current
        const fps = Math.round((frameCountRef.current * 1000) / delta)

        // Pull data from Telemetry Service
        const snapshot = telemetry.snapshot()

        const totalEvents = snapshot.sse + snapshot.ws + snapshot.render

        // Batch Update Metrics Store (Once per sec)
        updateMetrics({
          fps,
          frameTime: Math.round((1000 / (fps || 60)) * 10) / 10,

          memoryUsed: performance.memory ? Math.round(performance.memory.usedJSHeapSize / 1024 / 1024) : 0,
          eventsPerSecond: totalEvents,
          activeAnimations: snapshot.animations,
          graphNodeCount: snapshot.nodes,
          graphEdgeCount: snapshot.edges,
        })

        // Sync Counters for UI
        usePerformanceStore.setState((state) => ({
          counters: {
            sse_total: state.counters.sse_total + snapshot.sse,
            sse_last_sec: snapshot.sse,
            ws_total: state.counters.ws_total + snapshot.ws,
            ws_last_sec: snapshot.ws,
            render_total: state.counters.render_total + snapshot.render,
            render_last_sec: snapshot.render,
          }
        }))

        frameCountRef.current = 0
        lastTimeRef.current = now
      }, 1000)
    }

    const applyVisibilityState = () => {
      const isVisible = document.visibilityState === 'visible'
      document.documentElement.setAttribute('data-visibility', isVisible ? 'visible' : 'hidden')

      if (isVisible) {
        frameCountRef.current = 0
        lastTimeRef.current = performance.now()
        startFrameLoop()
        startMetricsLoop()
      } else {
        stopFrameLoop()
        stopMetricsLoop()
        updateMetrics({ fps: 0, frameTime: 0 })
      }
    }

    const stopStartupLongTaskObserver = startStartupLongTaskObserver()
    applyVisibilityState()
    document.addEventListener('visibilitychange', applyVisibilityState)

    return () => {
      document.removeEventListener('visibilitychange', applyVisibilityState)
      stopStartupLongTaskObserver()
      stopFrameLoop()
      stopMetricsLoop()
    }
  }, [enabled, enableFrameMetrics, updateMetrics])

  useEffect(() => {
    if (!enabled || typeof window === 'undefined') return

    const onStartupReady = (event: Event) => {
      const detail = (event as CustomEvent<StartupTimingSnapshot>).detail
      if (detail) setLatestStartupPerformance(detail)
    }

    window.addEventListener('kait:startup-performance-ready', onStartupReady)
    return () => window.removeEventListener('kait:startup-performance-ready', onStartupReady)
  }, [enabled, setLatestStartupPerformance])

  // 3. Apply Quality Settings to CSS Variables without subscribing this
  // top-level workspace component to every performance-store update. Setting
  // changes are delayed until after the click frame so global data-quality
  // invalidation does not block the immediate interaction paint.
  useEffect(() => {
    cancelScheduledRootApplyRef.current?.()
    cancelScheduledRootApplyRef.current = null

    if (!enabled) return

    applyPerformanceSettingsToRoot(usePerformanceStore.getState().settings)

    const unsubscribe = usePerformanceStore.subscribe((state, previousState) => {
      if (state.settings === previousState.settings) return

      cancelScheduledRootApplyRef.current?.()
      cancelScheduledRootApplyRef.current = scheduleAfterNextPresentedFrame(() => {
        cancelScheduledRootApplyRef.current = null
        applyPerformanceSettingsToRoot(usePerformanceStore.getState().settings)
      })
    })

    return () => {
      cancelScheduledRootApplyRef.current?.()
      cancelScheduledRootApplyRef.current = null
      unsubscribe()
    }
  }, [enabled])
}
