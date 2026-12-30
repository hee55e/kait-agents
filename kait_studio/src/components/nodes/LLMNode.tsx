import { memo, useMemo, useCallback } from 'react'
import { Position } from '@xyflow/react'
import {
  Bot,
  AlertTriangle,
  Clock,
  Wrench,
  Zap,
  Code,
  Globe,
  Hand,
  GitMerge,
  Cpu,
  Layers,
  TextCursor,
  CircleDot,
} from 'lucide-react'
import clsx from 'clsx'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import DynamicHandle from './DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from './common/NodeMetaMarks'
import { validateNodeConfig, getValidationMessage } from '../../utils/nodeValidation'
import type { ResponseSegments } from '../../types/responseSegments'

/** LLMNode props */
interface LLMNodeProps {
  data: {
    label?: string
    isEntry?: boolean
    isTerminal?: boolean
    llm_config?: {
      model?: string
      provider?: string
      user_prompt?: string
      input_template?: string
      system_prompt?: string
      enable_tool_recursion?: boolean
      tools?: string[]
      allowed_tools?: string[]
    }
    responseSegments?: ResponseSegments
  }
  selected?: boolean
  id: string
}

/** 노드 타입별 메타 Info */
const NODE_TYPE_META: Record<string, { icon: typeof Bot; color: string; label: string }> = {
  llm_node: { icon: Bot, color: 'var(--node-llm)', label: 'LLM' },
  tool_node: { icon: Wrench, color: 'var(--node-tool)', label: 'Tool' },
  script_node: { icon: Code, color: 'var(--node-script)', label: 'Script' },
  api_node: { icon: Globe, color: 'var(--node-api)', label: 'API' },
  hitl_node: { icon: Hand, color: 'var(--node-hitl)', label: 'HITL' },
  merge_node: { icon: GitMerge, color: 'var(--node-merge)', label: 'Merge' },
  processor_node: { icon: Cpu, color: 'var(--node-processor)', label: 'Processor' },
  processor: { icon: Cpu, color: 'var(--node-processor)', label: 'Processor' },
  subgraph_node: { icon: Layers, color: 'var(--node-subgraph)', label: 'Subgraph' },
  input_node: { icon: TextCursor, color: 'var(--color-cyan)', label: 'Input' },
  default: { icon: CircleDot, color: 'var(--text-muted)', label: 'Node' },
}

const EMPTY_AWAIT_DEPENDENCIES: any[] = []

/**
 * LLMNode - Horizontal Design with Expandable Await List
 */
function LLMNode({ data, selected, id }: LLMNodeProps) {
  const { label, isEntry, isTerminal, llm_config } = data

  // Optimized Selectors
  const nodeStatus = useGraphStoreContext(useCallback((state) => (state as any).nodeStatuses?.[id], [id]))

  // Select only relevant dependencies to prevent re-renders on every node drag
  // Performance Fix: Disabled dynamic dependency calculation during drag as it causes frame drops (O(N*M) complexity on every move)
  // Retrieve await dependencies from the store map (O(1) access)
  const awaitDependenciesData = useGraphStoreContext(useCallback(
    (state) => (state as any).awaitDependencyMap?.[id] || EMPTY_AWAIT_DEPENDENCIES,
    [id]
  ))

  const statusClass = nodeStatus ? `node-status--${nodeStatus}` : null

  // 필수 Settings 검증
  const validation = useMemo(() => validateNodeConfig('llm_node', data), [data])
  const validationMsg = getValidationMessage(validation.missingFields)

  // Map data to visual meta
  const awaitDependencies = useMemo(() => {
    return awaitDependenciesData.map((dep: any) => {
      const meta = NODE_TYPE_META[dep.nodeType] || NODE_TYPE_META.default
      return {
        ...dep,
        icon: meta.icon,
        color: meta.color,
      }
    })
  }, [awaitDependenciesData])

  // 바인딩된 도구 목록
  const boundTools = useMemo(() => {
    return llm_config?.tools || llm_config?.allowed_tools || []
  }, [llm_config])
  const toolCount = boundTools.length

  // 도구 재귀 Enable 여부
  const hasToolRecursion = llm_config?.enable_tool_recursion === true

  // 모델/프로바이더 Info
  const modelInfo = useMemo(() => {
    const model = llm_config?.model
    const provider = llm_config?.provider

    if (!model && !provider) return null

    // 프로바이더 축약
    const providerShort: Record<string, string> = {
      openai: 'OpenAI',
      anthropic: 'Claude',
      google: 'Gemini',
      custom: 'Custom',
    }

    // 모델명 축약
    const getShortModel = (m: string) => {
      if (m.includes('claude-3-5-sonnet')) return 'Sonnet 3.5'
      if (m.includes('claude-3-opus')) return 'Opus'
      if (m.includes('claude-3-sonnet')) return 'Sonnet'
      if (m.includes('claude-3-haiku')) return 'Haiku'
      if (m.includes('gpt-4o')) return '4o'
      if (m.includes('gpt-4-turbo')) return '4-Turbo'
      if (m.includes('gpt-4')) return 'GPT-4'
      if (m.includes('gpt-3.5')) return '3.5'
      if (m.includes('gemini-2')) return '2.0'
      if (m.includes('gemini-1.5-pro')) return '1.5 Pro'
      if (m.includes('gemini-1.5-flash')) return '1.5 Flash'
      if (m.includes('gemini')) return 'Gemini'
      // 기타: 마지막 부분
      const parts = m.split(/[-/]/)
      return parts[parts.length - 1]
    }

    if (model) {
      return getShortModel(model)
    }
    return providerShort[provider || ''] || provider
  }, [llm_config])

  // Input 템플릿 여부
  const hasUserPrompt = !!(llm_config?.user_prompt || llm_config?.input_template)

  const displayLabel = label || 'LLM'

  return (
    <div
      className={clsx(
        'llm-node-h',
        selected && 'llm-node-h--selected',
        isTerminal && 'llm-node-h--terminal',
        awaitDependencies.length > 0 && 'llm-node-h--expanded',
        statusClass
      )}
    >
      {/* Input 핸들 */}
      <DynamicHandle
        type="target"
        position={Position.Left}
        id="left"
        nodeId={id}
        className="llm-node-h-handle llm-node-h-handle--left"
      />
      <DynamicHandle
        type="target"
        position={Position.Top}
        id="top"
        nodeId={id}
        className="llm-node-h-handle llm-node-h-handle--top"
      />

      {/* 경고 배지 */}
      {!validation.isValid && (
        <div className="llm-node-h-warning" title={validationMsg || ''}>
          <AlertTriangle size={12} />
        </div>
      )}

      {/* 메인 행: 아이콘 + 콘텐츠 + 배지 */}
      <div className="llm-node-h-main">
        {/* 왼쪽: AI 아이콘 영역 */}
        <div className="llm-node-h-icon">
          <Bot size={22} />
          <NodeEntryMark
            isEntry={isEntry}
            placement="corner-right"
            size="compact"
            className="llm-node-h-entry"
          />
        </div>

        {/* 중앙: 라벨 + 모델 */}
        <div className="llm-node-h-content">
          <div className="llm-node-h-label">{displayLabel}</div>
          {modelInfo && <div className="llm-node-h-model">{modelInfo}</div>}
        </div>

        {/* 오른쪽: 상태 인디케이터들 */}
        <div className="llm-node-h-indicators">
          {/* Tools */}
          {(toolCount > 0 || hasToolRecursion) && (
            <div
              className={clsx(
                'llm-node-h-badge llm-node-h-badge--tools',
                hasToolRecursion && 'active'
              )}
              title={toolCount > 0 ? `Tools: ${boundTools.join(', ')}` : 'Tool recursion enabled'}
            >
              <Wrench size={10} />
              {toolCount > 0 && <span>{toolCount}</span>}
            </div>
          )}

          {/* User Prompt Template */}
          {hasUserPrompt && (
            <div className="llm-node-h-badge llm-node-h-badge--prompt" title="Input template configured">
              <Zap size={10} />
            </div>
          )}

          <NodeOutputModeBadge
            isTerminal={isTerminal}
            showLabel={false}
            framed={false}
            className="llm-node-h-badge llm-node-h-badge--mode"
            iconSize={10}
          />
        </div>
      </div>

      {/* Await 의존성 목록 (세로 배치) */}
      {awaitDependencies.length > 0 && (
        <div className="llm-node-h-await-section">
          <div className="llm-node-h-await-header">
            <Clock size={10} />
            <span>Awaiting</span>
          </div>
          <div className="llm-node-h-await-list">
            {awaitDependencies.map((dep: any) => {
              const Icon = dep.icon
              return (
                <div
                  key={dep.nodeId}
                  className="llm-node-h-await-item"
                  style={{ '--await-color': dep.color } as React.CSSProperties}
                >
                  <Icon size={12} style={{ color: dep.color }} />
                  <span className="llm-node-h-await-label">{dep.label}</span>
                </div>
              )
            })}
          </div>
        </div>
      )}

      {/* 출력 핸들 */}
      <DynamicHandle
        type="source"
        position={Position.Right}
        id="right"
        nodeId={id}
        className="llm-node-h-handle llm-node-h-handle--right"
      />
      <DynamicHandle
        type="source"
        position={Position.Bottom}
        id="bottom"
        nodeId={id}
        className="llm-node-h-handle llm-node-h-handle--bottom"
      />
    </div>
  )
}

export default memo(LLMNode)

