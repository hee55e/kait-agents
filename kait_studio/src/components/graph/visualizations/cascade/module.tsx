/**
 * Cascade Visualization Module
 *
 * Canvas는 React.lazy로만 로드한다 — Cascade 모드를 켜기 전에는
 * 캔버스 코드/CSS 어느 것도 다운로드·실행되지 않는다 (갤러리 spiral과 동일 계약).
 */
import { Suspense, lazy } from 'react'
import type { VisualizationModule, VisualizationCanvasProps } from '../types'

const LazyCascadeCanvas = lazy(() => import('./CascadeCanvas'))

function CascadeCanvasBoundary(props: VisualizationCanvasProps) {
  return (
    <Suspense fallback={<div className={props.className} aria-hidden="true" />}>
      <LazyCascadeCanvas {...props} />
    </Suspense>
  )
}

export const cascadeModule: VisualizationModule = {
  meta: {
    id: 'cascade',
    displayName: 'Cascade',
    description: 'Topological strata view: execution waves, parallel width, and the critical path',
    icon: 'layers',
    supportsEditing: false,
    minNodes: 1,
    supportedNodeTypes: [],
    supportedEdgeTypes: [],
  },
  Canvas: CascadeCanvasBoundary,
  nodeTypes: {},
  edgeTypes: {},
  // Cascade는 store 데이터를 직접 읽어 자체 레이아웃을 계산하므로 변환은 항등.
  transformNode: (node) => node,
  transformEdge: (edge) => edge,
}
