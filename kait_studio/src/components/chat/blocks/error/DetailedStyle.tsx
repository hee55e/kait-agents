/**
 * Error DetailedStyle - Compact marker with one expandable diagnostic surface.
 */
import { memo, useMemo, useState, type Dispatch, type SetStateAction } from 'react'
import { AlertTriangle, ChevronDown, ChevronRight } from 'lucide-react'
import { useTranslation } from '../../../../locales'

/** Error block data */
export interface ErrorBlock {
  content?: string
  errorType?: string
  processorName?: string
  processorType?: string
  step?: number
  line?: number
  nodeId?: string
  targetPipelineId?: string
  traceback?: string
  timestamp?: string
  source?: string
  diagnostics?: unknown
  details?: unknown
  context?: unknown
  [key: string]: unknown
}

/** Component props */
export interface DetailedStyleProps {
  block: ErrorBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

const DETAIL_KEYS = [
  'source',
  'timestamp',
  'processorName',
  'processorType',
  'step',
  'line',
  'nodeId',
  'targetPipelineId',
  'diagnostics',
  'details',
  'context',
] as const

function normalizeText(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed || null
}

function stringifyDetailPayload(block: ErrorBlock): string | null {
  const payload: Record<string, unknown> = {}
  DETAIL_KEYS.forEach((key) => {
    const value = block[key]
    if (value !== undefined && value !== null && value !== '') {
      payload[key] = value
    }
  })

  if (block.traceback) {
    payload.traceback = block.traceback
  }

  if (Object.keys(payload).length === 0) return null

  const seen = new WeakSet<object>()
  try {
    return JSON.stringify(
      payload,
      (_key, value) => {
        if (value && typeof value === 'object') {
          if (seen.has(value)) return '[circular]'
          seen.add(value)
        }
        return value
      },
      2
    )
  } catch {
    return String(payload)
  }
}

function DetailedStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: DetailedStyleProps) {
  const { t } = useTranslation()
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded
  const rawMessage = normalizeText(block.content) || 'Unknown error'
  const detailPayload = useMemo(() => stringifyDetailPayload(block), [block])
  const errorType = normalizeText(block.errorType)
  const needsProcessorSetup = errorType === 'pipeline_no_processor'
  // The engine sends this failure as a Korean sentence with a stable error_type.
  // Show the sentence in the reader's locale instead of the engine's language.
  const message = needsProcessorSetup ? t('chat.message.pipelineNoProcessorBody') : rawMessage

  return (
    <div className="text-xs" role="alert">
      <button
        type="button"
        onClick={() => setExpanded(!expanded)}
        className="group flex w-full min-w-0 items-center gap-2 rounded-md px-1.5 py-1 text-left text-ide-muted transition-colors hover:bg-ide-error/[0.045] hover:text-ide-error focus:outline-none focus-visible:ring-2 focus-visible:ring-ide-error/40"
        aria-expanded={expanded}
        aria-label={expanded ? 'Hide error details' : 'Show error details'}
      >
        <AlertTriangle size={13} className="flex-shrink-0 text-ide-error/80" aria-hidden="true" />
        <span className="min-w-0 flex-1 truncate text-[12px] leading-5">{message}</span>
        {errorType && !needsProcessorSetup ? (
          <span className="max-w-[42%] flex-shrink-0 truncate text-[10px] text-ide-error/75">
            {errorType}
          </span>
        ) : null}
        {expanded ? (
          <ChevronDown size={12} className="flex-shrink-0" aria-hidden="true" />
        ) : (
          <ChevronRight size={12} className="flex-shrink-0 opacity-60 group-hover:opacity-100" aria-hidden="true" />
        )}
      </button>

      {needsProcessorSetup ? (
        <div className="ml-5 mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] leading-5 text-ide-muted">
          <span>{t('chat.message.pipelineNoProcessorHint')}</span>
          <a
            href="?onboarding=1"
            className="text-ide-accent underline underline-offset-2 hover:opacity-80"
          >
            {t('signupOnboarding.reopen')}
          </a>
        </div>
      ) : null}

      {expanded ? (
        <div className="ml-5 mt-1 space-y-2 border-l border-ide-error/20 pl-3 pb-1">
          {block.traceback ? (
            <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded border border-ide-border/35 bg-ide-bg/40 p-2 font-mono text-[11px] leading-5">
              {block.traceback}
            </pre>
          ) : null}
          {detailPayload ? (
            <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded border border-ide-border/35 bg-ide-bg/40 p-2 font-mono text-[11px] leading-5 text-ide-muted">
              {detailPayload}
            </pre>
          ) : (
            <div className="text-[11px] leading-5 text-ide-muted">No additional diagnostic details.</div>
          )}
        </div>
      ) : null}
    </div>
  )
}

export default memo(DetailedStyle)
