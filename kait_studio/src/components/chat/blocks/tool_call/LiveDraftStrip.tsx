/**
 * Shared live draft strip: the growing text of a streaming tool argument.
 *
 * Renders plain code text with an auto-following scroll, an identity label, and
 * a live meter. Every tool that streams a body field uses this shell so scroll
 * and measurement behaviour stay identical across surfaces; only the label and
 * meter differ per tool.
 *
 * Deliberately NOT a diff and never a result: it mirrors the backend's streamed
 * argument facts and nothing else (see liveEditDiffStreaming.test.ts).
 */
import { useEffect, useRef } from 'react'
import clsx from 'clsx'

export interface LiveDraftStripProps {
  text: string
  /** Left identity (file name, artifact title). */
  label?: string | null
  /** Tooltip for the label when the full value is longer (e.g. a full path). */
  labelTitle?: string | null
  /** Right chip: the live meter, e.g. `+42`. */
  meter?: string | null
  maxHeightClassName?: string
  testId?: string
}

export function LiveDraftStrip({
  text,
  label,
  labelTitle,
  meter,
  maxHeightClassName = 'max-h-48',
  testId = 'live-draft-strip',
}: LiveDraftStripProps) {
  const scrollRef = useRef<HTMLPreElement | null>(null)

  useEffect(() => {
    const node = scrollRef.current
    if (node) node.scrollTop = node.scrollHeight
  }, [text.length])

  return (
    <div
      className="mt-1.5 min-w-0 overflow-hidden rounded-md border border-ide-border/50"
      data-testid={testId}
    >
      {(label || meter) && (
        <div className="flex min-w-0 items-center gap-2 border-b border-ide-border/40 px-2 py-1">
          {label ? (
            <span
              className="min-w-0 truncate font-mono text-[10.5px] text-ide-muted"
              title={labelTitle || label}
            >
              {label}
            </span>
          ) : null}
          {meter ? (
            <span className="ml-auto inline-flex shrink-0 items-center rounded-sm px-0.5 py-0 font-mono text-[9px] leading-none font-semibold tabular-nums text-[var(--status-success-text)]">
              {meter}
            </span>
          ) : null}
        </div>
      )}
      <pre
        ref={scrollRef}
        className={clsx(
          'overflow-auto whitespace-pre-wrap break-words px-2 py-1.5 font-mono text-[11px] leading-[1.5]',
          maxHeightClassName
        )}
      >
        {text}
      </pre>
    </div>
  )
}

export default LiveDraftStrip
