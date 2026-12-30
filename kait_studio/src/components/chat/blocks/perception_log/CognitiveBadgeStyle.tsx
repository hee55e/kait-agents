/**
 * PerceptionLog CognitiveBadgeStyle - Compact badge with expandable details
 */
import { memo, useState, type Dispatch, type SetStateAction } from 'react'
import { Brain, ChevronDown, ChevronRight } from 'lucide-react'
import clsx from 'clsx'
import { cognitiveTone } from '../common/cognitiveTone'

/** Cognitive state data */
export interface CognitiveState {
  primary_intent?: string
  confidence: number
  history_stretching_factor?: number
  multimodal_priority_boost?: boolean
  temporal_keywords?: string[]
  primed_tools?: string[]
}

/** Perception log block data */
export interface PerceptionLogBlock {
  cognitiveState?: CognitiveState
  [key: string]: unknown
}

/** Component props */
export interface CognitiveBadgeStyleProps {
  block: PerceptionLogBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

function CognitiveBadgeStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: CognitiveBadgeStyleProps) {
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded

  const state = block.cognitiveState

  return (
    <div className={clsx('rounded-lg border px-3 py-2', cognitiveTone.rawPanel)}>
      <button
        onClick={() => setExpanded(!expanded)}
        className={clsx('flex items-center gap-2 text-xs', cognitiveTone.interactiveText)}
      >
        <Brain size={14} />
        <span className="font-medium">Cognitive State</span>
        {state?.primary_intent && (
          <span className={clsx('rounded-full px-1.5 py-0.5 text-[10px]', cognitiveTone.badge)}>
            {state.primary_intent}
          </span>
        )}
        {state?.history_stretching_factor && state.history_stretching_factor > 1 && (
          <span className="px-1.5 py-0.5 rounded-full text-[10px] bg-blue-500/20 text-blue-300">
            ×{state.history_stretching_factor.toFixed(1)}
          </span>
        )}
        {state?.primed_tools && state.primed_tools.length > 0 && (
          <span className="px-1.5 py-0.5 rounded-full text-[10px] bg-green-500/20 text-green-300">
            {state.primed_tools.length} tool{state.primed_tools.length > 1 ? 's' : ''} primed
          </span>
        )}
        {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
      </button>
      {expanded && state && (
        <div className={clsx('mt-2 rounded p-3 text-xs space-y-2', cognitiveTone.panel)}>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <span className="text-ide-muted">Intent:</span>
              <span className="ml-2 text-ide-accent">{state.primary_intent}</span>
            </div>
            <div>
              <span className="text-ide-muted">Confidence:</span>
              <span className="ml-2 text-ide-accent">
                {(state.confidence * 100).toFixed(0)}%
              </span>
            </div>
            {state.history_stretching_factor && state.history_stretching_factor > 1 && (
              <div>
                <span className="text-ide-muted">History Stretch:</span>
                <span className="ml-2 text-blue-300">
                  ×{state.history_stretching_factor.toFixed(1)}
                </span>
              </div>
            )}
            {state.multimodal_priority_boost && (
              <div>
                <span className="text-ide-muted">Multimodal:</span>
                <span className="ml-2 text-green-300">Priority Boosted</span>
              </div>
            )}
          </div>
          {state.temporal_keywords && state.temporal_keywords.length > 0 && (
            <div>
              <span className="text-ide-muted">Temporal Keywords:</span>
              <div className="flex flex-wrap gap-1 mt-1">
                {state.temporal_keywords.map((kw, i) => (
                  <span
                    key={i}
                    className="px-1.5 py-0.5 rounded bg-blue-500/20 text-blue-300 text-[10px]"
                  >
                    {kw}
                  </span>
                ))}
              </div>
            </div>
          )}
          {state.primed_tools && state.primed_tools.length > 0 && (
            <div>
              <span className="text-ide-muted">Primed Tools:</span>
              <div className="flex flex-wrap gap-1 mt-1">
                {state.primed_tools.map((tool, i) => (
                  <span
                    key={i}
                    className="px-1.5 py-0.5 rounded bg-green-500/20 text-green-300 text-[10px]"
                  >
                    {tool}
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

export default memo(CognitiveBadgeStyle)
