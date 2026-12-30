import { memo, useMemo, useState, useEffect, type ReactNode, type SyntheticEvent } from 'react'
import { Position } from '@xyflow/react'
import { Wrench, Settings, Cog, Zap, Play, AlertTriangle, Save } from 'lucide-react'
import clsx from 'clsx'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import apiClient from '../../../api/client'
import DynamicHandle from '../DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from '../common/NodeMetaMarks'
import { getThemedToolIconStyle, isThemedToolIconUrl, ThemedToolIcon } from '../../common/ThemedToolIcon'
import type { ResponseSegments } from '../../../types/responseSegments'

/** Tool config */
interface ToolConfig {
  tool_name?: string
  [key: string]: unknown
}

/** Tool processor node data */
interface ToolProcessorData {
  label?: string
  isEntry?: boolean
  isTerminal?: boolean
  processorId?: string
  responseSegments?: ResponseSegments
}

/** Component props */
interface ToolProcessorProps {
  data: ToolProcessorData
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
  config?: ToolConfig
}

/** Tool type */
interface Tool {
  name: string
  icon_url?: string
  is_system?: boolean
  user_id?: string
}

/** Store state slice */
interface StoreState {
  triggers: Trigger[]
  processors: Processor[]
  tools: Tool[]
  nodeStatuses: Record<string, string>
}

/** Load error type */
type LoadError = 'deleted' | 'error' | null

/**
 * ToolProcessor - Tool 타입 프로세서 노드
 *
 * 디자인 컨셉: "Action Executor" - 도구 실행기
 * - 육각형 기어 모티프 (기능적, 기계적)
 * - 도구 아이콘 강조
 * - 실행 느낌의 Play 아이콘
 * - Config 옵션 표시
 */
function ToolProcessor({ data, selected, id }: ToolProcessorProps) {
  const { label, isEntry, isTerminal, processorId, responseSegments } = data
  const isPersisted = (responseSegments?.content ?? responseSegments?.persist ?? false) === true
  const triggers = useGraphStoreContext((state) => (state as any).triggers)
  const processors = useGraphStoreContext((state) => (state as any).processors)
  const tools = useGraphStoreContext((state) => (state as any).tools)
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
            console.error('[ToolProcessor] Failed to load processor:', processorId, error)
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
  const toolName = config.tool_name || null

  // 도구 데이터 가져오기
  const toolData = useMemo((): Tool | null => {
    if (!toolName) return null
    return tools.find((t: any) => t.name === toolName) || null
  }, [toolName, tools])

  // 도구 타입 판별: system(내장) vs custom(사용자 Create)
  // user_id가 있으면 custom, 없거나 is_system이면 system
  const toolTypeClass = useMemo((): string => {
    if (!toolData) return ''
    if (toolData.is_system || !toolData.user_id) return 'proc-tool--system'
    return 'proc-tool--custom'
  }, [toolData])

  const iconUrl = toolData?.icon_url
  const displayName = processorData?.name || label || 'Tool Unit'
  const configCount = Object.keys(config).filter(k => k !== 'tool_name').length

  // 아이콘 렌더링
  const renderToolIcon = (): ReactNode => {
    if (!iconUrl) {
      return <Wrench size={28} />
    }
    if (isThemedToolIconUrl(iconUrl)) {
      return <ThemedToolIcon iconUrl={iconUrl} className="w-7 h-7" style={getThemedToolIconStyle(iconUrl)} />
    }
    // 이모지
    if (iconUrl.length <= 4 && !iconUrl.startsWith('http')) {
      return <span className="text-3xl leading-none">{iconUrl}</span>
    }
    // URL
    return (
      <img
        src={iconUrl}
        alt=""
        className="w-7 h-7 object-contain"
        onError={(e: SyntheticEvent<HTMLImageElement>) => { e.currentTarget.style.display = 'none' }}
      />
    )
  }

  // Delete된 프로세서 상태 표시
  if (loadError === 'deleted') {
    return (
      <div
        className={clsx('proc-tool proc-tool--error', selected && 'proc-tool--selected', statusClass)}
        title="This processor was deleted. Delete this node or replace it with another processor."
      >
        <DynamicHandle type="target" position={Position.Top} nodeId={id} className="proc-tool-handle" />
        <DynamicHandle type="target" position={Position.Left} id="left" nodeId={id} className="proc-tool-handle" />
        <div className="proc-tool-header text-status-error">
          <AlertTriangle size={12} />
          <span>DELETED</span>
        </div>
        <div className="proc-tool-hex">
          <div className="proc-tool-hex-inner opacity-40">
            <Wrench size={28} />
          </div>
        </div>
        <div className="proc-tool-name text-status-error">
          {label || 'Deleted Processor'}
        </div>
        <div className="proc-tool-target">
          <span className="text-ide-muted text-3xs">Processor Deleted</span>
        </div>
        <DynamicHandle type="source" position={Position.Bottom} nodeId={id} className="proc-tool-handle" />
        <DynamicHandle type="source" position={Position.Right} id="right" nodeId={id} className="proc-tool-handle" />
      </div>
    )
  }

  return (
    <div
      className={clsx(
        'proc-tool',
        toolTypeClass,
        selected && 'proc-tool--selected',
        statusClass
      )}
    >
      <NodeEntryMark isEntry={isEntry} />

      {/* Input 핸들 - Top/Left */}
      <DynamicHandle type="target" position={Position.Top} nodeId={id} className="proc-tool-handle" />
      <DynamicHandle type="target" position={Position.Left} id="left" nodeId={id} className="proc-tool-handle" />

      {/* 상단 배지들 */}
      <div className="proc-tool-badges">
        {nodeTriggers.length > 0 && (
          <span className="proc-badge proc-badge--trigger">
            <Zap size={10} />
            {nodeTriggers.length}
          </span>
        )}
      </div>

      {/* 헤더 */}
      <div className="proc-tool-header">
        <Cog size={12} />
        <span>TOOL PROCESSOR</span>
      </div>

      {/* 육각형 아이콘 영역 */}
      <div className="proc-tool-hex">
        <div className="proc-tool-hex-inner">
          {renderToolIcon()}
        </div>
        {/* 실행 표시 */}
        <div className="proc-tool-exec">
          <Play size={10} className="fill-current" />
        </div>
      </div>

      {/* 이름 */}
      <div className="proc-tool-name">{displayName}</div>

      {/* 도구 이름 */}
      {toolName && (
        <div className="proc-tool-target">
          <Wrench size={10} />
          <span>{toolName}</span>
        </div>
      )}

      {/* Config 옵션 수 */}
      {configCount > 0 && (
        <div className="proc-tool-config">
          <Settings size={10} />
          <span>{configCount} option{configCount > 1 ? 's' : ''}</span>
        </div>
      )}

      {/* Session Save + Output Mode 푸터 */}
      <div className="proc-tool-footer">
        <span
          className={clsx('proc-tool-persist', isPersisted && 'active')}
          title={isPersisted ? 'Saved to Session History' : 'Not Saved to Session'}
        >
          <Save size={10} />
        </span>
        <NodeOutputModeBadge
          isTerminal={isTerminal}
          showLabel={false}
          className={clsx('proc-tool-output-mode', isTerminal ? 'terminal' : 'ipc')}
          iconSize={10}
        />
      </div>

      {/* 출력 핸들 - Bottom/Right */}
      <DynamicHandle type="source" position={Position.Bottom} nodeId={id} className="proc-tool-handle" />
      <DynamicHandle type="source" position={Position.Right} id="right" nodeId={id} className="proc-tool-handle" />
    </div>
  )
}

export default memo(ToolProcessor)

