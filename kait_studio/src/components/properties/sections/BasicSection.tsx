import { memo, type ChangeEvent, type ReactNode } from 'react'
import clsx from 'clsx'
import {
  Star,
  Brain,
  MessageSquare,
  Wrench,
  Terminal,
  Database,
  Activity,
  Code2,
  GitMerge,
  Server,
  UserCheck
} from 'lucide-react'
import PropertyField from '../PropertyField'
import PropertySection from '../PropertySection'
import type { ResponseSegments } from '../../../types/responseSegments'
import { useTranslation } from '../../../locales'

/** Response segment option from schema */
interface SegmentOption {
  key: string
  label: string
  description?: string
  default?: boolean
}

/** Segment config from node schema */
interface SegmentConfig {
  segment_type?: string
  response_segments?: SegmentOption[]
}

/** Node schema type */
interface NodeSchema {
  segment_config?: SegmentConfig
  config_options?: unknown[]
}

/** Node data type */
interface NodeData {
  nodeType?: string
  processorId?: string
  processorType?: string
  label?: string
  isEntry?: boolean
  isTerminal?: boolean
  isTerminalManual?: boolean
  responseSegments?: ResponseSegments
  llmConfig?: Record<string, unknown>
  toolConfig?: Record<string, unknown>
  [key: string]: unknown
}

/** Graph node type */
interface GraphNode {
  id: string
  data: NodeData
}

/** Component props */
interface BasicSectionProps {
  expanded: boolean
  onToggle: () => void
  localData: NodeData
  handleChange: (field: string, value: unknown) => void
  handleBatchChange: (updates: Record<string, unknown>) => void
  handleToggleEntry: () => void
  selectedNode: GraphNode | null
  nodeSchema: NodeSchema | null
}

interface SegmentToggleProps {
  label: string
  icon: ReactNode
  active: boolean
  onClick: () => void
  description?: string
  color?: string
}

/**
 * Segment Toggle Button Component
 */
function SegmentToggle({ label, icon, active, onClick, description, color = 'text-ide-accent' }: SegmentToggleProps) {
  return (
    <button
      onClick={onClick}
      className={clsx(
        'group relative flex flex-col items-center justify-center gap-1.5 p-2 rounded-lg border transition-all duration-200 select-none min-h-[70px]',
        active
          ? 'border-ide-control-border-active'
          : 'bg-ide-control-bg hover:bg-ide-control-hover border-ide-control-border hover:border-ide-control-border-hover opacity-80 hover:opacity-100'
      )}
    >
      <div
        className={clsx(
          'p-1.5 rounded-md transition-colors',
          active ? '' : ''
        )}
      >
        <div className={clsx('transition-colors', active ? color : 'text-ide-muted group-hover:text-ide-text')}>
          {icon}
        </div>
      </div>
      <div className="flex flex-col items-center">
        <span
          className={clsx(
            'text-[10px] font-semibold uppercase tracking-wider',
            active ? 'text-ide-text' : 'text-ide-muted'
          )}
        >
          {label}
        </span>
      </div>
      {/* Indicator Dot */}
      {active && (
        <span className="absolute top-2 right-2 w-1.5 h-1.5 rounded-full bg-ide-accent shadow-[0_0_6px_var(--accent-primary)]" />
      )}
    </button>
  )
}

/**
 * BasicSection - 기본 노드 Info 섹션
 *
 * Segment-over-UCF 아키텍처 지원:
 * - LLM 노드: response_segments (thinking, content, tool)
 * - 기타 노드: segment_config.response_segments (content, stream)
 */
function BasicSection({
  expanded,
  onToggle,
  localData,
  handleChange,
  handleBatchChange,
  handleToggleEntry,
  nodeSchema,
}: BasicSectionProps) {
  const { t } = useTranslation()
  // 노드 타입에 따른 segment Settings 결정
  const isLLMNode = localData.nodeType === 'llm_node'
  const isProcessorRef = !!localData.processorId
  const isLLMType = isLLMNode || (isProcessorRef && localData.processorType === 'llm')
  const segmentConfig = nodeSchema?.segment_config

  // LLM 노드용 Response Segments 렌더링
  const renderLLMSegments = () => {
    const segments = localData.responseSegments || {}

    return (
      <div className="grid grid-cols-2 gap-2">
        <SegmentToggle
          label={t('properties.basicSection.segmentLabels.thinking')}
          icon={<Brain size={16} />}
          active={segments.thinking ?? true}
          onClick={() => handleChange('responseSegments', { ...segments, thinking: !(segments.thinking ?? true) })}
          color="text-purple-400"
        />
        <SegmentToggle
          label={t('properties.basicSection.segmentLabels.content')}
          icon={<MessageSquare size={16} />}
          active={segments.content ?? (localData.isTerminal !== false)}
          onClick={() => {
            const isChecked = !(segments.content ?? (localData.isTerminal !== false))
            handleBatchChange({
              responseSegments: { ...segments, content: isChecked },
              isTerminal: isChecked,
              isTerminalManual: true,
            })
          }}
          color="text-emerald-400"
        />
        <SegmentToggle
          label={t('properties.basicSection.segmentLabels.toolCalls')}
          icon={<Wrench size={16} />}
          active={(segments.tool ?? segments.tool_calls) ?? true}
          onClick={() => {
            const next = !((segments.tool ?? segments.tool_calls) ?? true)
            handleChange('responseSegments', { ...segments, tool: next })
          }}
          color="text-amber-400"
        />
        <SegmentToggle
          label={t('properties.basicSection.segmentLabels.toolOutput')}
          icon={<Terminal size={16} />}
          active={segments.tool_output ?? true}
          onClick={() => handleChange('responseSegments', { ...segments, tool_output: !(segments.tool_output ?? true) })}
          color="text-cyan-400"
        />
      </div>
    )
  }

  // 동적 Segment Config 렌더링 (Tool, API, Script, Merge 노드)
  const renderDynamicSegments = () => {
    const segments = localData.responseSegments || {}

    // 1. Schema에 정의된 response_segments가 있으면 그것을 우선 사용
    if (segmentConfig?.response_segments?.length) {
      return (
        <div className="grid grid-cols-2 gap-2">
          {segmentConfig.response_segments.map((option) => {
            const normalizedKey =
              option.key === 'persist' ? 'content' : option.key === 'tool_calls' ? 'tool' : option.key
            const currentValue =
              segments[normalizedKey] ??
              (normalizedKey === 'content' ? segments.persist : undefined) ??
              (normalizedKey === 'tool' ? segments.tool_calls : undefined) ??
              option.default ??
              false

            return (
              <SegmentToggle
                key={option.key}
                label={option.label}
                icon={<Activity size={16} />} // Generic icon, could be mapped if needed
                active={currentValue}
                onClick={() => {
                  const nextSegments = {
                    ...segments,
                    [normalizedKey]: !currentValue,
                  }
                  if (normalizedKey === 'content') {
                    delete nextSegments.persist
                  }
                  handleChange('responseSegments', nextSegments)
                }}
              />
            )
          })}
        </div>
      )
    }

    // 2. Schema가 없으면 노드 타입별 기본 Segment Control 제공
    let defaultControlKey = 'content'
    let defaultLabel = t('properties.basicSection.segmentLabels.basicOutput')
    let DefaultIcon = Activity
    let defaultColor = 'text-ide-accent'

    if (localData.nodeType === 'tool_node') {
      defaultControlKey = 'tool_output'
      defaultLabel = t('properties.basicSection.segmentLabels.toolOutput')
      DefaultIcon = Terminal
      defaultColor = 'text-amber-400'
    } else if (localData.nodeType === 'api_node') {
      defaultControlKey = 'api_response'
      defaultLabel = t('properties.basicSection.segmentLabels.apiResponse')
      DefaultIcon = Server
      defaultColor = 'text-cyan-400'
    } else if (localData.nodeType === 'script_node') {
      defaultControlKey = 'script_result'
      defaultLabel = t('properties.basicSection.segmentLabels.scriptResult')
      DefaultIcon = Code2
      defaultColor = 'text-pink-400'
    } else if (localData.nodeType === 'merge_node') {
      defaultControlKey = 'merge_result'
      defaultLabel = t('properties.basicSection.segmentLabels.mergeResult')
      DefaultIcon = GitMerge
      defaultColor = 'text-purple-400'
    } else if (localData.nodeType === 'hitl_node') {
      defaultControlKey = 'hitl_request'
      defaultLabel = t('properties.basicSection.segmentLabels.hitlRequest')
      DefaultIcon = UserCheck
      defaultColor = 'text-orange-400'
    }

    return (
      <div className="grid grid-cols-2 gap-2">
        {localData.nodeType !== 'input_node' && localData.nodeType !== 'output_node' && defaultControlKey !== 'content' && (
          <SegmentToggle
            label={defaultLabel}
            icon={<DefaultIcon size={16} />}
            active={segments[defaultControlKey] ?? true}
            onClick={() => handleChange('responseSegments', { ...segments, [defaultControlKey]: !(segments[defaultControlKey] ?? true) })}
            color={defaultColor}
          />
        )}
        <SegmentToggle
          label={t('properties.basicSection.segmentLabels.sessionSave')}
          icon={<Database size={16} />}
          active={segments.content ?? segments.persist ?? (localData.isTerminal !== false)}
          onClick={() => {
            const nextContent = !(segments.content ?? segments.persist ?? (localData.isTerminal !== false))
            const nextSegments = { ...segments, content: nextContent }
            delete nextSegments.persist
            handleChange('responseSegments', nextSegments)
          }}
          color="text-blue-400"
        />
      </div>
    )
  }

  // Segment Type 표시 (비-LLM 노드용)
  const getSegmentTypeLabel = () => {
    if (!segmentConfig?.segment_type) return null
    return (
      <div className="text-3xs text-ide-muted mt-2 text-right">
        {t('properties.basicSection.segmentTypeLabel')} <span className="font-mono text-ide-text opacity-80">{segmentConfig.segment_type}</span>
      </div>
    )
  }

  return (
    <PropertySection
      title={t('properties.basicSection.title')}
      expanded={expanded}
      onToggle={onToggle}
    >
      {/* Label */}
      <PropertyField label={t('properties.basicSection.fields.label')}>
        <input
          type="text"
          value={localData.label || ''}
          onChange={(e: ChangeEvent<HTMLInputElement>) => handleChange('label', e.target.value)}
          className="input-sm"
        />
      </PropertyField>

      {/* Node Type */}
      <PropertyField
        label={t('properties.basicSection.fields.type')}
        helper={localData.processorId ? t('properties.basicSection.processorReferenceNodeHelper') : undefined}
      >
        {localData.processorId || localData.nodeType === 'processor' ? (
          <div className="input-sm cursor-not-allowed">
            {localData.processorType?.toUpperCase() || 'PROCESSOR'}
            <span className="text-ide-muted text-xs ml-2">({t('properties.basicSection.processorReferenceBadge')})</span>
          </div>
        ) : (
          <select
            value={localData.nodeType || 'llm_node'}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => {
              const newType = e.target.value
              const typeDefaults: Record<string, Record<string, unknown>> = {
                llm_node: { llmConfig: localData.llmConfig || {} },
                tool_node: { toolConfig: localData.toolConfig || {} },
              }
              handleChange('nodeType', newType)
              Object.entries(typeDefaults[newType] || {}).forEach(([key, value]) => {
                if (!localData[key]) handleChange(key, value)
              })
            }}
            className="select-sm"
          >
            <option value="llm_node">{t('properties.basicSection.nodeTypes.llm')}</option>
            <option value="tool_node">{t('properties.basicSection.nodeTypes.tool')}</option>
            <option value="api_node">{t('properties.basicSection.nodeTypes.api')}</option>
            <option value="script_node">{t('properties.basicSection.nodeTypes.script')}</option>
            <option value="merge_node">{t('properties.basicSection.nodeTypes.merge')}</option>
            <option value="hitl_node">{t('properties.basicSection.nodeTypes.hitl')}</option>
            <option value="subgraph_node">{t('properties.basicSection.nodeTypes.subgraph')}</option>
            <option value="note_node">{t('properties.basicSection.nodeTypes.note')}</option>
            <option value="input_node">{t('properties.basicSection.nodeTypes.input')}</option>
            <option value="output_node">{t('properties.basicSection.nodeTypes.output')}</option>
          </select>
        )}
      </PropertyField>

      {/* Entry Point */}
      <PropertyField label={t('properties.basicSection.fields.entryPoint')}>
        <button
          onClick={handleToggleEntry}
          className={clsx(
            'btn text-sm w-full flex items-center justify-center gap-2 rounded-button transition-all duration-200',
            localData.isEntry
              ? 'text-ide-warning border-ide-warning'
              : 'bg-ide-control-bg hover:bg-ide-control-hover border-ide-control-border hover:border-ide-control-border-hover text-ide-muted'
          )}
        >
          <Star size={14} className={localData.isEntry ? 'fill-current' : ''} />
          {localData.isEntry ? t('properties.basicSection.entryNodeActive') : t('properties.basicSection.setAsEntryNode')}
        </button>
      </PropertyField>

      {/* Terminal / IPC 모드 - LLM 노드에서만 표시 */}
      {(isLLMNode || isProcessorRef) && (
        <PropertyField
          label={t('properties.basicSection.fields.outputMode')}
          helper={
            localData.processorId
              ? t('properties.basicSection.outputMode.processorReference')
              : localData.isTerminalManual
                ? t('properties.basicSection.outputMode.manual')
                : t('properties.basicSection.outputMode.auto')
          }
        >
          <div className="flex gap-2">
            <button
              onClick={() => {
                const segments = localData.responseSegments || {}
                handleBatchChange({
                  isTerminal: true,
                  isTerminalManual: true,
                  responseSegments: { ...segments, content: true },
                })
              }}
              className={clsx(
                'flex-1 flex items-center justify-center gap-2 px-3 py-2 rounded-button text-xs font-medium transition-all duration-200 border',
                localData.isTerminal
                  ? 'text-ide-success border-ide-success'
                  : 'bg-ide-control-bg hover:bg-ide-control-hover border-ide-control-border hover:border-ide-control-border-hover text-ide-muted opacity-70 hover:opacity-100'
              )}
            >
              <Database size={14} />
              {t('properties.basicSection.outputMode.terminal')}
            </button>
            <button
              onClick={() => {
                const segments = localData.responseSegments || {}
                handleBatchChange({
                  isTerminal: false,
                  isTerminalManual: true,
                  responseSegments: { ...segments, content: false },
                })
              }}
              className={clsx(
                'flex-1 flex items-center justify-center gap-2 px-3 py-2 rounded-button text-xs font-medium transition-all duration-200 border',
                !localData.isTerminal
                  ? 'text-ide-accent border-ide-accent'
                  : 'bg-ide-control-bg hover:bg-ide-control-hover border-ide-control-border hover:border-ide-control-border-hover text-ide-muted opacity-70 hover:opacity-100'
              )}
            >
              <Activity size={14} />
              {t('properties.basicSection.outputMode.ipc')}
            </button>
          </div>
        </PropertyField>
      )}

      {/* Response Segments - 노드 타입에 따라 동적 렌더링 */}
      <div className="mt-4 pt-4 border-t border-ide-border/50">
        <label className="text-xs font-medium text-ide-muted mb-3 block">
          {t('properties.basicSection.responseSegments')}
          <span className="ml-2 text-3xs opacity-60 font-normal">
            {isLLMType
              ? t('properties.basicSection.responseSegmentHintLlm')
              : t('properties.basicSection.responseSegmentHintNonLlm')}
          </span>
        </label>

        {isLLMType ? renderLLMSegments() : renderDynamicSegments()}

        {/* 비-LLM 노드 segment type 표시 */}
        {!isLLMType && getSegmentTypeLabel()}
      </div>
    </PropertySection>
  )
}

export default memo(BasicSection)
