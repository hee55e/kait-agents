import { memo, useMemo, useState, useEffect } from 'react'
import { Position } from '@xyflow/react'
import { Globe, Zap, ExternalLink, Radio, AlertTriangle, Save } from 'lucide-react'
import clsx from 'clsx'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import apiClient from '../../../api/client'
import DynamicHandle from '../DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from '../common/NodeMetaMarks'
import type { ResponseSegments } from '../../../types/responseSegments'

/** HTTP method type */
type HTTPMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'

/** API config */
interface APIConfig {
  url?: string
  endpoint?: string
  method?: HTTPMethod
}

/** API processor node data */
interface APIProcessorData {
  label?: string
  isEntry?: boolean
  isTerminal?: boolean
  processorId?: string
  responseSegments?: ResponseSegments
}

/** Component props */
interface APIProcessorProps {
  data: APIProcessorData
  selected?: boolean
  id: string
}

/** Trigger type */
interface Trigger {
  config?: {
    start_node_id?: string
  }
}

/** Processor type */
interface Processor {
  processor_id: string
  name?: string
  config?: APIConfig
}

/** Store state slice */
interface StoreState {
  triggers: Trigger[]
  processors: Processor[]
  nodeStatuses: Record<string, string>
}

/** Load error type */
type LoadError = 'deleted' | 'error' | null

/** Method config */
interface MethodConfig {
  badge: string
  container: string
}

/**
 * APIProcessor - API 타입 프로세서 노드
 *
 * 디자인 컨셉: "Gateway" - 외부 서비스 연결 포털
 * - 지구본 + 연결선 비주얼
 * - HTTP Method 배지 (색상 코드)
 * - URL/도메인 표시
 * - "외부 연결" 느낌 강조
 */
function APIProcessor({ data, selected, id }: APIProcessorProps) {
  const { label, isEntry, isTerminal, processorId, responseSegments } = data
  const isPersisted = (responseSegments?.content ?? responseSegments?.persist ?? false) === true
  const triggers = useGraphStoreContext((state) => (state as any).triggers)
  const processors = useGraphStoreContext((state) => (state as any).processors)
  const nodeStatus = useGraphStoreContext((state) => (state as any).nodeStatuses[id])
  const statusClass = nodeStatus ? `node-status--${nodeStatus}` : null

  const [processorData, setProcessorData] = useState<Processor | null>(null)
  const [loadError, setLoadError] = useState<LoadError>(null)

  useEffect(() => {
    if (processorId) {
      setLoadError(null)
      const cached = processors.find((p: any) => p.processor_id === processorId)
      if (cached) {
        setProcessorData(cached)
      } else {
        apiClient
          .getProcessor(processorId)
          .then((data) => setProcessorData(data as Processor))
          .catch((error: { response?: { status?: number } }) => {
            console.error('[APIProcessor] Failed to load processor:', processorId, error)
            if (error.response?.status === 404) {
              setLoadError('deleted')
            } else {
              setLoadError('error')
            }
          })
      }
    }
  }, [processorId, processors])

  const nodeTriggers = useMemo(() => {
    return triggers.filter((t: any) => t.config?.start_node_id === id)
  }, [triggers, id])

  const config = processorData?.config || {}
  const url = config.url || config.endpoint || null
  const method: HTTPMethod = config.method || 'GET'

  // URL에서 도메인 추출
  const domain = useMemo((): string | null => {
    if (!url) return null
    try {
      const urlObj = new URL(url)
      return urlObj.hostname
    } catch {
      return url.length > 25 ? url.slice(0, 25) + '...' : url
    }
  }, [url])

  const displayName = processorData?.name || label || 'API Unit'

  // Method별 스타일 클래스
  const methodConfig: Record<HTTPMethod, MethodConfig> = {
    GET: { badge: 'proc-api-method--get', container: 'proc-api--get' },
    POST: { badge: 'proc-api-method--post', container: 'proc-api--post' },
    PUT: { badge: 'proc-api-method--put', container: 'proc-api--put' },
    PATCH: { badge: 'proc-api-method--patch', container: 'proc-api--patch' },
    DELETE: { badge: 'proc-api-method--delete', container: 'proc-api--delete' },
  }
  const currentMethod = methodConfig[method] || methodConfig.GET

  // Delete된 프로세서 상태 표시
  if (loadError === 'deleted') {
    return (
      <div
        className={clsx('proc-api proc-api--error', selected && 'proc-api--selected', statusClass)}
        title="This processor was deleted. Delete this node or replace it with another processor."
      >
        <DynamicHandle type="target" position={Position.Top} nodeId={id} className="proc-api-handle" />
        <DynamicHandle type="target" position={Position.Left} id="left" nodeId={id} className="proc-api-handle" />
        <div className="proc-api-header text-status-error">
          <AlertTriangle size={12} />
          <span>DELETED</span>
        </div>
        <div className="proc-api-gateway">
          <div className="proc-api-globe opacity-40">
            <Globe size={28} />
          </div>
        </div>
        <div className="proc-api-name text-status-error">
          {label || 'Deleted Processor'}
        </div>
        <div className="proc-api-endpoint">
          <span className="text-ide-muted text-3xs">Processor Deleted</span>
        </div>
        <DynamicHandle type="source" position={Position.Bottom} nodeId={id} className="proc-api-handle" />
        <DynamicHandle type="source" position={Position.Right} id="right" nodeId={id} className="proc-api-handle" />
      </div>
    )
  }

  return (
    <div
      className={clsx(
        'proc-api',
        currentMethod.container,
        selected && 'proc-api--selected',
        statusClass
      )}
    >
      <NodeEntryMark isEntry={isEntry} />

      {/* Input 핸들 - Top/Left */}
      <DynamicHandle type="target" position={Position.Top} nodeId={id} className="proc-api-handle" />
      <DynamicHandle type="target" position={Position.Left} id="left" nodeId={id} className="proc-api-handle" />

      {/* 상단 배지들 */}
      <div className="proc-api-badges">
        {nodeTriggers.length > 0 && (
          <span className="proc-badge proc-badge--trigger">
            <Zap size={10} />
            {nodeTriggers.length}
          </span>
        )}
      </div>

      {/* 헤더 */}
      <div className="proc-api-header">
        <Radio size={12} />
        <span>API PROCESSOR</span>
      </div>

      {/* 게이트웨이 비주얼 */}
      <div className="proc-api-gateway">
        {/* 왼쪽 연결선 */}
        <div className="proc-api-line proc-api-line--left" />

        {/* 중앙 지구본 */}
        <div className="proc-api-globe">
          <Globe size={28} />
          <ExternalLink size={12} className="proc-api-external" />
        </div>

        {/* 오른쪽 연결선 */}
        <div className="proc-api-line proc-api-line--right" />
      </div>

      {/* Method 배지 */}
      <div className={clsx('proc-api-method', currentMethod.badge)}>
        {method}
      </div>

      {/* 이름 */}
      <div className="proc-api-name">{displayName}</div>

      {/* Domain/URL */}
      {domain && (
        <div className="proc-api-endpoint">
          <Globe size={10} />
          <span>{domain}</span>
        </div>
      )}

      {/* Session Save + Output Mode 푸터 */}
      <div className="proc-api-footer">
        <span
          className={clsx('proc-api-persist', isPersisted && 'active')}
          title={isPersisted ? 'Saved to Session History' : 'Not Saved to Session'}
        >
          <Save size={10} />
        </span>
        <NodeOutputModeBadge
          isTerminal={isTerminal}
          showLabel={false}
          className={clsx('proc-api-output-mode', isTerminal ? 'terminal' : 'ipc')}
          iconSize={10}
        />
      </div>

      {/* 출력 핸들 - Bottom/Right */}
      <DynamicHandle type="source" position={Position.Bottom} nodeId={id} className="proc-api-handle" />
      <DynamicHandle type="source" position={Position.Right} id="right" nodeId={id} className="proc-api-handle" />
    </div>
  )
}

export default memo(APIProcessor)

