import {
  Component,
  memo,
  useMemo,
  useState,
  Suspense,
  type Dispatch,
  type SetStateAction,
  type ComponentType,
  type ErrorInfo,
  type ReactNode,
} from 'react'
import { AlertTriangle } from 'lucide-react'

// Registry-based rendering
import { segmentRegistry } from './blocks/registry/index'
import BlockSkeleton from './blocks/common/BlockSkeleton'
import { getInitialBlockExpandedState, shouldBlockRenderEagerly } from './utils/blockRenderPolicy'
import { areChatBlocksRenderEquivalent } from '../../utils/chatBlockIdentity'
import { ToolPolicyRenderScope } from './ToolPolicyRenderScope'
import { readManagedLoginOfferId, readManagedLoginSettlement } from './contracts/browserAuth'
import { ActiveBrowserLoginOffer } from './blocks/hitl_request/BrowserAuthCard'
import { useTranslation } from '../../locales'

const REACT_LAZY_TYPE = Symbol.for('react.lazy')
const BLOCK_FALLBACK_DEPTH_LIMIT = 3
const BLOCK_FALLBACK_ENTRY_LIMIT = 6
const BLOCK_FALLBACK_TEXT_LIMIT = 1800
const BLOCK_FALLBACK_JSON_LIMIT = 5000
const HITL_DECISION_BLOCK_TYPES = new Set(['hitl_request'])
const LIVE_POSITION_PROP_BLOCK_TYPES = new Set(['content', 'thinking', 'parallel_container'])

function isLazyTemplateComponent(template: unknown): boolean {
  return Boolean(
    template
    && typeof template === 'object'
    && (template as { $$typeof?: symbol }).$$typeof === REACT_LAZY_TYPE
  )
}

function normalizeBlockTypeForRegistry(value: unknown): string {
  return typeof value === 'string' && value.trim().length > 0 ? value.trim() : 'unknown'
}

function blockSupportsHitlDecisionProps(blockType: string): boolean {
  return HITL_DECISION_BLOCK_TYPES.has(blockType)
}

function blockUsesLivePositionProps(blockType: string): boolean {
  return LIVE_POSITION_PROP_BLOCK_TYPES.has(blockType)
}

function shouldCompareHitlDecisionHandler(prevBlock: BlockData, nextBlock: BlockData): boolean {
  return (
    blockSupportsHitlDecisionProps(normalizeBlockTypeForRegistry(prevBlock.type)) ||
    blockSupportsHitlDecisionProps(normalizeBlockTypeForRegistry(nextBlock.type))
  )
}

function didLivePositionRenderInputsChange(prevProps: BlockRendererProps, nextProps: BlockRendererProps): boolean {
  if (prevProps.isLast === nextProps.isLast && prevProps.isStreaming === nextProps.isStreaming) return false

  const prevBlockType = normalizeBlockTypeForRegistry(prevProps.block.type)
  const nextBlockType = normalizeBlockTypeForRegistry(nextProps.block.type)
  if (blockUsesLivePositionProps(prevBlockType) || blockUsesLivePositionProps(nextBlockType)) {
    return true
  }

  return shouldBlockRenderEagerly({
    block: prevProps.block,
    isLast: prevProps.isLast,
    isStreaming: prevProps.isStreaming,
  }) !== shouldBlockRenderEagerly({
    block: nextProps.block,
    isLast: nextProps.isLast,
    isStreaming: nextProps.isStreaming,
  })
}

function normalizeScalarText(value: unknown): string {
  if (typeof value === 'string') return value.trim()
  if (typeof value === 'number' || typeof value === 'boolean' || typeof value === 'bigint') return String(value)
  return ''
}

function appendUniqueLine(target: string[], value: string): void {
  const normalized = value.replace(/\s+$/g, '').trim()
  if (!normalized || target.includes(normalized)) return
  target.push(normalized)
}

function truncateFallbackText(value: string, maxLength = BLOCK_FALLBACK_TEXT_LIMIT): string {
  const normalized = value.trim()
  if (normalized.length <= maxLength) return normalized
  return `${normalized.slice(0, Math.max(0, maxLength - 1))}…`
}

function extractFallbackLinesFromValue(value: unknown, depth = 0): string[] {
  if (value === null || value === undefined || depth > BLOCK_FALLBACK_DEPTH_LIMIT) return []

  const scalar = normalizeScalarText(value)
  if (scalar) return [truncateFallbackText(scalar)]

  if (Array.isArray(value)) {
    const lines: string[] = []
    value.slice(0, BLOCK_FALLBACK_ENTRY_LIMIT).forEach((entry) => {
      extractFallbackLinesFromValue(entry, depth + 1).forEach((line) => appendUniqueLine(lines, line))
    })
    return lines.slice(0, BLOCK_FALLBACK_ENTRY_LIMIT)
  }

  if (typeof value !== 'object') return []

  const record = value as Record<string, unknown>
  const lines: string[] = []
  const preferredKeys = [
    'summary',
    'message',
    'statusMessage',
    'text',
    'content',
    'error_message',
    'error',
    'answer',
  ]
  preferredKeys.forEach((key) => {
    extractFallbackLinesFromValue(record[key], depth + 1).forEach((line) => appendUniqueLine(lines, line))
  })

  if (lines.length > 0) return lines.slice(0, BLOCK_FALLBACK_ENTRY_LIMIT)

  const nestedKeys = ['result', 'output', 'data', 'payload', 'response', 'value', 'items', 'matches', 'results']
  nestedKeys.forEach((key) => {
    extractFallbackLinesFromValue(record[key], depth + 1).forEach((line) => appendUniqueLine(lines, line))
  })

  return lines.slice(0, BLOCK_FALLBACK_ENTRY_LIMIT)
}

function resolveBlockLabel(block: BlockData): string {
  const type = normalizeScalarText(block.type) || 'segment'
  const toolName =
    normalizeScalarText(block.toolName) ||
    normalizeScalarText(block.tool_name) ||
    normalizeScalarText(block.name)
  if (!toolName) return type
  if (type === 'tool_call' || type === 'native_tool_call' || type === 'tool_output') return toolName
  return `${type} · ${toolName}`
}

function extractBlockFallbackText(block: BlockData): string {
  const lines: string[] = []
  const toolName =
    normalizeScalarText(block.toolName) ||
    normalizeScalarText(block.tool_name) ||
    normalizeScalarText(block.name)
  const status = normalizeScalarText(block.status)
  const directSummary = normalizeScalarText(block.summary) || normalizeScalarText(block.statusMessage)
  const directContent = normalizeScalarText(block.content)

  if (toolName) appendUniqueLine(lines, toolName)
  if (status) appendUniqueLine(lines, `status: ${status}`)
  if (directSummary) appendUniqueLine(lines, directSummary)
  if (directContent) appendUniqueLine(lines, directContent)

  ;[
    block.result,
    block.output,
    block.data,
    block.payload,
    block.response,
  ].forEach((candidate) => {
    extractFallbackLinesFromValue(candidate).forEach((line) => appendUniqueLine(lines, line))
  })

  return truncateFallbackText(lines.slice(0, BLOCK_FALLBACK_ENTRY_LIMIT).join('\n'))
}

function stringifyBlockForFallback(block: BlockData): string | null {
  const seen = new WeakSet<object>()
  try {
    const serialized = JSON.stringify(
      block,
      (_key, value) => {
        if (typeof value === 'bigint') return `${value.toString()}n`
        if (typeof value === 'function') return '[function]'
        if (typeof value === 'symbol') return String(value)
        if (typeof value === 'string' && value.length > 1200) {
          return `${value.slice(0, 1200)}… [${value.length} chars]`
        }
        if (value && typeof value === 'object') {
          if (seen.has(value)) return '[circular]'
          seen.add(value)
        }
        return value
      },
      2
    )
    if (!serialized || serialized === '{}') return null
    if (serialized.length <= BLOCK_FALLBACK_JSON_LIMIT) return serialized
    return `${serialized.slice(0, BLOCK_FALLBACK_JSON_LIMIT)}\n… [truncated]`
  } catch {
    return null
  }
}

function summarizeBlockForLog(block: BlockData): Record<string, unknown> {
  const summary: Record<string, unknown> = {
    type: normalizeScalarText(block.type) || 'unknown',
    label: resolveBlockLabel(block),
    hasResult: block.result !== undefined,
    hasContent: normalizeScalarText(block.content).length > 0,
  }
  const status = normalizeScalarText(block.status)
  const renderSlot = normalizeScalarText(block.renderSlot) || normalizeScalarText(block.render_slot)
  if (status) summary.status = status
  if (renderSlot) summary.renderSlot = renderSlot
  return summary
}

function BlockRenderFallback({ block, reason }: { block: BlockData; reason?: string }) {
  const label = resolveBlockLabel(block)
  const previewText = extractBlockFallbackText(block)
  const rawJson = stringifyBlockForFallback(block)

  return (
    <section
      role="alert"
      data-testid="chat-block-render-fallback"
      className="my-1 rounded-lg border border-amber-400/25 bg-amber-500/[0.055] px-3 py-2 text-xs"
    >
      <div className="flex min-w-0 items-start gap-2">
        <span className="mt-0.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-amber-400/25 bg-amber-400/10 text-amber-200">
          <AlertTriangle size={12} aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            <span className="font-medium text-amber-100">Segment display fallback</span>
            <span className="max-w-full truncate rounded-full border border-amber-400/20 bg-amber-400/10 px-1.5 py-0.5 text-[10px] text-amber-100/85">
              {label}
            </span>
          </div>
          <div className="mt-0.5 text-[11px] leading-4 text-ide-muted">
            {reason || 'One chat segment could not be rendered, so its recoverable data is shown instead.'}
          </div>
        </div>
      </div>

      {previewText ? (
        <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap break-words rounded-md border p-2 font-mono text-[11px] leading-5">
          {previewText}
        </pre>
      ) : (
        <div className="mt-2 rounded-md border border-ide-border/35 px-2 py-1.5 text-[11px] text-ide-muted">
          No recoverable segment text was available.
        </div>
      )}

      {rawJson ? (
        <details className="mt-2 rounded-md border border-ide-border/35 px-2 py-1.5">
          <summary className="cursor-pointer text-[10px] uppercase tracking-wide text-ide-muted transition-colors hover:text-ide-text">
            Inspect raw segment
          </summary>
          <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words font-mono text-[10px] leading-4 text-ide-muted">
            {rawJson}
          </pre>
        </details>
      ) : null}
    </section>
  )
}

interface BlockRenderBoundaryProps {
  block: BlockData
  children: ReactNode
}

interface BlockRenderBoundaryState {
  hasError: boolean
}

class BlockRenderBoundary extends Component<BlockRenderBoundaryProps, BlockRenderBoundaryState> {
  state: BlockRenderBoundaryState = {
    hasError: false,
  }

  static getDerivedStateFromError(): BlockRenderBoundaryState {
    return { hasError: true }
  }

  componentDidCatch(error: unknown, info: ErrorInfo): void {
    console.error('[BlockRenderer] Segment render failed:', {
      error,
      componentStack: info.componentStack,
      block: summarizeBlockForLog(this.props.block),
    })
  }

  componentDidUpdate(prevProps: BlockRenderBoundaryProps): void {
    if (!this.state.hasError) return
    if (!areChatBlocksRenderEquivalent(prevProps.block, this.props.block)) {
      this.setState({ hasError: false })
    }
  }

  render(): ReactNode {
    if (this.state.hasError) {
      return <BlockRenderFallback block={this.props.block} />
    }
    return this.props.children
  }
}

/** Block data */
export interface BlockData {
  type: string
  [key: string]: unknown
}

/** Common props passed to block templates */
export interface BlockTemplateProps {
  block: BlockData
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
  isLast?: boolean
  isStreaming?: boolean
  isActive?: boolean
  onInlineHitlDecision?: (decision: string, data?: Record<string, unknown>) => void
  onApprove?: (decision: string, data?: Record<string, unknown>) => void
  sessionId?: string | null
  onReject?: (decision: string, data?: Record<string, unknown>) => void
}

/** Component props */
export interface BlockRendererProps {
  block: BlockData
  isLast?: boolean
  isStreaming?: boolean
  onInlineHitlDecision?: (decision: string, data?: Record<string, unknown>) => void
  sessionId?: string | null
}

/**
 * BlockRenderer - Universal block renderer using Segment Template Registry
 *
 * Performance optimizations:
 * - Critical first-paint content stays eager
 * - Active streaming thinking stays eager while historical thinking is deferred
 * - Lazy segment templates are always protected by Suspense, even when stream-critical
 * - Other types use lazy loading with Suspense fallback
 * - Optional chat block prewarm is post-paint and opt-in so startup stays light
 * - Every template is isolated by a block-level boundary so a bad segment cannot
 *   collapse the entire assistant message.
 *
 * Supported block types (from registry manifests):
 * - thinking: Dynamic/Minimal thinking process display (active streaming eager)
 * - content: Markdown rendering with streaming cursor (eager)
 * - processor_start: Processor status indicator
 * - tool_call: UTCP tool execution (default/media/cancelled)
 * - hitl_request: Human-in-the-loop approval (inline)
 * - error: Error display (detailed/minimal)
 * - native_tool_call: Native provider tools (google_search/code_execution/default)
 * - perception_log: Cognitive state debug display
 * - visual_block: UVIP visual components
 */
function ManagedLoginReceipt({ status }: { status: 'verified' | 'cancelled' }) {
  const ko = useTranslation().locale === 'ko'
  return <section className="my-2 w-full max-w-[368px] rounded-2xl bg-ide-panel p-4 text-sm text-ide-text" aria-label={ko ? 'GitHub 로그인' : 'GitHub sign-in'}>
    <p role="status" className="m-0 font-semibold">{status === 'verified'
      ? (ko ? 'GitHub 로그인 확인됨' : 'GitHub sign-in verified')
      : (ko ? 'GitHub 로그인 요청 종료' : 'GitHub sign-in request ended')}</p>
  </section>
}
function BlockRenderer({ block, isLast, isStreaming, onInlineHitlDecision, sessionId }: BlockRendererProps) {
  const blockType = normalizeBlockTypeForRegistry(block.type)
  const shouldRenderEagerly = useMemo(
    () => shouldBlockRenderEagerly({ block, isLast, isStreaming }),
    [block, isLast, isStreaming]
  )
  const isActiveThinking = blockType === 'thinking' && Boolean(isLast && isStreaming)
  const [expansionState, setExpansionState] = useState(() => ({
    expanded: getInitialBlockExpandedState({ block, isLast, isStreaming }),
    isActiveThinking,
  }))

  let expanded = expansionState.expanded
  if (isActiveThinking !== expansionState.isActiveThinking) {
    // Expansion state belongs to BlockRenderer. Reset it during the guarded prop-state
    // transition so a completed Thinking body never commits one stale expanded frame.
    expanded = isActiveThinking
    setExpansionState({ expanded, isActiveThinking })
  }

  const setExpanded: Dispatch<SetStateAction<boolean>> = (nextExpanded) => {
    setExpansionState((current) => ({
      ...current,
      expanded: typeof nextExpanded === 'function'
        ? nextExpanded(current.expanded)
        : nextExpanded,
    }))
  }

  const supportsHitlDecision = blockSupportsHitlDecisionProps(blockType)
  const usesLivePositionProps = blockUsesLivePositionProps(blockType)

  // Common props passed to templates. Keep block-local expansion universal, but avoid
  // pushing HITL and live-position churn into segment templates that do not consume it.
  const commonProps: BlockTemplateProps = {
    block,
    expanded,
    setExpanded,
    ...(usesLivePositionProps ? {
      isLast,
      isStreaming,
    } : {}),
    ...(blockType === 'thinking' ? {
      isActive: isActiveThinking,
    } : {}),
    ...(supportsHitlDecision ? {
      onInlineHitlDecision,
      // For HITL blocks
      onApprove: onInlineHitlDecision,
      onReject: onInlineHitlDecision,
    } : {}),
  }

  const tool = block as { toolName?: unknown; result?: unknown }
  const loginOfferId = blockType === 'tool_call' || blockType === 'native_tool_call'
    ? readManagedLoginOfferId(tool.toolName, tool.result) : undefined
  if (loginOfferId && sessionId) return <ActiveBrowserLoginOffer key={`${sessionId}:${loginOfferId}`} sessionId={sessionId} requestId={loginOfferId} />
  const loginReceipt = blockType === 'tool_call' || blockType === 'native_tool_call'
    ? readManagedLoginSettlement(tool.toolName, tool.result) : undefined
  if (loginReceipt) return <ManagedLoginReceipt status={loginReceipt} />
  const hasType = segmentRegistry.hasType(blockType)
  if (!hasType && process.env.NODE_ENV === 'development') {
    console.warn(`[BlockRenderer] Unknown block type: ${blockType}`)
  }

  let Template: ComponentType<BlockTemplateProps>
  try {
    Template = segmentRegistry.getTemplate(blockType, block) as ComponentType<BlockTemplateProps>
  } catch (error) {
    console.error('[BlockRenderer] Failed to resolve segment template:', {
      error,
      block: summarizeBlockForLog(block),
    })
    return <BlockRenderFallback block={block} reason="The segment template could not be resolved." />
  }

  const requiresSuspense = !shouldRenderEagerly || isLazyTemplateComponent(Template)
  const renderedTemplate = !requiresSuspense
    ? <Template {...commonProps} sessionId={sessionId} />
    : (
      <Suspense fallback={<BlockSkeleton type={block.type} />}>
        <Template {...commonProps} sessionId={sessionId} />
      </Suspense>
    )

  return (
    <BlockRenderBoundary block={block}>
      <ToolPolicyRenderScope block={block} sessionId={sessionId}>
        {renderedTemplate}
      </ToolPolicyRenderScope>
    </BlockRenderBoundary>
  )
}

// memo로 감싸서 불필요한 리렌더링 방지
export default memo(BlockRenderer, (prevProps, nextProps) => {
  if (prevProps.block !== nextProps.block) {
    if (!areChatBlocksRenderEquivalent(prevProps.block, nextProps.block)) {
      return false
    }
  }

  if (didLivePositionRenderInputsChange(prevProps, nextProps)) {
    return false
  }

  if (prevProps.sessionId !== nextProps.sessionId) {
    return false
  }

  if (
    shouldCompareHitlDecisionHandler(prevProps.block, nextProps.block) &&
    prevProps.onInlineHitlDecision !== nextProps.onInlineHitlDecision
  ) {
    return false
  }

  return true
})
