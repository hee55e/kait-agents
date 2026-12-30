/**
 * Precomputed paint styles for the corpus graph canvas.
 *
 * The paint loop runs once per node and once per link, every frame. Anything it
 * computes is multiplied by ~1200 at the scale this view targets, so all color
 * math is hoisted here and resolved to alpha ramps (see `corpusGraphColor`).
 * `nodeStyle()` / `edgeRamp()` are O(1) map lookups and allocate nothing.
 *
 * Build one kit per palette (i.e. per theme change) and keep it in a ref.
 */

import type { CorpusContextProjection } from '../../../api/conversationCorpus.contract'
import { createAlphaRamp, type AlphaRamp } from './corpusGraphColor'
import {
  PROJECTION_TIERS,
  type CorpusGraphPalette,
  type ProjectionTier,
} from './corpusGraphPalette'

export interface NodePaintStyle {
  /** Opaque body fill, already quieted for the projection tier. */
  fill: string
  /** Rim color ramp for the node body. */
  strokeRamp: AlphaRamp
  /** Type glyph ink. */
  inkRamp: AlphaRamp
  tier: ProjectionTier
}

export interface CorpusGraphPaintKit {
  palette: CorpusGraphPalette
  highlightRamp: AlphaRamp
  accentRamp: AlphaRamp
  borderRamp: AlphaRamp
  labelBgRamp: AlphaRamp
  signalRamp: AlphaRamp
  quietEdgeRamp: AlphaRamp
  nodeStyle: (projection: CorpusContextProjection) => NodePaintStyle
  edgeRamp: (relationType: string) => AlphaRamp
}

const PROJECTIONS: readonly CorpusContextProjection[] = ['content', 'index', 'none']
export const buildCorpusGraphPaintKit = (palette: CorpusGraphPalette): CorpusGraphPaintKit => {
  const nodeStyles = {} as Record<CorpusContextProjection, NodePaintStyle>
  for (const projection of PROJECTIONS) {
    nodeStyles[projection] = {
      fill: palette.projectionFill[projection],
      strokeRamp: createAlphaRamp(palette.projectionTone[projection]),
      inkRamp: createAlphaRamp(palette.projectionInk[projection]),
      tier: PROJECTION_TIERS[projection],
    }
  }

  const edgeRamps = new Map<string, AlphaRamp>()
  for (const relationType of Object.keys(palette.edge)) {
    edgeRamps.set(relationType, createAlphaRamp(palette.edge[relationType]))
  }
  const defaultEdgeRamp = edgeRamps.get('default') as AlphaRamp

  return {
    palette,
    highlightRamp: createAlphaRamp(palette.highlight),
    accentRamp: createAlphaRamp(palette.accent),
    borderRamp: createAlphaRamp(palette.border),
    labelBgRamp: createAlphaRamp(palette.labelBg),
    signalRamp: createAlphaRamp(palette.signal),
    quietEdgeRamp: createAlphaRamp(palette.quietEdge),
    nodeStyle: (projection) => nodeStyles[projection],
    edgeRamp: (relationType) => edgeRamps.get(relationType) || defaultEdgeRamp,
  }
}
