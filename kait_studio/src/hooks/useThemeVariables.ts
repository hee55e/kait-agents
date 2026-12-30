/**
 * useThemeVariables - CSS Variable Caching Hook
 *
 * 성능 최적화: getComputedStyle 호출을 캐싱하여 layout thrashing 방지.
 * 테마 변경 시에만 CSS 변수를 다시 읽어옵니다.
 *
 * Usage:
 * ```ts
 * const { getCSSVar, edgeStyles, nodePalette } = useThemeVariables()
 * const color = getCSSVar('--edge-linear', '#89b4fa')
 * ```
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import useStore from '../stores/useStore'

// ============================================================
// Types & Interfaces
// ============================================================

/** Edge style configuration */
export interface EdgeStyle {
  stroke: string
  strokeWidth: number
  strokeDasharray?: string
}

/** Edge styles collection */
export interface EdgeStyles {
  linear: EdgeStyle
  conditional: EdgeStyle
  conditional_default: EdgeStyle
  parallel: EdgeStyle
  selective: EdgeStyle
  cyclic: EdgeStyle
  await: EdgeStyle
  error: EdgeStyle
  labelBg: string
  labelStyle: {
    fontWeight: number
    fontSize: number
    fill: string
  }
}

/** Node palette colors */
export interface NodePalette {
  llm: string
  tool: string
  processor: string
  script: string
  hitl: string
  merge: string
  api: string
  subgraph: string
}

/** UI colors */
export interface UIColors {
  base: string
  mantle: string
  surface0: string
  surface1: string
  surface2: string
  text: string
  textSecondary: string
}

/** OKLCH color utilities */
export interface OKLCHUtilities {
  parseOKLCH: (color: string) => OKLCHColor | null
  toOKLCHString: (color: OKLCHColor) => string
  adjustLightness: (color: string, delta: number) => string
  adjustChroma: (color: string, factor: number) => string
  withAlpha: (color: string, alpha: number) => string
  hoverVariant: (color: string) => string
  activeVariant: (color: string) => string
  mutedVariant: (color: string) => string
}

/** Hook return type */
export interface UseThemeVariablesReturn {
  theme: string | undefined
  getCSSVar: (name: string, fallback?: string) => string
  edgeStyles: EdgeStyles
  nodePalette: NodePalette
  uiColors: UIColors
  cacheVersion: number
  invalidateCache: () => void
  /** OKLCH color manipulation utilities */
  oklch: OKLCHUtilities
}

/** CSS variables map for batch reading */
export interface CSSVariablesMap {
  [varName: string]: string
}

// ============================================================
// Fallback Colors (SSR 및 초기 로드용)
// tokens.css의 :root OKLCH 값과 동기화 필수
// ============================================================
export const FALLBACK_COLORS: Readonly<Record<string, string>> = Object.freeze({
  // Edge colors (OKLCH)
  edgeLinear: 'oklch(0.75 0.12 250)',
  edgeConditional: 'oklch(0.88 0.12 85)',
  edgeParallel: 'oklch(0.65 0.18 160)',
  edgeSelective: 'oklch(0.55 0.22 295)',
  edgeCyclic: 'oklch(0.78 0.14 55)',
  edgeAwait: 'oklch(0.65 0.14 175)',
  edgeError: 'oklch(0.68 0.18 15)',
  colorRed: 'oklch(0.68 0.18 15)',

  // UI colors (OKLCH - Perceptual Black Scale)
  panelBg: 'oklch(0.175 0.005 285)',
  textSecondary: 'oklch(0.65 0.015 285)',
  colorBase: 'oklch(0.145 0.005 285)',
  colorMantle: 'oklch(0.175 0.005 285)',
  colorSurface0: 'oklch(0.195 0.006 285)',
  colorSurface1: 'oklch(0.22 0.007 285)',
  colorSurface2: 'oklch(0.25 0.008 285)',
  colorText: 'oklch(0.93 0.01 285)',

  // Node colors (OKLCH)
  nodeLlm: 'oklch(0.55 0.22 295)',
  nodeTool: 'oklch(0.78 0.11 180)',
  nodeProcessor: 'oklch(0.55 0.01 285)',

  // Logic node colors (OKLCH - High Chroma)
  matrixGreen: 'oklch(0.85 0.25 145)',
  alertAmber: 'oklch(0.78 0.18 70)',
  electricCyan: 'oklch(0.85 0.18 200)',
  networkBlue: 'oklch(0.62 0.2 250)',
  royalGold: 'oklch(0.85 0.17 85)',

  // Accent colors (OKLCH)
  accentPrimary: 'oklch(0.75 0.12 250)',
  colorGreen: 'oklch(0.65 0.18 160)',
  colorYellow: 'oklch(0.88 0.12 85)',
  colorPurple: 'oklch(0.55 0.22 295)',
  colorCyan: 'oklch(0.82 0.1 200)',
  colorOrange: 'oklch(0.78 0.14 55)',
  colorPink: 'oklch(0.82 0.12 350)',
  colorTeal: 'oklch(0.78 0.11 180)',
  colorAmber: 'oklch(0.75 0.16 70)',
})

// ============================================================
// OKLCH Color Manipulation Utilities
// ============================================================

/** OKLCH color components */
export interface OKLCHColor {
  l: number  // Lightness (0-1)
  c: number  // Chroma (0-0.4 typical)
  h: number  // Hue (0-360)
  a?: number // Alpha (0-1)
}

/** Parse OKLCH color string to components */
export const parseOKLCH = (color: string): OKLCHColor | null => {
  // Match: oklch(0.75 0.12 250) or oklch(0.75 0.12 250 / 0.5)
  const match = color.match(/oklch\(\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)(?:\s*\/\s*([\d.]+))?\s*\)/)
  if (!match) return null

  return {
    l: parseFloat(match[1]),
    c: parseFloat(match[2]),
    h: parseFloat(match[3]),
    a: match[4] ? parseFloat(match[4]) : undefined,
  }
}

/** Convert OKLCH components to CSS string */
export const toOKLCHString = (color: OKLCHColor): string => {
  const { l, c, h, a } = color
  if (a !== undefined && a < 1) {
    return `oklch(${l.toFixed(3)} ${c.toFixed(3)} ${h.toFixed(1)} / ${a.toFixed(2)})`
  }
  return `oklch(${l.toFixed(3)} ${c.toFixed(3)} ${h.toFixed(1)})`
}

/**
 * Adjust lightness of an OKLCH color
 * @param color OKLCH color string
 * @param delta Amount to add/subtract (-1 to 1)
 * @returns Modified OKLCH color string
 */
export const adjustLightness = (color: string, delta: number): string => {
  const parsed = parseOKLCH(color)
  if (!parsed) return color

  return toOKLCHString({
    ...parsed,
    l: Math.max(0, Math.min(1, parsed.l + delta)),
  })
}

/**
 * Adjust chroma (saturation) of an OKLCH color
 * @param color OKLCH color string
 * @param factor Multiplier for chroma (0 = grayscale, 1 = unchanged, >1 = more saturated)
 * @returns Modified OKLCH color string
 */
export const adjustChroma = (color: string, factor: number): string => {
  const parsed = parseOKLCH(color)
  if (!parsed) return color

  return toOKLCHString({
    ...parsed,
    c: Math.max(0, Math.min(0.4, parsed.c * factor)),
  })
}

/**
 * Set alpha/opacity of an OKLCH color
 * @param color OKLCH color string
 * @param alpha Alpha value (0-1)
 * @returns Modified OKLCH color string with alpha
 */
export const withAlpha = (color: string, alpha: number): string => {
  const parsed = parseOKLCH(color)
  if (!parsed) return color

  return toOKLCHString({
    ...parsed,
    a: Math.max(0, Math.min(1, alpha)),
  })
}

/**
 * Create a hover variant (slightly lighter)
 * @param color OKLCH color string
 * @returns Hover variant OKLCH color string
 */
export const hoverVariant = (color: string): string => adjustLightness(color, 0.05)

/**
 * Create an active/pressed variant (slightly darker)
 * @param color OKLCH color string
 * @returns Active variant OKLCH color string
 */
export const activeVariant = (color: string): string => adjustLightness(color, -0.05)

/**
 * Create a muted/subtle variant (reduced chroma + alpha)
 * @param color OKLCH color string
 * @returns Muted variant OKLCH color string
 */
export const mutedVariant = (color: string): string => {
  const parsed = parseOKLCH(color)
  if (!parsed) return color

  return toOKLCHString({
    ...parsed,
    c: parsed.c * 0.3,
    a: 0.2,
  })
}

// CSS 변수 이름 → fallback 키 매핑
const CSS_VAR_MAPPING: Record<string, string> = {
  '--edge-linear': 'edgeLinear',
  '--edge-conditional': 'edgeConditional',
  '--edge-parallel': 'edgeParallel',
  '--edge-selective': 'edgeSelective',
  '--edge-cyclic': 'edgeCyclic',
  '--edge-await': 'edgeAwait',
  '--edge-error': 'edgeError',
  '--color-red': 'colorRed',
  '--panel-bg': 'panelBg',
  '--color-mantle': 'panelBg',
  '--text-secondary': 'textSecondary',
  '--color-subtext-1': 'textSecondary',
  '--color-base': 'colorBase',
  '--color-surface-0': 'colorSurface0',
  '--color-surface-1': 'colorSurface1',
  '--color-surface-2': 'colorSurface2',
  '--color-text': 'colorText',
  '--node-llm': 'nodeLlm',
  '--node-tool': 'nodeTool',
  '--node-processor': 'nodeProcessor',
  '--color-matrix-green': 'matrixGreen',
  '--color-alert-amber': 'alertAmber',
  '--color-electric-cyan': 'electricCyan',
  '--color-network-blue': 'networkBlue',
  '--color-royal-gold': 'royalGold',
  '--accent-primary': 'accentPrimary',
  '--color-green': 'colorGreen',
  '--color-yellow': 'colorYellow',
  '--color-purple': 'colorPurple',
  '--color-cyan': 'colorCyan',
  '--color-orange': 'colorOrange',
  '--color-pink': 'colorPink',
  '--color-teal': 'colorTeal',
  '--color-amber': 'colorAmber',
}

// ============================================================
// 글로벌 캐시 (모듈 레벨 싱글톤)
// ============================================================
const globalCache: Map<string, string> = new Map()
let cacheVersion = 0

/**
 * CSS 변수 캐시 무효화 (테마 변경 시 호출)
 */
export const invalidateCSSCache = (): void => {
  globalCache.clear()
  cacheVersion++
}

/**
 * 캐시된 CSS 변수 읽기 (동기)
 */
export const getCSSVariable = (name: string, fallback: string = ''): string => {
  if (typeof document === 'undefined') {
    // SSR: fallback 반환
    const fallbackKey = CSS_VAR_MAPPING[name]
    return fallbackKey ? FALLBACK_COLORS[fallbackKey] : fallback
  }

  // 캐시 히트
  if (globalCache.has(name)) {
    return globalCache.get(name)!
  }

  // 캐시 미스: getComputedStyle 호출
  const value = getComputedStyle(document.documentElement)
    .getPropertyValue(name)
    .trim()

  const finalValue = value || fallback || FALLBACK_COLORS[CSS_VAR_MAPPING[name]] || ''
  globalCache.set(name, finalValue)

  return finalValue
}

/**
 * 여러 CSS 변수를 한 번에 읽기 (batch 최적화)
 */
export const getCSSVariables = (variables: CSSVariablesMap): CSSVariablesMap => {
  if (typeof document === 'undefined') {
    const result: CSSVariablesMap = {}
    for (const [name, fallback] of Object.entries(variables)) {
      const fallbackKey = CSS_VAR_MAPPING[name]
      result[name] = fallbackKey ? FALLBACK_COLORS[fallbackKey] : fallback
    }
    return result
  }

  const result: CSSVariablesMap = {}
  const uncached: [string, string][] = []

  // 캐시된 값 수집
  for (const [name, fallback] of Object.entries(variables)) {
    if (globalCache.has(name)) {
      result[name] = globalCache.get(name)!
    } else {
      uncached.push([name, fallback])
    }
  }

  // 캐시 미스가 있으면 한 번만 getComputedStyle 호출
  if (uncached.length > 0) {
    const styles = getComputedStyle(document.documentElement)
    for (const [name, fallback] of uncached) {
      const value = styles.getPropertyValue(name).trim()
      const finalValue = value || fallback || FALLBACK_COLORS[CSS_VAR_MAPPING[name]] || ''
      globalCache.set(name, finalValue)
      result[name] = finalValue
    }
  }

  return result
}

// ============================================================
// React Hook
// ============================================================

/**
 * useThemeVariables Hook
 *
 * 테마 변경을 감지하고 CSS 변수 캐시를 자동으로 갱신합니다.
 */
export function useThemeVariables(): UseThemeVariablesReturn {
  const theme = useStore((state) => state.theme as string | undefined)
  const [version, setVersion] = useState(cacheVersion)
  const refreshFrameRef = useRef<number | null>(null)

  const scheduleCacheRefresh = useCallback(() => {
    if (typeof window === 'undefined') {
      invalidateCSSCache()
      setVersion((v) => v + 1)
      return
    }

    if (refreshFrameRef.current !== null) return
    refreshFrameRef.current = window.requestAnimationFrame(() => {
      refreshFrameRef.current = null
      invalidateCSSCache()
      setVersion((v) => v + 1)
    })
  }, [])


  // 테마 변경 시 캐시 무효화
  useEffect(() => {
    scheduleCacheRefresh()
  }, [theme, scheduleCacheRefresh])

  useEffect(() => {
    return () => {
      if (typeof window === 'undefined') return
      if (refreshFrameRef.current !== null) {
        window.cancelAnimationFrame(refreshFrameRef.current)
      }
    }
  }, [])

  // MutationObserver로 data-theme 변경 감지 (외부 테마 변경 대응)
  useEffect(() => {
    if (typeof document === 'undefined') return

    const observer = new MutationObserver((mutations) => {
      for (const mutation of mutations) {
        if (
          mutation.type === 'attributes' &&
          (mutation.attributeName === 'data-theme' ||
            mutation.attributeName === 'class')
        ) {
          scheduleCacheRefresh()
          break
        }
      }
    })

    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme', 'class'],
    })

    return () => observer.disconnect()
  }, [scheduleCacheRefresh])

  // 캐시된 getCSSVar 함수
  const getCSSVar = useCallback(
    (name: string, fallback: string = ''): string => {
      return getCSSVariable(name, fallback)
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [version]
  )

  // Edge 스타일 (메모이제이션)
  const edgeStyles = useMemo(
    (): EdgeStyles => ({
      linear: {
        stroke: getCSSVariable('--edge-linear', FALLBACK_COLORS.edgeLinear) + '99',
        strokeWidth: 2,
      },
      conditional: {
        stroke: getCSSVariable('--edge-conditional', FALLBACK_COLORS.edgeConditional),
        strokeDasharray: '6,4',
        strokeWidth: 2,
      },
      conditional_default: {
        stroke: getCSSVariable('--color-red', FALLBACK_COLORS.colorRed),
        strokeDasharray: '4,3',
        strokeWidth: 2,
      },
      parallel: {
        stroke: getCSSVariable('--edge-parallel', FALLBACK_COLORS.edgeParallel),
        strokeWidth: 2,
      },
      selective: {
        stroke: getCSSVariable('--edge-selective', FALLBACK_COLORS.edgeSelective),
        strokeDasharray: '8,4',
        strokeWidth: 2,
      },
      cyclic: {
        stroke: getCSSVariable('--edge-cyclic', FALLBACK_COLORS.edgeCyclic),
        strokeDasharray: '3,3',
        strokeWidth: 2,
      },
      await: {
        stroke: getCSSVariable('--edge-await', FALLBACK_COLORS.edgeAwait),
        strokeDasharray: '6,4',
        strokeWidth: 2,
      },
      error: {
        stroke: getCSSVariable('--color-red', FALLBACK_COLORS.colorRed),
        strokeWidth: 2,
      },
      labelBg: getCSSVariable('--color-mantle', FALLBACK_COLORS.panelBg) + 'F2',
      labelStyle: {
        fontWeight: 500,
        fontSize: 10,
        fill: getCSSVariable('--color-subtext-1', FALLBACK_COLORS.textSecondary),
      },
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [version]
  )

  // Node 팔레트 (메모이제이션)
  const nodePalette = useMemo(
    (): NodePalette => ({
      llm: getCSSVariable('--node-llm', FALLBACK_COLORS.nodeLlm),
      tool: getCSSVariable('--node-tool', FALLBACK_COLORS.nodeTool),
      processor: getCSSVariable('--node-processor', FALLBACK_COLORS.nodeProcessor),
      script: getCSSVariable('--color-matrix-green', FALLBACK_COLORS.matrixGreen),
      hitl: getCSSVariable('--color-alert-amber', FALLBACK_COLORS.alertAmber),
      merge: getCSSVariable('--color-electric-cyan', FALLBACK_COLORS.electricCyan),
      api: getCSSVariable('--color-network-blue', FALLBACK_COLORS.networkBlue),
      subgraph: getCSSVariable('--color-royal-gold', FALLBACK_COLORS.royalGold),
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [version]
  )

  // 기본 UI 색상 (메모이제이션)
  const uiColors = useMemo(
    (): UIColors => ({
      base: getCSSVariable('--color-base', FALLBACK_COLORS.colorBase),
      mantle: getCSSVariable('--color-mantle', FALLBACK_COLORS.panelBg),
      surface0: getCSSVariable('--color-surface-0', FALLBACK_COLORS.colorSurface0),
      surface1: getCSSVariable('--color-surface-1', FALLBACK_COLORS.colorSurface1),
      surface2: getCSSVariable('--color-surface-2', FALLBACK_COLORS.colorSurface2),
      text: getCSSVariable('--color-text', FALLBACK_COLORS.colorText),
      textSecondary: getCSSVariable('--color-subtext-1', FALLBACK_COLORS.textSecondary),
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [version]
  )

  // OKLCH utilities (memoized object reference)
  const oklchUtilities = useMemo(
    (): OKLCHUtilities => ({
      parseOKLCH,
      toOKLCHString,
      adjustLightness,
      adjustChroma,
      withAlpha,
      hoverVariant,
      activeVariant,
      mutedVariant,
    }),
    []
  )

  return {
    theme,
    getCSSVar,
    edgeStyles,
    nodePalette,
    uiColors,
    cacheVersion: version,
    invalidateCache: invalidateCSSCache,
    oklch: oklchUtilities,
  }
}

// ============================================================
// Utility Functions (non-hook, for static usage)
// ============================================================

/**
 * Edge 스타일 Create (static, 캐싱 Apply)
 */
export const getEdgeStyles = (): EdgeStyles => ({
  linear: {
    stroke: getCSSVariable('--edge-linear', FALLBACK_COLORS.edgeLinear) + '99',
    strokeWidth: 2,
  },
  conditional: {
    stroke: getCSSVariable('--edge-conditional', FALLBACK_COLORS.edgeConditional),
    strokeDasharray: '6,4',
    strokeWidth: 2,
  },
  conditional_default: {
    stroke: getCSSVariable('--color-red', FALLBACK_COLORS.colorRed),
    strokeDasharray: '4,3',
    strokeWidth: 2,
  },
  parallel: {
    stroke: getCSSVariable('--edge-parallel', FALLBACK_COLORS.edgeParallel),
    strokeWidth: 2,
  },
  selective: {
    stroke: getCSSVariable('--edge-selective', FALLBACK_COLORS.edgeSelective),
    strokeDasharray: '8,4',
    strokeWidth: 2,
  },
  cyclic: {
    stroke: getCSSVariable('--edge-cyclic', FALLBACK_COLORS.edgeCyclic),
    strokeDasharray: '3,3',
    strokeWidth: 2,
  },
  await: {
    stroke: getCSSVariable('--edge-await', FALLBACK_COLORS.edgeAwait),
    strokeDasharray: '6,4',
    strokeWidth: 2,
  },
  error: {
    stroke: getCSSVariable('--color-red', FALLBACK_COLORS.colorRed),
    strokeWidth: 2,
  },
  labelBg: getCSSVariable('--color-mantle', FALLBACK_COLORS.panelBg) + 'F2',
  labelStyle: {
    fontWeight: 500,
    fontSize: 10,
    fill: getCSSVariable('--color-subtext-1', FALLBACK_COLORS.textSecondary),
  },
})

/**
 * Node 팔레트 Create (static, 캐싱 Apply)
 */
export const getNodePalette = (): NodePalette => ({
  llm: getCSSVariable('--node-llm', FALLBACK_COLORS.nodeLlm),
  tool: getCSSVariable('--node-tool', FALLBACK_COLORS.nodeTool),
  processor: getCSSVariable('--node-processor', FALLBACK_COLORS.nodeProcessor),
  script: getCSSVariable('--color-matrix-green', FALLBACK_COLORS.matrixGreen),
  hitl: getCSSVariable('--color-alert-amber', FALLBACK_COLORS.alertAmber),
  merge: getCSSVariable('--color-electric-cyan', FALLBACK_COLORS.electricCyan),
  api: getCSSVariable('--color-network-blue', FALLBACK_COLORS.networkBlue),
  subgraph: getCSSVariable('--color-royal-gold', FALLBACK_COLORS.royalGold),
})
