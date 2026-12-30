import { memo, useMemo, useEffect, useState, useCallback, type CSSProperties, type MouseEvent } from 'react'
import { Handle, Position } from '@xyflow/react'
import clsx from 'clsx'
import apiClient from '../../api/client'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'

/** Handle definition from schema */
interface HandleDef {
  id: string
  position: string
  label?: string
}

/** Handle mode config */
interface HandleModeConfig {
  mode: 'fixed' | 'dynamic'
  handles?: HandleDef[]
  position?: string
  count_source?: string
  default_count?: number
  min?: number
  max?: number
  extra_handles?: HandleDef[]
}

/** Handle schema */
interface HandleSchema {
  inputs?: HandleModeConfig
  outputs?: HandleModeConfig
}

/** Computed handle */
interface ComputedHandle {
  id?: string
  type: 'source' | 'target'
  position: Position
  style?: CSSProperties
  label?: string
}

/** SchemaBasedHandles props */
export interface SchemaBasedHandlesProps {
  nodeId: string
  nodeType: string
  config?: Record<string, unknown>
  handleClassName?: string
  fallbackSchema?: HandleSchema | null
}

/**
 * 노드 스키마 캐시 (모듈 레벨)
 * API call을 최소화하기 위한 인메모리 캐시
 */
const schemaCache: Partial<Record<string, HandleSchema | null>> = {}
const schemaPending: Partial<Record<string, Promise<HandleSchema | null>>> = {}

/**
 * 노드 타입의 handle_schema를 가져오는 헬퍼
 */
async function fetchHandleSchema(nodeType: string): Promise<HandleSchema | null> {
  if (schemaCache[nodeType]) {
    return schemaCache[nodeType]
  }

  if (schemaPending[nodeType]) {
    return schemaPending[nodeType]
  }

  schemaPending[nodeType] = apiClient.getNodeSchema(nodeType)
    .then((schema) => {
      const typedSchema = schema as { handle_schema?: HandleSchema } | null
      schemaCache[nodeType] = typedSchema?.handle_schema || null
      delete schemaPending[nodeType]
      return schemaCache[nodeType]
    })
    .catch((err: Error) => {
      console.warn(`Failed to fetch schema for ${nodeType}:`, err)
      delete schemaPending[nodeType]
      return null
    })

  return schemaPending[nodeType]
}

/**
 * Position 문자열을 ReactFlow Position enum으로 변환
 */
const positionMap: Record<string, Position> = {
  top: Position.Top,
  bottom: Position.Bottom,
  left: Position.Left,
  right: Position.Right,
}

/**
 * 동적 핸들 위치 계산 (Merge 노드 등)
 */
function calculateDynamicPositions(count: number, min = 20, max = 80): number[] {
  if (count <= 1) return [50]
  const step = (max - min) / (count - 1)
  return Array.from({ length: count }, (_, i) => min + step * i)
}

/**
 * config에서 동적 핸들 개수 계산
 * count_source: "config.branch_names.length || config.branch_count"
 */
function evaluateCountSource(countSource: string | undefined, config: Record<string, unknown> | undefined, defaultCount = 2): number {
  if (!countSource || !config) return defaultCount

  try {
    // 간단한 파싱: "config.branch_names.length || config.branch_count"
    const parts = countSource.split('||').map((p) => p.trim())

    for (const part of parts) {
      if (part.startsWith('config.')) {
        const path = part.replace('config.', '').split('.')
        let value: unknown = config

        for (const key of path) {
          if (value == null) break
          value = (value as Record<string, unknown>)[key]
        }

        if (typeof value === 'number' && value > 0) return value
        if (Array.isArray(value) && value.length > 0) return value.length
      }
    }
  } catch (e) {
    console.warn('Failed to evaluate count_source:', e)
  }

  return defaultCount
}

/**
 * SchemaBasedHandles - 백엔드 스키마 기반 핸들 렌더링
 */
function SchemaBasedHandles({ nodeId, nodeType, config = {}, handleClassName = '', fallbackSchema = null }: SchemaBasedHandlesProps) {
  const [handleSchema, setHandleSchema] = useState<HandleSchema | null>(fallbackSchema)

  // 연결 모드 상태
  // 연결 모드 상태
  const connectionMode = useGraphStoreContext((state) => state.connectionMode)
  const startConnectionMode = useGraphStoreContext((state) => state.startConnectionMode)
  const selectConnectionTarget = useGraphStoreContext((state) => state.selectConnectionTarget)

  useEffect(() => {
    let cancelled = false

    fetchHandleSchema(nodeType).then((schema) => {
      if (!cancelled && schema) {
        setHandleSchema(schema)
      }
    })

    return () => { cancelled = true }
  }, [nodeType])

  // 기본 스키마 (스키마 없을 때 폴백)
  const defaultSchema = useMemo((): HandleSchema => fallbackSchema || {
    inputs: {
      mode: 'fixed',
      handles: [
        { id: 'default', position: 'top' },
        { id: 'left', position: 'left' },
      ],
    },
    outputs: {
      mode: 'fixed',
      handles: [
        { id: 'default', position: 'bottom' },
        { id: 'right', position: 'right' },
      ],
    },
  }, [fallbackSchema])

  const schema = handleSchema || defaultSchema

  // 핸들 렌더링
  const handles = useMemo((): ComputedHandle[] => {
    const result: ComputedHandle[] = []

    // Input 핸들
    if (schema.inputs) {
      const { mode, handles: fixedHandles, position, count_source, default_count, min, max, extra_handles } = schema.inputs

      if (mode === 'dynamic') {
        // 동적 핸들 (Merge 노드 등)
        const count = evaluateCountSource(count_source, config, default_count || 2)
        const actualCount = Math.max(min || 2, Math.min(max || 10, count))
        const positions = calculateDynamicPositions(actualCount)

        positions.forEach((percent, idx) => {
          result.push({
            id: `input-${idx + 1}`,
            type: 'target',
            position: positionMap[position || 'left'] || Position.Left,
            style: { top: `${percent}%` },
          })
        })

        // Add 고정 핸들 (예: top)
        if (extra_handles) {
          extra_handles.forEach((h) => {
            result.push({
              id: h.id,
              type: 'target',
              position: positionMap[h.position] || Position.Top,
            })
          })
        }
      } else {
        // 고정 핸들
        fixedHandles?.forEach((h) => {
          result.push({
            id: h.id === 'default' ? undefined : h.id,
            type: 'target',
            position: positionMap[h.position] || Position.Top,
            label: h.label,
          })
        })
      }
    }

    // 출력 핸들
    if (schema.outputs) {
      const { mode, handles: fixedHandles, position, count_source, default_count, min, max } = schema.outputs

      if (mode === 'dynamic') {
        const count = evaluateCountSource(count_source, config, default_count || 2)
        const actualCount = Math.max(min || 1, Math.min(max || 10, count))
        const positions = calculateDynamicPositions(actualCount)

        positions.forEach((percent, idx) => {
          result.push({
            id: `output-${idx + 1}`,
            type: 'source',
            position: positionMap[position || 'right'] || Position.Right,
            style: { top: `${percent}%` },
          })
        })
      } else {
        fixedHandles?.forEach((h) => {
          result.push({
            id: h.id === 'default' ? undefined : h.id,
            type: 'source',
            position: positionMap[h.position] || Position.Bottom,
            label: h.label,
          })
        })
      }
    }

    return result
  }, [schema, config])

  // Source 핸들 클릭 → 연결 모드 시작
  const handleSourceClick = useCallback((e: MouseEvent<HTMLDivElement>, handleId?: string) => {
    e.stopPropagation()
    e.preventDefault()

    // 이미 연결 모드면 무시
    if (connectionMode.active || !handleId) return

    const rect = e.currentTarget.getBoundingClientRect()
    const position = {
      x: rect.left + rect.width / 2,
      y: rect.bottom,
      top: rect.top,
    }

    startConnectionMode(nodeId, handleId, position)
  }, [nodeId, connectionMode.active, startConnectionMode])

  // Target 핸들 클릭 → 타겟 Select (연결 모드일 때만)
  const handleTargetClick = useCallback((e: MouseEvent<HTMLDivElement>) => {
    e.stopPropagation()
    e.preventDefault()

    // 연결 모드이고 엣지 타입이 Select된 경우에만
    if (!connectionMode.active || !connectionMode.edgeType) return

    selectConnectionTarget(nodeId)
  }, [nodeId, connectionMode.active, connectionMode.edgeType, selectConnectionTarget])

  // 연결 모드 상태에 따른 스타일 결정
  const isInConnectionMode = connectionMode.active && connectionMode.edgeType
  const isSourceNode = connectionMode.sourceNodeId === nodeId
  const isSelectedTarget = connectionMode.selectedTargets.includes(nodeId)
  const isValidTarget = isInConnectionMode && !isSourceNode

  return (
    <>
      {handles.map((handle, idx) => {
        const isSource = handle.type === 'source'
        const handleKey = handle.id || `${handle.type}-${handle.position}-${idx}`

        // 연결 모드 상태에 따른 클래스
        const connectionModeClass = clsx({
          'connection-mode-source': isSource && isSourceNode,
          'connection-mode-target': !isSource && isValidTarget,
          'connection-mode-selected': isSelectedTarget,
        })

        return (
          <Handle
            key={handleKey}
            type={handle.type}
            position={handle.position}
            id={handle.id}
            className={clsx(handleClassName, connectionModeClass)}
            style={handle.style}
            title={handle.label}
            onClick={isSource ? (e) => handleSourceClick(e, handle.id) : handleTargetClick}
          />
        )
      })}
    </>
  )
}

export default memo(SchemaBasedHandles)

/**
 * 프리로드 함수 - 앱 Reset 시 모든 스키마 미리 로드
 */
export async function preloadNodeSchemas(): Promise<void> {
  const nodeTypes = [
    'llm_node', 'tool_node', 'processor', 'script_node',
    'hitl_node', 'merge_node', 'api_node', 'subgraph_node'
  ]

  await Promise.all(nodeTypes.map(fetchHandleSchema))
}
