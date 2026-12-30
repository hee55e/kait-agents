import type { CSSProperties } from 'react'

export const CORPUS_COMPACT_MEDIA_QUERY = '(max-width: 1023px)'

export type CorpusCompactPane = 'tree' | 'editor'

export const CORPUS_CARD_VISIBILITY_STYLE: CSSProperties = {
  contentVisibility: 'auto',
  contain: 'layout paint style',
  containIntrinsicSize: 'auto 180px',
}

export const CORPUS_TREE_PANE_MIN_WIDTH = 224
export const CORPUS_TREE_PANE_DEFAULT_WIDTH = 280
export const CORPUS_TREE_PANE_MAX_WIDTH = 420

export const CORPUS_GRAPH_PANE_MIN_WIDTH = 264
export const CORPUS_GRAPH_PANE_DEFAULT_WIDTH = 320
export const CORPUS_GRAPH_PANE_MAX_WIDTH = 480

export function clampCorpusPaneWidth(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value))
}
