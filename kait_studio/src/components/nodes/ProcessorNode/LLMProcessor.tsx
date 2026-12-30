import { memo, useMemo, useState, useEffect, useCallback, useRef, type SyntheticEvent } from 'react'
import { Position } from '@xyflow/react'
import {
  Brain,
  Sparkles,
  Wrench,
  Layers,
  Cpu,
  Zap,
  AlertTriangle,
  MessageSquare,
  Clock,
  Bot,
  Code,
  Globe,
  Hand,
  GitMerge,
  TextCursor,
  CircleDot,
  LayoutTemplate,
  Monitor,
  Smartphone,
  Columns
} from 'lucide-react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import apiClient from '../../../api/client'
import DynamicHandle from '../DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from '../common/NodeMetaMarks'
import ThinkingControl, { type ReasoningValue } from './ThinkingControl'
import { processorReasoning, withProcessorReasoning } from '../../common/providerConfigOptionStorage'
import ModelControl from './ModelControl'
import { providerNodeInfo, type ProviderNodeInfo } from '../../common/providerBranding'
import {
  openProcessorFilterBinding,
  openProcessorSkillBinding,
  openProcessorToolBinding,
} from '../../processors/processorQuickBinding'
import { getProcessorSkillProfile, normalizeProcessorSkillName } from '../../processors/processorEditorConfig'
import { loadAvailableSkillsCached } from '../../../resources/skillDiscoveryResource'
import type { ResponseSegments } from '../../../types/responseSegments'
import type { ConnectorProfileUseSiteContext } from '../../../stores/uiStore'

type LayoutMode = 'grid' | 'horizontal' | 'vertical'

/** LLM config */
interface LLMConfig {
  model?: string
  provider?: string
  auth_mode?: string
  reasoning?: ReasoningValue
  upstream_provider?: string
  upstream_model?: string
  [key: string]: unknown
}

/** Thinking (reasoning) quick-control wiring passed to each layout. */
interface ThinkingProps {
  provider?: string
  model?: string
  authMode?: string | null
  reasoning?: ReasoningValue
  accentColorClass?: string
  onChange: (next: ReasoningValue) => void
}

/** Model quick-picker wiring passed to each layout. */
interface ModelPickerProps {
  provider?: string
  model?: string
  authMode?: string | null
  accentColorClass?: string
  onSelect: (modelId: string) => void
}

/** LLM processor node data */
interface LLMProcessorData {
  label?: string
  isEntry?: boolean
  isTerminal?: boolean
  processorId?: string
  connectorProfileUseSiteContext?: ConnectorProfileUseSiteContext | null
  responseSegments?: ResponseSegments
}

/** Component props */
interface LLMProcessorProps {
  data: LLMProcessorData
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
  config?: LLMConfig
  allowed_tools?: string[]
  perception_pipeline?: string[]
}

/** Node Meta for Await State */
const NODE_TYPE_META: Record<string, { icon: any; color: string; label: string }> = {
  llm_node: { icon: Bot, color: '#fda4af', label: 'LLM' },
  tool_node: { icon: Wrench, color: '#fcd34d', label: 'Tool' },
  script_node: { icon: Code, color: '#86efac', label: 'Script' },
  api_node: { icon: Globe, color: '#60a5fa', label: 'API' },
  hitl_node: { icon: Hand, color: '#c084fc', label: 'HITL' },
  merge_node: { icon: GitMerge, color: '#94a3b8', label: 'Merge' },
  processor_node: { icon: Cpu, color: '#2dd4bf', label: 'Processor' },
  processor: { icon: Cpu, color: '#2dd4bf', label: 'Processor' },
  subgraph_node: { icon: Layers, color: '#a855f7', label: 'Subgraph' },
  input_node: { icon: TextCursor, color: '#22d3ee', label: 'Input' },
  default: { icon: CircleDot, color: '#94a3b8', label: 'Node' },
}

const EMPTY_AWAIT_DEPENDENCIES: any[] = []

/** Common Data Interface for Layouts */
interface LayoutProps {
  id: string
  data: LLMProcessorData
  processorData: Processor | null
  nodeTriggers: Trigger[]
  nodeStatus: string | null
  awaitDependencies: any[]
  selected?: boolean
  providerInfo: ProviderNodeInfo
  thinking: ThinkingProps
  modelPicker: ModelPickerProps
  onCycleLayout: () => void
  onOpenToolSelector: (event: SyntheticEvent) => void
  onOpenFilterSelector: (event: SyntheticEvent) => void
  onOpenSkillSelector: (event: SyntheticEvent) => void
  skillCount: number
}

// =========================================================================================================
// Layout 1: VERTICAL (Original Card Style)
// =========================================================================================================
function LLMProcessorVertical({
  id,
  data,
  processorData,
  nodeTriggers,
  nodeStatus,
  selected,
  providerInfo,
  onCycleLayout,
  awaitDependencies,
  onOpenToolSelector,
  onOpenFilterSelector,
  thinking,
  modelPicker,
  onOpenSkillSelector,
  skillCount,
}: LayoutProps) {
  const { label, isEntry, isTerminal, responseSegments } = data
  const { providerDisplay, providerClass, ProviderIcon, activeBorder, bgGradient, awaitBackground, awaitBorder } = providerInfo

  const toolCount = processorData?.allowed_tools?.length || 0
  const filterCount = processorData?.perception_pipeline?.length || 0
  const displayName = processorData?.name || label || 'LLM Unit'
  const config = processorData?.config || {}
  const modelName = config.model

  return (
    <div className={clsx(
      'proc-llm group/vl transition-all duration-300',
      providerClass,
      selected ? clsx('proc-llm--selected border-2', activeBorder) : isEntry ? 'border-amber-500/50' : '',
      nodeStatus ? `node-status--${nodeStatus}` : ''
    )}>
      <NodeEntryMark isEntry={isEntry} />

      {/* Background Gradient for Active State - Subtle */}
      {selected && <div className={clsx("absolute inset-0 rounded-lg opacity-10 bg-gradient-to-b pointer-events-none", bgGradient)} />}

      <DynamicHandle type="target" position={Position.Top} nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border group-hover/vl:bg-ide-accent transition-colors rounded-full" />
      <DynamicHandle type="target" position={Position.Left} id="left" nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border group-hover/vl:bg-ide-accent transition-colors rounded-full" />

      {/* Layout Toggle - Top Right, hidden until hover */}
      <button
        onClick={(e) => { e.stopPropagation(); onCycleLayout(); }}
        className="absolute top-1 right-1 p-1 rounded-full text-white/20 hover:text-white/80 hover:bg-white/10 z-50 opacity-0 group-hover/vl:opacity-100 transition-opacity"
        title="Cycle Layout (Vertical -> Grid)"
      >
        <Smartphone size={10} />
      </button>

      <div className="proc-llm-badges">
        {nodeTriggers.length > 0 && (
          <span className="proc-badge proc-badge--trigger">
            <Zap size={10} />
            {nodeTriggers.length}
          </span>
        )}
      </div>

      <div className="proc-llm-header">
        <Cpu size={12} />
        <span>LLM PROCESSOR</span>
      </div>

      <div className="proc-llm-brain">
        <div className="proc-llm-brain-inner">
          {ProviderIcon ? <ProviderIcon size={32} /> : <Brain size={32} />}
          <Sparkles size={14} className="proc-llm-sparkle" />
        </div>
        <div className="proc-llm-neurons">
          <span className="neuron neuron-1" />
          <span className="neuron neuron-2" />
          <span className="neuron neuron-3" />
          <span className="neuron neuron-4" />
        </div>
      </div>

      <div className="proc-llm-name truncate" title={displayName}>{displayName}</div>

      {(providerDisplay || modelName) && (
        <div className="proc-llm-model">
          {providerDisplay && <span className="proc-llm-provider">{providerDisplay}</span>}
          {modelName && <span className="proc-llm-model-name truncate max-w-[150px]">{modelName}</span>}
        </div>
      )}

      <div className="proc-llm-capabilities">
        {toolCount > 0 && (
          <button
            type="button"
            onClick={onOpenToolSelector}
            className="proc-llm-cap nodrag nopan hover:bg-amber-500/10 transition-colors cursor-pointer"
            title="Open tool browser"
          >
            <Wrench size={11} />
            <span>{toolCount} tool{toolCount > 1 ? 's' : ''}</span>
          </button>
        )}
        {filterCount > 0 && (
          <button
            type="button"
            onClick={onOpenFilterSelector}
            className="proc-llm-cap nodrag nopan hover:bg-indigo-500/10 transition-colors cursor-pointer"
            title="Select Filters"
          >
            <Layers size={11} />
            <span>{filterCount} filter{filterCount > 1 ? 's' : ''}</span>
          </button>
        )}
        {skillCount > 0 && (
          <button
            type="button"
            onClick={onOpenSkillSelector}
            className="proc-llm-cap nodrag nopan hover:bg-teal-500/10 transition-colors cursor-pointer"
            title="Bind Skills"
          >
            <Sparkles size={11} />
            <span>{skillCount} skill{skillCount > 1 ? 's' : ''}</span>
          </button>
        )}
      </div>

      <div className={clsx("proc-llm-footer", awaitDependencies.length > 0 && "!rounded-b-none !border-b-0")}>
        <div className="proc-llm-segments">
          <span className={clsx('proc-segment-icon', responseSegments?.thinking !== false && 'active')} title="Thinking"><Brain size={10} /></span>
          <span className={clsx('proc-segment-icon', responseSegments?.content !== false && 'active')} title="Content"><MessageSquare size={10} /></span>
          <span className={clsx('proc-segment-icon', (responseSegments?.tool ?? responseSegments?.tool_calls) !== false && 'active')} title="Tool Calls"><Wrench size={10} /></span>
        </div>
        <div className="flex items-center gap-1.5">
          <ModelControl {...modelPicker} compact />
            <ThinkingControl {...thinking} compact />
          <NodeOutputModeBadge
            isTerminal={isTerminal}
            className={clsx('proc-output-mode', isTerminal ? 'terminal' : 'ipc')}
            iconSize={10}
          />
        </div>
      </div>

      {/* Await Section Integration (Vertical) */}
      {awaitDependencies && awaitDependencies.length > 0 && (
        <div className={clsx("border-t rounded-b-lg overflow-hidden mx-[-1px] mb-[-1px]", awaitBorder, awaitBackground)}>
          <div className={clsx("flex items-center gap-2 px-3 py-2 border-b text-[9px] font-bold uppercase tracking-wider opacity-90", awaitBorder, providerClass)}>
            <Clock size={10} className="fill-current opacity-50" />
            <span>Awaiting Signal</span>
            <span className={clsx("ml-auto px-1.5 py-0.5 rounded-full text-[9px]", activeBorder, "bg-white/5")}>{awaitDependencies.length}</span>
          </div>
          <div className="flex flex-col">
            {awaitDependencies.map((dep: any) => {
              const Icon = dep.icon
              return (
                <div key={dep.nodeId} className="group/item flex items-center gap-2 px-3 py-1.5 border-b border-white/5 last:border-0 hover:bg-white/5 transition-colors">
                  <div style={{ color: dep.color }} className="flex-none opacity-70 group-hover/item:opacity-100 transition-opacity">
                    <Icon size={10} />
                  </div>
                  <span className="text-[10px] text-ide-text opacity-70 group-hover/item:opacity-100 transition-opacity truncate flex-1 leading-tight">
                    {dep.label}
                  </span>
                </div>
              )
            })}
          </div>
        </div>
      )}

      <DynamicHandle type="source" position={Position.Bottom} nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border group-hover/vl:bg-ide-accent transition-colors rounded-full" />
      <DynamicHandle type="source" position={Position.Right} id="right" nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border group-hover/vl:bg-ide-accent transition-colors rounded-full" />
    </div>
  )
}

// =========================================================================================================
// Layout 2: HORIZONTAL (Flat Strip)
// =========================================================================================================
function LLMProcessorHorizontal({
  id,
  data,
  processorData,
  nodeTriggers,
  nodeStatus,
  selected,
  providerInfo,
  awaitDependencies,
  onCycleLayout,
  onOpenToolSelector,
  onOpenFilterSelector,
  thinking,
  modelPicker,
  onOpenSkillSelector,
  skillCount,
}: LayoutProps) {
  const { label, isEntry, isTerminal, responseSegments } = data
  const { providerDisplay, providerClass, ProviderIcon, bgGradient, activeBorder, awaitBackground, awaitBorder } = providerInfo

  const toolCount = processorData?.allowed_tools?.length || 0
  const filterCount = processorData?.perception_pipeline?.length || 0
  const displayName = processorData?.name || label || 'LLM Unit'
  const config = processorData?.config || {}
  const modelName = config.model?.split('/').pop() || config.model

  return (
    <div className={clsx(
      'group relative flex flex-col min-w-[320px] rounded-lg border transition-all duration-300',
      'bg-ide-bg',
      selected ? clsx('border-2', activeBorder) : isEntry ? 'border-amber-500/50' : 'border-ide-border',
      awaitDependencies.length > 0 && 'border-ide-accent/30',
      nodeStatus ? `node-status--${nodeStatus}` : ''
    )}>
      <NodeEntryMark isEntry={isEntry} />

      <DynamicHandle type="target" position={Position.Left} id="left" nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border group-hover:bg-ide-accent transition-colors rounded-full" />
      <DynamicHandle type="target" position={Position.Top} id="top" nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border group-hover:bg-ide-accent transition-colors rounded-full" />

      {/* Layout Toggle - Top Right, hidden until hover */}
      <button
        onClick={(e) => { e.stopPropagation(); onCycleLayout(); }}
        className="absolute top-1 right-1 p-1 rounded-full text-white/20 hover:text-white/80 hover:bg-white/10 z-50 opacity-0 group-hover:opacity-100 transition-opacity"
        title="Cycle Layout (Horizontal -> Vertical)"
      >
        <Columns size={10} />
      </button>

      <div className={clsx(
        "flex items-stretch h-[60px] rounded-lg overflow-hidden bg-gradient-to-r transition-colors duration-300",
        bgGradient,
        awaitDependencies.length > 0 && "rounded-b-none"
      )}>
        {/* Left: Icon */}
        <div className="flex-none w-[60px] flex flex-col items-center justify-center border-r border-white/5 relative bg-white/5">
          <div className={clsx("relative z-10 drop-shadow-lg", providerClass)}>
            {ProviderIcon ? <ProviderIcon size={24} /> : <Brain size={24} />}
          </div>
        </div>

        {/* Center: Info */}
        <div className="flex-1 flex flex-col justify-center px-4 min-w-0">
          <div className="flex items-center gap-2 mb-0.5 text-ide-muted font-bold text-[10px] tracking-wider uppercase opacity-80">
            <Cpu size={10} />
            <span>Processor</span>
            {nodeTriggers.length > 0 && (
              <span className="flex items-center gap-0.5 text-yellow-400 bg-yellow-400/10 px-1 rounded-full text-[9px] border border-yellow-400/20">
                <Zap size={8} fill="currentColor" /> {nodeTriggers.length}
              </span>
            )}
          </div>
          <div className="text-sm font-bold text-ide-text truncate leading-tight">
            {displayName}
          </div>
        </div>

        {/* Right: Stats */}
        <div className="flex-none flex flex-col justify-center pr-4 pl-2 border-l border-white/5 gap-1.5 bg-white/5">
          <div className="flex items-center gap-1.5 justify-end">
            {(toolCount > 0) && (
              <button
                type="button"
                onClick={onOpenToolSelector}
                className="flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-500/80 text-[10px] font-medium border border-amber-500/20 nodrag nopan hover:bg-amber-500/20 transition-colors cursor-pointer"
                title="Open tool browser"
              >
                <Wrench size={10} /> <span>{toolCount}</span>
              </button>
            )}
            {(filterCount > 0) && (
              <button
                type="button"
                onClick={onOpenFilterSelector}
                className="flex items-center gap-1 px-1.5 py-0.5 rounded bg-indigo-500/10 text-indigo-500/80 text-[10px] font-medium border border-indigo-500/20 nodrag nopan hover:bg-indigo-500/20 transition-colors cursor-pointer"
                title="Select Filters"
              >
                <Layers size={10} /> <span>{filterCount}</span>
              </button>
            )}
            {(skillCount > 0) && (
              <button
                type="button"
                onClick={onOpenSkillSelector}
                className="flex items-center gap-1 px-1.5 py-0.5 rounded bg-teal-500/10 text-teal-500/80 text-[10px] font-medium border border-teal-500/20 nodrag nopan hover:bg-teal-500/20 transition-colors cursor-pointer"
                title="Bind Skills"
              >
                <Sparkles size={10} /> <span>{skillCount}</span>
              </button>
            )}
          </div>
          <div className="flex items-center justify-end gap-1.5">
            <ModelControl {...modelPicker} compact />
            <ThinkingControl {...thinking} compact />
            <span className="inline-flex items-center opacity-60">
              <NodeOutputModeBadge
                isTerminal={isTerminal}
                showLabel={false}
                framed={false}
                className={clsx(isTerminal ? "text-purple-400" : "text-slate-400")}
                iconSize={12}
                terminalTitle="Database Mode"
                ipcTitle="IPC Mode"
              />
            </span>
          </div>
        </div>
      </div>

      {awaitDependencies.length > 0 && (
        <div className={clsx("border-t rounded-b-lg overflow-hidden animate-in slide-in-from-top-2 duration-200", awaitBorder, awaitBackground)}>
          <div className={clsx("flex items-center gap-2 px-3 py-2 border-b text-[9px] font-bold uppercase tracking-wider opacity-90", awaitBorder, providerClass)}>
            <Clock size={10} className="fill-current opacity-50" />
            <span>Awaiting Signal</span>
            <span className={clsx("ml-auto px-1.5 py-0.5 rounded-full text-[9px]", activeBorder, "bg-white/5")}>{awaitDependencies.length}</span>
          </div>
          <div className="flex flex-col">
            {awaitDependencies.map((dep: any) => {
              const Icon = dep.icon
              return (
                <div key={dep.nodeId} className="group/item flex items-center gap-2 px-3 py-1.5 border-b border-white/5 last:border-0 hover:bg-white/5 transition-colors">
                  <div style={{ color: dep.color }} className="flex-none opacity-70 group-hover/item:opacity-100 transition-opacity"><Icon size={12} /></div>
                  <span className="text-[11px] text-ide-text opacity-70 group-hover/item:opacity-100 transition-opacity truncate flex-1 leading-tight">{dep.label}</span>
                </div>
              )
            })}
          </div>
        </div>
      )}

      <DynamicHandle type="source" position={Position.Right} id="right" nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border group-hover:bg-ide-accent transition-colors rounded-full" />
      <DynamicHandle type="source" position={Position.Bottom} id="bottom" nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border group-hover:bg-ide-accent transition-colors rounded-full" />
    </div>
  )
}

// =========================================================================================================
// Layout 3: GRID (Hybrid Compact)
// =========================================================================================================
function LLMProcessorGrid({
  id,
  data,
  processorData,
  nodeTriggers,
  nodeStatus,
  selected,
  providerInfo,
  awaitDependencies,
  onCycleLayout,
  onOpenToolSelector,
  onOpenFilterSelector,
  thinking,
  modelPicker,
  onOpenSkillSelector,
  skillCount,
}: LayoutProps) {
  const { label, isEntry, isTerminal, responseSegments } = data
  const { providerDisplay, providerClass, ProviderIcon, bgGradient, activeBorder, awaitBackground, awaitBorder } = providerInfo

  const toolCount = processorData?.allowed_tools?.length || 0
  const filterCount = processorData?.perception_pipeline?.length || 0
  const displayName = processorData?.name || label || 'LLM Unit'
  const config = processorData?.config || {}
  const modelName = config.model?.split('/').pop() || config.model

  return (
    <div className={clsx(
      'group relative flex flex-col w-[260px] rounded-xl border transition-all duration-300',
      'bg-ide-bg',
      selected ? clsx('border-2', activeBorder) : isEntry ? 'border-amber-500/50' : 'border-ide-border',
      awaitDependencies.length > 0 && 'border-ide-accent/30',
      nodeStatus ? `node-status--${nodeStatus}` : ''
    )}>
      <NodeEntryMark isEntry={isEntry} />

      {/* Handles */}
      <DynamicHandle type="target" position={Position.Left} id="left" nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border group-hover:bg-ide-accent transition-colors rounded-full" />
      <DynamicHandle type="target" position={Position.Top} id="top" nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border group-hover:bg-ide-accent transition-colors rounded-full" />

      {/* Layout Toggle - Top Right, hidden until hover */}
      <button
        onClick={(e) => { e.stopPropagation(); onCycleLayout(); }}
        className="absolute top-1 right-1 p-1 rounded-full text-white/20 hover:text-white/80 hover:bg-white/10 z-50 opacity-0 group-hover:opacity-100 transition-opacity"
        title="Cycle Layout (Grid -> Horizontal)"
      >
        <LayoutTemplate size={10} />
      </button>

      {/* Main Container */}
      <div className={clsx(
        "flex flex-col overflow-hidden rounded-xl transition-colors duration-300",
        awaitDependencies.length > 0 && "rounded-b-none"
      )}>

        {/* Header Bar: Icon, Type, Status */}
        <div className={clsx("flex items-center gap-3 px-3 py-2.5 border-b border-white/5 bg-gradient-to-r", bgGradient)}>
          <div className={clsx("flex-none", providerClass)}>
            {ProviderIcon ? <ProviderIcon size={20} /> : <Brain size={20} />}
          </div>

          <div className="flex-1 min-w-0">
            <div className="flex items-center gap-1.5 text-[10px] font-bold text-ide-muted tracking-wider uppercase mb-0.5">
              <Cpu size={10} />
              <span>Processor</span>
              {nodeTriggers.length > 0 && (
                <span className="flex items-center gap-0.5 text-yellow-400 bg-yellow-400/10 px-1 rounded-full text-[9px] border border-yellow-400/20 ml-auto">
                  <Zap size={8} fill="currentColor" /> {nodeTriggers.length}
                </span>
              )}
            </div>
            <div className="text-sm font-bold text-ide-text truncate leading-tight" title={displayName}>
              {displayName}
            </div>
          </div>
        </div>

        {/* Content Body */}
        <div className="p-3 bg-white/[0.02]">
          {/* Info Row: Provider & Model */}
          <div className="flex items-center justify-between mb-3 text-[11px]">
            <div className="flex items-center gap-1.5 truncate flex-1 mr-2">
              {providerDisplay && <span className={clsx("font-medium", providerClass)}>{providerDisplay}</span>}
              {modelName && <span className="text-ide-muted opacity-80 truncate bg-ide-surface px-1.5 py-0.5 rounded border border-white/5">{modelName}</span>}
            </div>
            <div className="flex flex-none items-center gap-1.5">
              <ModelControl {...modelPicker} compact />
            <ThinkingControl {...thinking} compact />
              <NodeOutputModeBadge
                isTerminal={isTerminal}
                framed={false}
                className={clsx("flex-none", isTerminal ? "text-purple-400" : "text-slate-400")}
                iconSize={12}
              />
            </div>
          </div>

          {/* Capabilities: one segmented bar so three categories keep the
              visual weight of a single box (Tools / Filters / Skills). */}
          <div className="flex divide-x divide-ide-border overflow-hidden rounded-lg border border-ide-border">
            <button
              type="button"
              onClick={onOpenToolSelector}
              className="nodrag nopan flex min-w-0 flex-1 cursor-pointer items-center justify-center gap-1 px-1 py-1.5 text-[11px] transition-colors hover:bg-amber-500/10"
              title="Open tool browser"
            >
              <Wrench size={11} className={toolCount > 0 ? 'text-amber-500/90' : 'text-ide-muted opacity-60'} />
              <span className={clsx('font-semibold', toolCount > 0 ? 'text-amber-500/90' : 'text-ide-muted opacity-60')}>{toolCount}</span>
              <span className="truncate text-[10px] text-ide-muted">Tools</span>
            </button>
            <button
              type="button"
              onClick={onOpenFilterSelector}
              className="nodrag nopan flex min-w-0 flex-1 cursor-pointer items-center justify-center gap-1 px-1 py-1.5 text-[11px] transition-colors hover:bg-indigo-500/10"
              title="Select Filters"
            >
              <Layers size={11} className={filterCount > 0 ? 'text-indigo-500/90' : 'text-ide-muted opacity-60'} />
              <span className={clsx('font-semibold', filterCount > 0 ? 'text-indigo-500/90' : 'text-ide-muted opacity-60')}>{filterCount}</span>
              <span className="truncate text-[10px] text-ide-muted">Filters</span>
            </button>
            <button
              type="button"
              onClick={onOpenSkillSelector}
              className="nodrag nopan flex min-w-0 flex-1 cursor-pointer items-center justify-center gap-1 px-1 py-1.5 text-[11px] transition-colors hover:bg-teal-500/10"
              title="Bind Skills"
            >
              <Sparkles size={11} className={skillCount > 0 ? 'text-teal-500/90' : 'text-ide-muted opacity-60'} />
              <span className={clsx('font-semibold', skillCount > 0 ? 'text-teal-500/90' : 'text-ide-muted opacity-60')}>{skillCount}</span>
              <span className="truncate text-[10px] text-ide-muted">Skills</span>
            </button>
          </div>
        </div>

      </div>

      {/* Await Section */}
      {awaitDependencies.length > 0 && (
        <div className={clsx("border-t rounded-b-xl overflow-hidden animate-in slide-in-from-top-2 duration-200", awaitBorder, awaitBackground)}>
          <div className={clsx("flex items-center gap-2 px-3 py-2 border-b text-[9px] font-bold uppercase tracking-wider opacity-90", awaitBorder, providerClass)}>
            <Clock size={10} className="fill-current opacity-50" />
            <span>Awaiting Signal</span>
            <span className={clsx("ml-auto px-1.5 py-0.5 rounded-full text-[9px]", activeBorder, "bg-white/5")}>{awaitDependencies.length}</span>
          </div>
          <div className="flex flex-col">
            {awaitDependencies.map((dep: any) => {
              const Icon = dep.icon
              return (
                <div key={dep.nodeId} className="group/item flex items-center gap-2 px-3 py-1.5 border-b border-white/5 last:border-0 hover:bg-white/5 transition-colors">
                  <div style={{ color: dep.color }} className="flex-none opacity-70 group-hover/item:opacity-100 transition-opacity">
                    <Icon size={12} />
                  </div>
                  <span className="text-[11px] text-ide-text opacity-70 group-hover/item:opacity-100 transition-opacity truncate flex-1 leading-tight">
                    {dep.label}
                  </span>
                </div>
              )
            })}
          </div>
        </div>
      )}

      {/* Output Handles */}
      <DynamicHandle type="source" position={Position.Right} id="right" nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border group-hover:bg-ide-accent transition-colors rounded-full" />
      <DynamicHandle type="source" position={Position.Bottom} id="bottom" nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border group-hover:bg-ide-accent transition-colors rounded-full" />
    </div>
  )
}

/**
 * Main LLMProcessor Component
 * Uses a Layout Strategy
 */
function LLMProcessor(props: LLMProcessorProps) {
  const { data, selected, id } = props
  const { processorId } = data
  const connectorProfileUseSiteContext = useMemo(() => {
    const candidate = data.connectorProfileUseSiteContext
    const normalizedProcessorId = typeof processorId === 'string' ? processorId.trim() : ''
    const aiInstanceId = typeof candidate?.aiInstanceId === 'string' ? candidate.aiInstanceId.trim() : ''
    const contextProcessorId = typeof candidate?.processorId === 'string' ? candidate.processorId.trim() : ''
    const contextNodeId = typeof candidate?.nodeId === 'string' ? candidate.nodeId.trim() : ''
    if (!normalizedProcessorId || !aiInstanceId || contextProcessorId !== normalizedProcessorId) return null
    if (contextNodeId && contextNodeId !== id) return null
    return {
      aiInstanceId,
      processorId: normalizedProcessorId,
      nodeId: contextNodeId || null,
    }
  }, [data.connectorProfileUseSiteContext, id, processorId])

  const [layoutMode, setLayoutMode] = useState<LayoutMode>('grid')

  // Store Selectors
  const nodeTriggers = useGraphStoreContext(
    (state) => (state as any).triggers.filter((t: Trigger) => t.config?.start_node_id === id),
    shallow
  ) as Trigger[]

  const cachedProcessor = useGraphStoreContext(
    (state) => (state as any).processors.find((p: Processor) => p.processor_id === processorId),
    shallow
  ) as Processor | undefined
  const processorRefreshVersion = useGraphStoreContext(
    (state) => (state as any).refreshTriggers?.processors ?? 0
  ) as number

  const nodeStatus = useGraphStoreContext((state) => (state as any).nodeStatuses[id])
  const openProcessorEditor = useGraphStoreContext((state) => (state as any).openProcessorEditor)

  const awaitDependenciesData = useGraphStoreContext(useCallback(
    (state) => (state as any).awaitDependencyMap?.[id] || EMPTY_AWAIT_DEPENDENCIES,
    [id]
  ))

  const [processorData, setProcessorData] = useState<Processor | null>(null)
  const [loadError, setLoadError] = useState<'deleted' | 'error' | null>(null)
  const processorDataRef = useRef<Processor | null>(null)
  // Normalized names of skills that actually exist in the catalog (session-cached
  // resource — one shared request no matter how many nodes are on the canvas).
  const [skillCatalogNames, setSkillCatalogNames] = useState<Set<string> | null>(null)

  useEffect(() => {
    processorDataRef.current = processorData
  }, [processorData])

  useEffect(() => {
    let cancelled = false
    loadAvailableSkillsCached()
      .then((catalog) => {
        if (cancelled) return
        setSkillCatalogNames(
          new Set(
            (catalog.skills || [])
              .map((skill) => normalizeProcessorSkillName(String(skill?.name || '')))
              .filter(Boolean),
          ),
        )
      })
      .catch(() => {
        if (!cancelled) setSkillCatalogNames(null)
      })
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    if (!processorId) {
      setProcessorData(null)
      setLoadError(null)
      return
    }

    if (cachedProcessor) {
      setProcessorData(cachedProcessor)
    }
    setLoadError(null)

    let cancelled = false
    apiClient
      .getProcessor(processorId)
      .then((data) => {
        if (cancelled) return
        setProcessorData(data as Processor)
        setLoadError(null)
      })
      .catch((error: { response?: { status?: number } }) => {
        if (cancelled) return
        if (error.response?.status === 404) {
          setLoadError('deleted')
        } else {
          setLoadError('error')
        }
      })

    return () => {
      cancelled = true
    }
  }, [processorId, cachedProcessor, processorRefreshVersion])

  const awaitDependencies = useMemo(() => {
    return awaitDependenciesData.map((dep: any) => {
      const meta = NODE_TYPE_META[dep.nodeType] || NODE_TYPE_META.default
      return { ...dep, icon: meta.icon, color: meta.color }
    })
  }, [awaitDependenciesData])

  const config = processorData?.config || {}
  const { providerDisplay, providerClass, ProviderIcon, bgGradient, activeBorder, awaitBackground, awaitBorder } =
    useMemo(() => providerNodeInfo(config.provider), [config.provider])

  const handleCycleLayout = useCallback(() => {
    setLayoutMode(current => {
      if (current === 'grid') return 'horizontal'
      if (current === 'horizontal') return 'vertical'
      return 'grid'
    })
  }, [])

  // Open only the target binding modal (no ProcessorEditor behind it).
  // Falls back to the editor while the processor snapshot is still loading.
  const openProcessorQuickAction = useCallback((action: 'tools' | 'filters' | 'skills', event: SyntheticEvent) => {
    event.stopPropagation()
    if (!processorId) return
    const snapshot = processorDataRef.current
    if (!snapshot) {
      openProcessorEditor(
        processorId,
        connectorProfileUseSiteContext ? { connectorProfileUseSiteContext } : undefined,
      )
      return
    }
    const quickBindingSnapshot = {
      processor_id: processorId,
      name: snapshot.name,
      config: (snapshot.config || {}) as Record<string, unknown>,
      perception_pipeline: snapshot.perception_pipeline || [],
      allowed_tools: snapshot.allowed_tools || [],
      connectorProfileUseSiteContext,
    }
    if (action === 'tools') {
      openProcessorToolBinding(quickBindingSnapshot)
    } else if (action === 'skills') {
      openProcessorSkillBinding(quickBindingSnapshot)
    } else {
      void openProcessorFilterBinding(quickBindingSnapshot)
    }
  }, [connectorProfileUseSiteContext, openProcessorEditor, processorId])

  const handleOpenToolSelector = useCallback((event: SyntheticEvent) => {
    openProcessorQuickAction('tools', event)
  }, [openProcessorQuickAction])

  const handleOpenFilterSelector = useCallback((event: SyntheticEvent) => {
    openProcessorQuickAction('filters', event)
  }, [openProcessorQuickAction])

  const handleOpenSkillSelector = useCallback((event: SyntheticEvent) => {
    openProcessorQuickAction('skills', event)
  }, [openProcessorQuickAction])

  // Persist a reasoning change from the node's thinking control.
  // Optimistic local update first, then PUT the merged config; revert on failure.
  const handleSaveReasoning = useCallback(async (nextReasoning: ReasoningValue) => {
    if (!processorId) return
    const baseConfig = (processorDataRef.current?.config || {}) as LLMConfig
    const nextConfig = withProcessorReasoning(baseConfig, nextReasoning)
    setProcessorData((prev) => (prev ? { ...prev, config: nextConfig } : prev))
    try {
      await apiClient.updateProcessor(processorId, { config: nextConfig as Record<string, unknown> })
    } catch {
      setProcessorData((prev) =>
        prev?.config === nextConfig ? { ...prev, config: baseConfig } : prev,
      )
    }
  }, [processorId])

  // Persist a model pick from the node's model control. Mirrors the editor's
  // KAIT-gateway wire contract: upstream_model + derived kait/{provider}/{model}.
  const handleSaveModel = useCallback(async (modelId: string) => {
    if (!processorId) return
    const baseConfig = (processorDataRef.current?.config || {}) as LLMConfig
    const isKait = String(baseConfig.provider || '') === 'kait'
    const prevModel = baseConfig.model
    const prevUpstreamModel = baseConfig.upstream_model
    const nextConfig: LLMConfig = isKait
      ? {
          ...baseConfig,
          upstream_model: modelId,
          model: modelId ? `kait/${baseConfig.upstream_provider || ''}/${modelId}` : '',
        }
      : { ...baseConfig, model: modelId }
    setProcessorData((prev) => (prev ? { ...prev, config: nextConfig } : prev))
    try {
      await apiClient.updateProcessor(processorId, { config: nextConfig as Record<string, unknown> })
    } catch {
      setProcessorData((prev) =>
        prev
          ? { ...prev, config: { ...(prev.config || {}), model: prevModel, upstream_model: prevUpstreamModel } }
          : prev,
      )
    }
  }, [processorId])

  const cfg = (processorData?.config || {}) as LLMConfig
  const isKaitProvider = String(cfg.provider || '') === 'kait'
  const thinkingProps: ThinkingProps = {
    provider: isKaitProvider ? cfg.upstream_provider : cfg.provider,
    model: isKaitProvider ? cfg.upstream_model : cfg.model,
    authMode: cfg.auth_mode ?? null,
    reasoning: processorReasoning(cfg),
    accentColorClass: providerClass || 'text-ide-accent',
    onChange: handleSaveReasoning,
  }
  const modelPickerProps: ModelPickerProps = {
    provider: thinkingProps.provider,
    model: thinkingProps.model,
    authMode: thinkingProps.authMode,
    accentColorClass: thinkingProps.accentColorClass,
    onSelect: handleSaveModel,
  }

  // Bound-skill count. Counting the raw allowed_skills list overstates the
  // surface: bindings to deleted/renamed skills linger in config, and the
  // backend keeps enabled=true while the list is non-empty. Count the same
  // thing the skill modal shows — allowed ∩ available catalog — falling back
  // to the raw length until the (session-cached) catalog resolves.
  const skillProfile = getProcessorSkillProfile(cfg as Record<string, unknown>)
  const skillCount = useMemo(() => {
    if (!skillProfile.enabled) return 0
    const allowed = skillProfile.allowed_skills || []
    if (!skillCatalogNames) return allowed.length
    // Legacy all-skills surface: enabled=true with an empty allowlist.
    if (allowed.length === 0) return skillCatalogNames.size
    return allowed.filter((name) => skillCatalogNames.has(normalizeProcessorSkillName(name))).length
  }, [skillProfile.enabled, skillProfile.allowed_skills, skillCatalogNames])

  const layoutProps: LayoutProps = {
    id, data, processorData, nodeTriggers, nodeStatus, selected,
    providerInfo: { providerDisplay, providerClass, ProviderIcon, bgGradient, activeBorder, awaitBackground, awaitBorder },
    thinking: thinkingProps,
    modelPicker: modelPickerProps,
    awaitDependencies,
    onCycleLayout: handleCycleLayout,
    onOpenToolSelector: handleOpenToolSelector,
    onOpenFilterSelector: handleOpenFilterSelector,
    onOpenSkillSelector: handleOpenSkillSelector,
    skillCount,
  }

  // Error State Layout
  if (loadError === 'deleted') {
    return (
      <div className={clsx("min-w-[200px] rounded-lg border border-red-500/30 bg-red-900/10 p-4", selected && "ring-2 ring-red-500/50")}>
        <DynamicHandle type="target" position={Position.Top} nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border hover:bg-ide-accent transition-colors rounded-full" />
        <DynamicHandle type="target" position={Position.Left} id="left" nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border hover:bg-ide-accent transition-colors rounded-full" />
        <div className="flex items-center gap-3 text-red-300">
          <AlertTriangle size={20} />
          <div>
            <div className="font-bold text-sm">DELETED</div>
            <div className="text-xs opacity-70">Processor not found</div>
          </div>
        </div>
        <DynamicHandle type="source" position={Position.Bottom} nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border hover:bg-ide-accent transition-colors rounded-full" />
        <DynamicHandle type="source" position={Position.Right} id="right" nodeId={id} className="w-6 h-6 p-[6px] bg-clip-content bg-ide-border hover:bg-ide-accent transition-colors rounded-full" />
      </div>
    )
  }

  // Layout Switch
  switch (layoutMode) {
    case 'vertical':
      return <LLMProcessorVertical {...layoutProps} />
    case 'horizontal':
      return <LLMProcessorHorizontal {...layoutProps} />
    case 'grid':
    default:
      return <LLMProcessorGrid {...layoutProps} />
  }
}

function arePropsEqual(prev: LLMProcessorProps, next: LLMProcessorProps) {
  if (prev.id !== next.id) return false
  if (prev.selected !== next.selected) return false

  const prevData = prev.data
  const nextData = next.data

  if (prevData.label !== nextData.label) return false
  if (prevData.isEntry !== nextData.isEntry) return false
  if (prevData.isTerminal !== nextData.isTerminal) return false
  if (prevData.processorId !== nextData.processorId) return false
  if (JSON.stringify(prevData.responseSegments) !== JSON.stringify(nextData.responseSegments)) return false

  return true
}

export default memo(LLMProcessor, arePropsEqual)
