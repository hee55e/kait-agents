/**
 * DynamicStyle - Thinking block with a compact reasoning preview
 */
import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type ReactNode,
  type SetStateAction,
} from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import clsx from 'clsx'
import { extractThinkingPhases } from './phaseParser'
import { cognitiveTone } from '../common/cognitiveTone'
import { extractThinkingText } from '../../utils/thinkingContent'
import MarkdownRenderer from '../../../common/MarkdownRenderer'
import { useTranslation, type TranslationKey } from '../../../../locales'
import { areChatBlocksRenderEquivalent } from '../../../../utils/chatBlockIdentity'

import FoldingTraceIcon from './FoldingTraceIcon'
import { useReasoningTranslation } from './useReasoningTranslation'
import { ReasoningTranslationControls } from './ReasoningTranslationControls'

/** Thinking block data */
export interface ThinkingBlock {
  content?: string
  [key: string]: unknown
}

/** Component props */
export interface DynamicStyleProps {
  block: ThinkingBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
  isActive?: boolean
}

const thinkingKey = (suffix: string): TranslationKey => `toolSegments.thinking.${suffix}` as TranslationKey

function SmoothThinkingBody({ contentKey, children }: { contentKey: string; children: ReactNode }) {
  const contentRef = useRef<HTMLDivElement>(null)
  const [height, setHeight] = useState<number | null>(null)

  const commitMeasuredHeight = useCallback((nextHeight: number) => {
    if (!Number.isFinite(nextHeight) || nextHeight <= 0) return
    const roundedHeight = Math.ceil(nextHeight)
    setHeight((current) => current === roundedHeight ? current : roundedHeight)
  }, [])

  useLayoutEffect(() => {
    const node = contentRef.current
    if (!node) return
    commitMeasuredHeight(node.getBoundingClientRect().height || node.scrollHeight)
  }, [commitMeasuredHeight, contentKey])

  useEffect(() => {
    const node = contentRef.current
    if (!node || typeof ResizeObserver === 'undefined') return

    const observer = new ResizeObserver((entries) => {
      commitMeasuredHeight(entries[0]?.contentRect.height || node.scrollHeight)
    })
    observer.observe(node)
    return () => observer.disconnect()
  }, [commitMeasuredHeight])

  return (
    <div className="chat-thinking-stream__height" style={height === null ? undefined : { height }}>
      <div ref={contentRef} className="chat-thinking-stream__body">
        {children}
      </div>
    </div>
  )
}

function DynamicStyle({ block, expanded, setExpanded, isActive }: DynamicStyleProps) {
  const { t } = useTranslation()
  const rawContent = useMemo(
    () => extractThinkingText(block.content),
    [block.content]
  )
  const projection = useReasoningTranslation(rawContent, !isActive)
  const displayContent = projection.display
  const phases = useMemo(() => extractThinkingPhases(displayContent), [displayContent])

  // Model-authored headings preview the reasoning; they are not runtime steps.
  const latestPhase = phases[phases.length - 1] || ''
  const isExpanded = expanded ?? Boolean(isActive)
  const handleToggleExpanded = useCallback(() => {
    setExpanded?.((value) => !value)
  }, [setExpanded])

  if (isActive) {
    return (
      <section className="chat-thinking-stream" data-active="true">
        <button
          type="button"
          onClick={handleToggleExpanded}
          className="chat-thinking-stream__header"
          aria-expanded={isExpanded}
        >
          <span className="chat-thinking-stream__icon" aria-hidden="true">
            <FoldingTraceIcon state="active" size={15} testId="thinking-folding-trace-active" />
          </span>
          <span className={clsx('chat-thinking-stream__label', cognitiveTone.headingText)}>
            {t(thinkingKey('labels.active'))}
          </span>
          {!isExpanded && latestPhase && (
            <span className="chat-thinking-stream__summary">{latestPhase}</span>
          )}
          <span className="chat-thinking-stream__chevron" aria-hidden="true">
            {isExpanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
          </span>
        </button>

        <ReasoningTranslationControls projection={projection} />
        {isExpanded && (
          rawContent ? (
            <SmoothThinkingBody contentKey={displayContent}>
              <div
                className="chat-thinking-markdown chat-thinking-markdown--streaming chat-streaming-markdown chat-streaming-markdown--active"
                data-testid="thinking-markdown"
                data-streaming="true"
              >
                <MarkdownRenderer
                  content={displayContent}
                  disableCustomProfile
                  showLinkCards={false}
                  deferCodeHighlighting
                  manualCodeHighlighting
                  disableSemanticSections
                />
              </div>
            </SmoothThinkingBody>
          ) : (
            <div className="chat-thinking-stream__skeleton" aria-hidden="true">
              <span />
              <span />
            </div>
          )
        )}
      </section>
    )
  }

  return (
    <div className="py-1 min-w-0">
      <button
        type="button"
        onClick={handleToggleExpanded}
        aria-expanded={isExpanded}
        className={clsx('group flex w-full min-w-0 items-center gap-2 text-xs text-ide-muted transition-colors', cognitiveTone.interactiveText)}
      >
        <span className="chat-thinking-completed__icon" aria-hidden="true">
          <FoldingTraceIcon state="completed" size={14} testId="thinking-folding-trace-completed" />
        </span>
        <span className={cognitiveTone.headingText}>{t(thinkingKey('labels.completed'))}</span>
        <span className="ml-auto inline-flex items-center">
          {isExpanded ? (
            <ChevronDown size={10} className="" />
          ) : (
            <ChevronRight size={10} className="" />
          )}
        </span>
      </button>

      <ReasoningTranslationControls projection={projection} />
      {isExpanded && rawContent && (
        <div className="chat-thinking-panel chat-thinking-panel--completed">
          <div className="chat-thinking-markdown" data-testid="thinking-markdown">
            <MarkdownRenderer
              content={displayContent}
              disableCustomProfile
              showLinkCards={false}
              manualCodeHighlighting
              disableSemanticSections
            />
          </div>
        </div>
      )}
    </div>
  )
}

export default memo(DynamicStyle, (prev, next) => {
  if (prev.expanded !== next.expanded) return false
  if (prev.isActive !== next.isActive) return false
  if (Boolean(prev.setExpanded) !== Boolean(next.setExpanded)) return false
  if (prev.block === next.block) return true
  return areChatBlocksRenderEquivalent(prev.block, next.block)
})
