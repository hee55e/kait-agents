/**
 * MinimalStyle - Compact thinking indicator
 */
import { memo, useState } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import clsx from 'clsx'
import { cognitiveTone } from '../common/cognitiveTone'
import { extractThinkingText } from '../../utils/thinkingContent'

import FoldingTraceIcon from './FoldingTraceIcon'
import { useReasoningTranslation } from './useReasoningTranslation'
import { ReasoningTranslationControls } from './ReasoningTranslationControls'

/** Thinking block data */
export interface ThinkingBlock {
  content?: string
  [key: string]: unknown
}

/** Component props */
export interface MinimalStyleProps {
  block: ThinkingBlock
  isActive?: boolean
}

function MinimalStyle({ block, isActive }: MinimalStyleProps) {
  const [expanded, setExpanded] = useState(false)
  const rawContent = extractThinkingText(block.content)
  const projection = useReasoningTranslation(rawContent, !isActive)

  if (isActive) {
    return (
      <div className="py-1.5 min-w-0">
        <button
          onClick={() => setExpanded(!expanded)}
          className={clsx('flex w-full min-w-0 items-start gap-2 text-xs text-ide-muted transition-colors', cognitiveTone.interactiveText)}
        >
          <span className="chat-thinking-minimal__icon chat-thinking-minimal__icon--active mt-0.5" aria-hidden="true">
            <FoldingTraceIcon state="active" size={15} testId="thinking-minimal-folding-trace-active" />
          </span>
          <div className="flex-1 min-w-0 text-left">
            <div className={clsx('text-xs font-medium', cognitiveTone.headingText)}>Thinking</div>
            <div className="mt-0.5 text-[11px] text-ide-muted truncate">processing...</div>
          </div>
          {expanded ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
        </button>

        <ReasoningTranslationControls projection={projection} />
      {expanded && rawContent && (
          <pre className={clsx('mt-2 ml-5 max-h-40 overflow-auto whitespace-pre-wrap rounded p-2 font-mono text-[10px]', cognitiveTone.rawPanel)}>
            {projection.display}
          </pre>
        )}
      </div>
    )
  }

  return (
    <div className="py-1 min-w-0">
      <button
        onClick={() => setExpanded(!expanded)}
        className={clsx('flex w-full min-w-0 items-center gap-2 text-xs transition-colors', cognitiveTone.interactiveText)}
      >
        <span className="chat-thinking-minimal__icon chat-thinking-minimal__icon--completed" aria-hidden="true">
          <FoldingTraceIcon state="completed" size={14} testId="thinking-minimal-folding-trace-completed" />
        </span>
        <span className="flex-1 text-left truncate">Thought process</span>
        {expanded ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
      </button>

      <ReasoningTranslationControls projection={projection} />
      {expanded && rawContent && (
        <pre className={clsx('mt-2 ml-5 max-h-40 overflow-auto whitespace-pre-wrap rounded p-2 font-mono text-[10px]', cognitiveTone.rawPanel)}>
          {projection.display}
        </pre>
      )}
    </div>
  )
}

export default memo(MinimalStyle)
