/**
 * CascadeCanvas — 실행 그래프를 위상 계층(topological strata)으로 보는 뷰.
 *
 * 아래(가까움) = 첫 실행 파도, 위로 갈수록 다음 파도가 원근으로 물러난다.
 * 임계 경로는 빛나는 등뼈로 흐르고, 사이클 엣지는 오른쪽으로 부풀어
 * 이전 파도로 되돌아가는 리턴 아치로 그려진다.
 *
 * lazy chunk 전용: 이 파일(+cascade.css)은 Cascade 모드를 켜기 전에는 로드되지 않는다.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { shallow } from 'zustand/shallow'
import type { Node, Edge } from '@xyflow/react'

import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import { useTranslation } from '@/locales'
import type { VisualizationCanvasProps } from '../types'
import { normalizeEdgeType, normalizeNodeType } from '../types'
import { expandEdges, type EdgeData } from '../utils/expandEdges'
import {
  buildCascadeLayout,
  collectCascadeUpstream,
  type CascadeLayout,
} from './cascadeLayout'
import './cascade.css'

const CHIP_WIDTH = 148
const CHIP_HEIGHT = 40
const SCROLL_WHEEL_FACTOR = 0.0032
const SCROLL_DRAG_FACTOR = 0.011
const MIN_VISIBLE_OPACITY = 0.05

const NODE_KIND_ACCENTS: Record<string, string> = {
  llm: '#7F77DD',
  processor: '#1D9E75',
  tool: '#EF9F27',
  api: '#378ADD',
  script: '#639922',
  merge: '#D4537E',
  hitl: '#D85A30',
  input: '#378ADD',
  output: '#639922',
  subgraph: '#888780',
}

interface ChipPlacement {
  x: number
  y: number
  scale: number
  opacity: number
}

function resolveNodeAccent(kind: string): string {
  return NODE_KIND_ACCENTS[kind] ?? '#888780'
}

function GraphStoreCascadeData(): { layout: CascadeLayout } {
  const { nodes, edges } = useGraphStoreContext((state) => ({
    nodes: state.nodes as Node[],
    edges: state.edges as Edge<EdgeData>[],
  }), shallow)

  const layout = useMemo(() => {
    const nodeInputs = nodes
      .filter((node) => normalizeNodeType((node.data as Record<string, unknown> | undefined)?.nodeType as string || node.type) !== 'note')
      .map((node) => {
        const data = (node.data ?? {}) as Record<string, unknown>
        return {
          id: node.id,
          label: String(data.label || data.name || node.id),
          kind: normalizeNodeType((data.nodeType as string) || node.type),
        }
      })
    const edgeInputs = expandEdges(edges, { stripHandles: true }).map((edge) => {
      const data = (edge.data ?? {}) as EdgeData
      return {
        id: edge.id,
        source: edge.source,
        target: edge.target,
        kind: normalizeEdgeType((data.edgeType as string) || (data.type as string) || edge.type),
      }
    })
    return buildCascadeLayout(nodeInputs, edgeInputs)
  }, [nodes, edges])

  return { layout }
}

function CascadeCanvas({ className, isActive = true, onNodeClick }: VisualizationCanvasProps) {
  const { t } = useTranslation()
  const { layout } = GraphStoreCascadeData()
  const rootRef = useRef<HTMLDivElement | null>(null)
  const [viewport, setViewport] = useState({ width: 960, height: 640 })
  const [scroll, setScroll] = useState(0)
  const [selectedId, setSelectedId] = useState<string | null>(null)

  const pendingScrollRef = useRef(0)
  const scrollRafRef = useRef<number | null>(null)
  const draggingRef = useRef(false)
  const dragMovedRef = useRef(0)
  const lastPointerYRef = useRef(0)

  const maxScroll = Math.max(0, layout.stats.layerCount - 1)

  const queueScrollDelta = useCallback((delta: number) => {
    pendingScrollRef.current += delta
    if (scrollRafRef.current !== null) return
    scrollRafRef.current = requestAnimationFrame(() => {
      scrollRafRef.current = null
      const pending = pendingScrollRef.current
      pendingScrollRef.current = 0
      setScroll((prev) => Math.min(maxScroll, Math.max(-0.4, prev + pending)))
    })
  }, [maxScroll])

  useEffect(() => () => {
    if (scrollRafRef.current !== null) cancelAnimationFrame(scrollRafRef.current)
  }, [])

  useLayoutEffect(() => {
    const root = rootRef.current
    if (!root) return
    const measure = () => {
      setViewport({ width: root.clientWidth || 960, height: root.clientHeight || 640 })
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(root)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const root = rootRef.current
    if (!root) return
    // React의 wheel 리스너는 passive라 preventDefault가 불가 — 수동 등록.
    const onWheel = (event: WheelEvent) => {
      event.preventDefault()
      queueScrollDelta(event.deltaY * SCROLL_WHEEL_FACTOR)
    }
    root.addEventListener('wheel', onWheel, { passive: false })
    return () => root.removeEventListener('wheel', onWheel)
  }, [queueScrollDelta])

  const onPointerDown = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 && event.pointerType === 'mouse') return
    draggingRef.current = true
    dragMovedRef.current = 0
    lastPointerYRef.current = event.clientY
  }, [])

  const onPointerMove = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    if (!draggingRef.current) return
    const dy = event.clientY - lastPointerYRef.current
    lastPointerYRef.current = event.clientY
    dragMovedRef.current += Math.abs(dy)
    queueScrollDelta(dy * SCROLL_DRAG_FACTOR)
  }, [queueScrollDelta])

  const endDrag = useCallback(() => {
    draggingRef.current = false
  }, [])

  const handleChipClick = useCallback((nodeId: string) => {
    if (dragMovedRef.current > 6) return
    setSelectedId((prev) => (prev === nodeId ? null : nodeId))
    onNodeClick?.(nodeId)
  }, [onNodeClick])

  const clearSelection = useCallback(() => {
    if (dragMovedRef.current > 6) return
    setSelectedId(null)
  }, [])

  const upstreamSet = useMemo(() => {
    if (!selectedId) return null
    return collectCascadeUpstream(selectedId, layout.edges)
  }, [layout.edges, selectedId])

  // ---------------------------------------------------------------------------
  // 배치 계산 — 파도 L의 깊이 t = L - scroll
  // ---------------------------------------------------------------------------
  const placements = useMemo(() => {
    const { width, height } = viewport
    const centerX = width / 2
    const focusY = height * 0.74
    const rowGap = Math.max(92, Math.min(150, height * 0.18))
    const map = new Map<string, ChipPlacement>()

    layout.layers.forEach((layer, layerIndex) => {
      const t = layerIndex - scroll
      const scale = t >= 0 ? 1 / (1 + t * 0.22) : Math.max(0.4, 1 + t * 0.2)
      const opacity = t < 0
        ? Math.max(0, 1 + t * 1.6)
        : Math.max(0.22, 1 - t * 0.13)
      const y = focusY - t * rowGap
      const chipGap = Math.min(CHIP_WIDTH + 26, Math.max(96, (width - 48) / Math.max(1, layer.length)))
      layer.forEach((nodeId, index) => {
        const xOffset = (index - (layer.length - 1) / 2) * chipGap
        map.set(nodeId, { x: centerX + xOffset * scale, y, scale, opacity })
      })
    })
    return map
  }, [layout.layers, scroll, viewport])

  const nodeById = useMemo(() => {
    const map = new Map<string, CascadeLayout['nodes'][number]>()
    for (const node of layout.nodes) map.set(node.id, node)
    return map
  }, [layout.nodes])

  // 깊은 파도 → 앞 파도 순서로 렌더해서 앞줄이 항상 위에 그려진다.
  const renderNodes = useMemo(() => (
    [...layout.nodes].sort((a, b) => b.layer - a.layer)
  ), [layout.nodes])

  if (layout.stats.nodeCount === 0) {
    return (
      <div ref={rootRef} className={`cascade-root ${className ?? ''}`}>
        <div className="cascade-empty">{t('graph.cascade.empty')}</div>
      </div>
    )
  }

  return (
    <div
      ref={rootRef}
      className={`cascade-root ${isActive ? '' : 'is-inactive'} ${className ?? ''}`}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={endDrag}
      onPointerCancel={endDrag}
      onPointerLeave={endDrag}
      onClick={clearSelection}
      role="group"
      aria-label={t('graph.cascade.aria')}
    >
      <div className="cascade-floor" aria-hidden="true" />

      <svg className="cascade-wires" width={viewport.width} height={viewport.height} aria-hidden="true">
        {layout.edges.map((edge) => {
          const sourcePlacement = placements.get(edge.source)
          const targetPlacement = placements.get(edge.target)
          if (!sourcePlacement || !targetPlacement) return null
          const strength = Math.min(sourcePlacement.opacity, targetPlacement.opacity)
          if (strength < MIN_VISIBLE_OPACITY) return null

          const dimmed = upstreamSet
            ? !(upstreamSet.has(edge.source) && upstreamSet.has(edge.target))
            : false

          if (edge.isBack) {
            const sx = sourcePlacement.x + (CHIP_WIDTH / 2) * sourcePlacement.scale
            const sy = sourcePlacement.y - (CHIP_HEIGHT / 2) * sourcePlacement.scale
            const tx = targetPlacement.x + (CHIP_WIDTH / 2) * targetPlacement.scale
            const ty = targetPlacement.y - (CHIP_HEIGHT / 2) * targetPlacement.scale
            const bulge = 70 + Math.abs(sy - ty) * 0.35
            return (
              <path
                key={edge.id}
                className={`cascade-wire is-back${dimmed ? ' is-dimmed' : ''}`}
                d={`M ${sx} ${sy} C ${sx + bulge} ${sy}, ${tx + bulge} ${ty}, ${tx} ${ty}`}
                style={{ opacity: strength * (dimmed ? 0.25 : 0.9) }}
              />
            )
          }

          const sx = sourcePlacement.x
          const sy = sourcePlacement.y - CHIP_HEIGHT * sourcePlacement.scale
          const tx = targetPlacement.x
          const ty = targetPlacement.y
          const midY = (sy + ty) / 2
          return (
            <path
              key={edge.id}
              className={`cascade-wire${edge.onCriticalPath ? ' is-critical' : ''}${dimmed ? ' is-dimmed' : ''}`}
              d={`M ${sx} ${sy} C ${sx} ${midY}, ${tx} ${midY}, ${tx} ${ty}`}
              style={{ opacity: strength * (dimmed ? 0.2 : edge.onCriticalPath ? 1 : 0.65) }}
            />
          )
        })}
      </svg>

      {layout.layers.map((layer, layerIndex) => {
        const firstId = layer[0]
        const placement = firstId ? placements.get(firstId) : undefined
        if (!placement || placement.opacity < MIN_VISIBLE_OPACITY) return null
        return (
          <span
            key={`wave-${layerIndex}`}
            className="cascade-wave-label"
            style={{ top: placement.y, opacity: placement.opacity * 0.8, transform: `translateY(-50%) scale(${placement.scale})` }}
          >
            W{layerIndex}
          </span>
        )
      })}

      {renderNodes.map((node) => {
        const placement = placements.get(node.id)
        if (!placement || placement.opacity < MIN_VISIBLE_OPACITY) return null
        const dimmed = upstreamSet ? !upstreamSet.has(node.id) : false
        return (
          <button
            key={node.id}
            type="button"
            className={`cascade-chip${node.onCriticalPath ? ' is-critical' : ''}${dimmed ? ' is-dimmed' : ''}${selectedId === node.id ? ' is-selected' : ''}`}
            style={{
              left: placement.x,
              top: placement.y,
              opacity: dimmed ? placement.opacity * 0.35 : placement.opacity,
              transform: `translate(-50%, -100%) scale(${placement.scale})`,
              ['--cascade-node-accent' as string]: resolveNodeAccent(node.kind),
            }}
            title={t(node.onCriticalPath ? 'graph.cascade.chipTitleCritical' : 'graph.cascade.chipTitle', { label: node.label, layer: node.layer })}
            onClick={(event) => {
              event.stopPropagation()
              handleChipClick(node.id)
            }}
          >
            <span className="cascade-chip-dot" aria-hidden="true" />
            <span className="cascade-chip-label">{node.label}</span>
          </button>
        )
      })}

      <div className="cascade-hud" aria-label={t('graph.cascade.hudAria')}>
        <span className="cascade-hud-stat">{t('graph.cascade.waves')} <b>{layout.stats.layerCount}</b></span>
        <span className="cascade-hud-stat">{t('graph.cascade.maxParallel')} <b>{layout.stats.maxParallelWidth}</b></span>
        <span className="cascade-hud-stat is-critical">{t('graph.cascade.criticalPath')} <b>{layout.stats.criticalPathLength}</b></span>
        {layout.stats.backEdgeCount > 0 && (
          <span className="cascade-hud-stat is-back">{t('graph.cascade.cycles')} <b>{layout.stats.backEdgeCount}</b></span>
        )}
      </div>
      <div className="cascade-hint">{t('graph.cascade.hint')}</div>
    </div>
  )
}

export default CascadeCanvas
