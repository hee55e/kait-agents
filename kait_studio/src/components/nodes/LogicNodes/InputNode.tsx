import { memo, useMemo, useCallback } from 'react'
import { Position } from '@xyflow/react'
import { TextCursor, Keyboard, Clock, AlertTriangle } from 'lucide-react'
import clsx from 'clsx'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import DynamicHandle from '../DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from '../common/NodeMetaMarks'

/** Input node config */
interface InputConfig {
  label?: string
  description?: string
  default_value?: string | Record<string, unknown>
  prompt_at_runtime?: boolean
  input_type?: 'text' | 'choice' | 'number'
  choices?: string[]
  required?: boolean
}

/** Input node data */
interface InputNodeData {
  label?: string
  config?: InputConfig
  isEntry?: boolean
  isTerminal?: boolean
}

/** Component props */
interface InputNodeProps {
  data: InputNodeData
  selected?: boolean
  id: string
}

const EMPTY_AWAIT_DEPENDENCIES: { nodeId: string; label: string }[] = []

const hasConfiguredDefaultValue = (value: InputConfig['default_value'] | undefined): boolean => {
  if (value === undefined) return false
  if (typeof value === 'string') return value.trim().length > 0
  return true
}

/**
 * InputNode - 사용자 Input/파라미터 노드
 *
 * 두 가지 모드:
 * 1. default_value Settings: 미리 정의된 값 사용
 * 2. prompt_at_runtime: 실행 시 사용자 Input 대기
 *
 * 디자인: Teal/Cyan 계열, 텍스트 커서 아이콘
 */
function InputNode({ data, selected, id }: InputNodeProps) {
  const { label, config, isEntry, isTerminal } = data
  const nodeStatus = useGraphStoreContext((state) => (state as any).nodeStatuses[id])
  const awaitDependencies = useGraphStoreContext(useCallback(
    (state) => (state as any).awaitDependencyMap?.[id] || EMPTY_AWAIT_DEPENDENCIES,
    [id]
  ))
  const statusClass = nodeStatus ? `node-status--${nodeStatus}` : null

  const displayLabel = label || config?.label || 'Input'
  const hasDefault = hasConfiguredDefaultValue(config?.default_value)
  const promptAtRuntime = config?.prompt_at_runtime || false
  const inputType = config?.input_type || 'text'
  const isRequired = config?.required || false

  // Validation: required but no default and no runtime prompt
  const isValid = !isRequired || hasDefault || promptAtRuntime
  const validationMsg = !isValid ? "Required input needs default value or runtime prompt" : ""

  // Display value preview
  const valuePreview = useMemo(() => {
    if (!hasDefault) return null
    const val = config?.default_value
    if (typeof val === 'string') {
      return val.length > 15 ? val.substring(0, 15) + '...' : val
    }
    return JSON.stringify(val).substring(0, 15) + '...'
  }, [config?.default_value, hasDefault])

  return (
    <div
      className={clsx(
        'input-node-h',
        selected && 'input-node-h--selected',
        statusClass
      )}
    >
      <NodeEntryMark isEntry={isEntry} />

      {/* Input 핸들 */}
      <DynamicHandle
        type="target"
        position={Position.Left}
        id="left"
        nodeId={id}
        className="input-node-h-handle input-node-h-handle--left"
      />
      <DynamicHandle
        type="target"
        position={Position.Top}
        nodeId={id}
        className="input-node-h-handle input-node-h-handle--top"
      />

      {/* 경고 배지 */}
      {!isValid && (
        <div
          className="absolute -top-2 -right-2 z-10 bg-status-warning text-black p-1 rounded-full"
          title={validationMsg}
        >
          <AlertTriangle size={12} />
        </div>
      )}

      {/* 메인 행 */}
      <div className="input-node-h-main">
        <div className="input-node-h-icon">
          <TextCursor size={20} />
        </div>

        <div className="input-node-h-content">
          <div className="input-node-h-label">{displayLabel}</div>
          <div className="input-node-h-desc">
            {promptAtRuntime ? (
              <span className="flex items-center gap-1 text-cyan-500">
                <Keyboard size={10} />
                <span>Runtime Input</span>
              </span>
            ) : hasDefault ? (
              <span className="flex items-center gap-1 opacity-70">
                <span className="font-mono text-[10px]">=</span>
                <span className="font-mono bg-black/10 px-1 rounded">{valuePreview}</span>
              </span>
            ) : (
              <span className="opacity-50 italic">Empty</span>
            )}
            <span className="mx-1 opacity-30">|</span>
            <span className="uppercase text-[9px] opacity-60">{inputType}</span>
          </div>
        </div>
        <NodeOutputModeBadge
          isTerminal={isTerminal}
          showLabel={false}
          className="ml-2 shrink-0"
          iconSize={10}
        />
      </div>

      {/* Await Dependencies Section */}
      {awaitDependencies.length > 0 && (
        <div className="input-node-h-await-section">
          <div className="flex items-center gap-1.5 text-[10px] uppercase font-bold text-teal-500 mb-1">
            <Clock size={10} />
            <span>Awaiting</span>
          </div>
          <div className="flex flex-wrap gap-1">
            {awaitDependencies.map((dep: { nodeId: string; label: string }) => (
              <span
                key={dep.nodeId}
                className="text-[10px] px-1.5 py-0.5 bg-teal-500/10 text-teal-600 rounded border border-teal-500/20 truncate max-w-[150px]"
                title={dep.label}
              >
                {dep.label}
              </span>
            ))}
          </div>
        </div>
      )}

      {/* 출력 핸들 */}
      <DynamicHandle
        type="source"
        position={Position.Right}
        id="right"
        nodeId={id}
        className="input-node-h-handle input-node-h-handle--right"
      />
      <DynamicHandle
        type="source"
        position={Position.Bottom}
        nodeId={id}
        className="input-node-h-handle input-node-h-handle--bottom"
      />
    </div>
  )
}

export default memo(InputNode)

