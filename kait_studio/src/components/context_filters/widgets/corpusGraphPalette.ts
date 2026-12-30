/**
 * Palette + encoding rules for the corpus graph.
 *
 * Projection owns hue and surface treatment (solid, tinted outline, dashed
 * outline). Silhouette belongs to document type; size belongs to connectivity.
 * The same projection styles are used on the canvas and in the status key.
 *
 * Every string leaving this module is already normalized to `rgba()` — see
 * `corpusGraphColor.toCanvasColor` for why that matters in the paint loop.
 */

import type { CorpusContextProjection } from '../../../api/conversationCorpus.contract'
import { getContrastRatio, mixColor, readCSSVar, toCanvasColor, withAlpha } from './corpusGraphColor'

export const FALLBACK_COLORS = {
  background: '#0F1218',
  border: '#2D3748',
  label: '#CBD5E0',
  muted: '#64748b',
  highlight: '#E2E8F0',
  purple: '#8b5cf6',
  green: '#22c55e',
  amber: '#f59e0b',
  red: '#ef4444',
  slate: '#64748b',
} as const

export interface ProjectionTier {
  treatment: 'solid' | 'tinted' | 'dashed'
  fillQuiet: number
}

export const PROJECTION_TIERS: Record<CorpusContextProjection, ProjectionTier> = {
  content: { treatment: 'solid', fillQuiet: 0 },
  index: { treatment: 'tinted', fillQuiet: 0.86 },
  none: { treatment: 'dashed', fillQuiet: 1 },
}

export interface CorpusGraphPalette {
  themeMode: string
  canvas: string
  panel: string
  border: string
  grid: string
  labelBg: string
  highlight: string
  accent: string
  projectionFill: Record<CorpusContextProjection, string>
  projectionTone: Record<CorpusContextProjection, string>
  projectionInk: Record<CorpusContextProjection, string>
  /** Neutral ink for legend silhouettes: shape carries node type, not hue. */
  legendGlyph: string
  edge: Record<string, string>
  /** Neutral overview edge; relationship hue belongs to the focused neighborhood. */
  quietEdge: string
  /** Signal pulse traveling along a focused node's edges. */
  signal: string
}

export const getRootThemeMode = (): string => {
  if (typeof document === 'undefined') return 'dark'
  return document.documentElement.dataset.theme || 'dark'
}

/**
 * Theme identity for cache/rebuild purposes. The color style is part of it because
 * switching palette (e.g. `daylight` -> `amethyst-ash`) changes every token without
 * changing `data-theme`, and the graph has to follow.
 */
export const getThemeSignature = (): string => {
  if (typeof document === 'undefined') return 'dark|default'
  const root = document.documentElement
  return `${root.dataset.theme || 'dark'}|${root.getAttribute('data-color-style') || 'default'}`
}

const PROJECTIONS = ['content', 'index', 'none'] as const

const glyphInk = (background: string): string =>
  getContrastRatio('#FFFFFF', background) >= getContrastRatio('#10131C', background)
    ? '#FFFFFF' : '#10131C'

const contrastTone = (source: string, canvas: string, ink: string): string => {
  // Keep theme hue, but prevent very pale accents from disappearing in light mode
  // (or very dark ones in dark mode). Run once per palette, never per frame.
  for (let step = 0; step < 10; step += 1) {
    const tone = mixColor(source, ink, step / 10)
    if (getContrastRatio(tone, canvas) >= 3.5) return tone
  }
  return glyphInk(canvas)
}

export const buildCorpusGraphPalette = (themeMode?: string): CorpusGraphPalette => {
  const mode = themeMode || getRootThemeMode()
  const isLight = mode === 'light'

  const purple = readCSSVar('--color-purple', FALLBACK_COLORS.purple)
  const green = readCSSVar('--color-green', FALLBACK_COLORS.green)
  const amber = readCSSVar('--color-amber', FALLBACK_COLORS.amber)
  const red = readCSSVar('--color-red', FALLBACK_COLORS.red)
  const slate = readCSSVar('--color-slate-600', FALLBACK_COLORS.slate)
  const cyan = readCSSVar('--color-cyan', readCSSVar('--accent-primary', purple))
  const accentSource = readCSSVar('--accent-primary', purple)
  const bgPrimary = readCSSVar('--bg-primary', isLight ? '#FAFAFC' : FALLBACK_COLORS.background)
  const bgSecondary = readCSSVar('--bg-secondary', bgPrimary)
  const panelSource = readCSSVar('--bg-tertiary', bgSecondary)
  // `--border-default` is the token Tailwind's borderColor actually maps to;
  // `--color-border` is not defined anywhere and silently fell back to a dark
  // slate, which showed up as a dark hairline in light themes.
  const borderSource = readCSSVar('--border-default', readCSSVar('--color-surface-2', FALLBACK_COLORS.border))
  const textPrimary = readCSSVar('--text-primary', FALLBACK_COLORS.highlight)
  const textMuted = readCSSVar('--text-muted', FALLBACK_COLORS.muted)

  const canvas = isLight
    ? mixColor(mixColor(bgSecondary, bgPrimary, 0.42), '#FFFFFF', 0.62)
    : mixColor(bgSecondary, '#02030A', 0.28)

  const ink = isLight ? '#10131C' : '#F4F7FF'
  const accent = mixColor(accentSource, canvas, isLight ? 0.06 : 0.1)

  const projectionTone = {
    content: contrastTone(accentSource, canvas, ink),
    index: contrastTone(amber, canvas, ink),
    none: contrastTone(slate, canvas, ink),
  }
  const projectionFill = {} as CorpusGraphPalette['projectionFill']
  for (const projection of PROJECTIONS) {
    projectionFill[projection] = mixColor(projectionTone[projection], canvas, PROJECTION_TIERS[projection].fillQuiet)
  }

  const palette: CorpusGraphPalette = {
    themeMode: mode,
    canvas,
    panel: mixColor(panelSource, canvas, isLight ? 0.5 : 0.24),
    border: borderSource,
    grid: withAlpha(mixColor(borderSource, canvas, isLight ? 0.18 : 0.32), isLight ? 0.34 : 0.18),
    labelBg: mixColor(canvas, panelSource, isLight ? 0.28 : 0.46),
    highlight: textPrimary,
    accent,
    projectionFill,
    projectionTone,
    legendGlyph: mixColor(textMuted, ink, 0.2),
    projectionInk: {
      content: glyphInk(projectionFill.content),
      index: projectionTone.index,
      none: projectionTone.none,
    },
    edge: {
      part_of: mixColor(cyan, canvas, isLight ? 0.28 : 0.4),
      references: mixColor(purple, canvas, isLight ? 0.3 : 0.42),
      tagged_with: mixColor(mixColor(purple, red, 0.2), canvas, isLight ? 0.3 : 0.42),
      related_to: mixColor(green, canvas, isLight ? 0.3 : 0.42),
      contradicts: mixColor(red, canvas, isLight ? 0.26 : 0.36),
      requires: mixColor(amber, canvas, isLight ? 0.28 : 0.4),
      supports: mixColor(green, canvas, isLight ? 0.28 : 0.4),
      default: mixColor(slate, canvas, isLight ? 0.32 : 0.46),
    },
    quietEdge: mixColor(slate, canvas, isLight ? 0.2 : 0.34),
    signal: accent,
  }

  return normalizePaletteColors(palette)
}

/**
 * Guarantees no authored `oklch()` / `color-mix()` literal survives into the paint
 * loop. `mixColor` output is already `rgba()`, but raw `readCSSVar` passthroughs
 * (`highlight`, `border`) are not, and those are exactly the ones the label and
 * active-stroke paths touch on every frame.
 */
const normalizePaletteColors = (palette: CorpusGraphPalette): CorpusGraphPalette => {
  const fallback = FALLBACK_COLORS.slate
  const normalizeRecord = (record: Record<string, string>): Record<string, string> => {
    const next: Record<string, string> = {}
    for (const key of Object.keys(record)) next[key] = toCanvasColor(record[key], fallback)
    return next
  }

  return {
    ...palette,
    canvas: toCanvasColor(palette.canvas, FALLBACK_COLORS.background),
    panel: toCanvasColor(palette.panel, FALLBACK_COLORS.background),
    border: toCanvasColor(palette.border, FALLBACK_COLORS.border),
    grid: palette.grid,
    labelBg: toCanvasColor(palette.labelBg, FALLBACK_COLORS.background),
    highlight: toCanvasColor(palette.highlight, FALLBACK_COLORS.highlight),
    accent: toCanvasColor(palette.accent, FALLBACK_COLORS.purple),
    projectionFill: normalizeRecord(palette.projectionFill) as Record<CorpusContextProjection, string>,
    projectionTone: normalizeRecord(palette.projectionTone) as Record<CorpusContextProjection, string>,
    projectionInk: normalizeRecord(palette.projectionInk) as Record<CorpusContextProjection, string>,
    legendGlyph: toCanvasColor(palette.legendGlyph, FALLBACK_COLORS.muted),
    edge: normalizeRecord(palette.edge),
    quietEdge: toCanvasColor(palette.quietEdge, FALLBACK_COLORS.slate),
    signal: toCanvasColor(palette.signal, FALLBACK_COLORS.purple),
  }
}
