/**
 * PerceptionLog DetailedStyle - Always-expanded full cognitive state view
 */
import { memo } from 'react'
import { Brain } from 'lucide-react'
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
export interface DetailedStyleProps {
  block: PerceptionLogBlock
}

function DetailedStyle({ block }: DetailedStyleProps) {
  const state = block.cognitiveState

  if (!state) {
    return (
      <div className={clsx('rounded-lg border px-3 py-2', cognitiveTone.rawPanel)}>
        <div className="flex items-center gap-2 text-xs">
          <Brain size={14} />
          <span>No cognitive state</span>
        </div>
      </div>
    )
  }

  return (
    <div className={clsx('rounded-lg border px-3 py-2', cognitiveTone.rawPanel)}>
      <div className="mb-2 flex items-center gap-2 text-xs text-ide-accent">
        <Brain size={14} />
        <span className="font-medium">Cognitive State</span>
      </div>
      <div className={clsx('rounded p-3 text-xs space-y-2', cognitiveTone.panel)}>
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
    </div>
  )
}

export default memo(DetailedStyle)
