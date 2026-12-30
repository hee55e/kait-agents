/**
 * ParallelContainer - Bento-style concurrent streaming slots
 *
 * Optimized for real-time streaming with:
 * - Bento layout: Dynamic sizing based on slot importance/content
 * - Memoized slot components to prevent unnecessary re-renders
 * - Cached preview text calculations
 * - Shallow equality checks for block prop
 *
 * Size Strategy:
 * - Primary (terminal): Large, featured position, auto-expanded
 * - Active (streaming): Medium, prominent with live indicator
 * - Standard: Normal size with toggle
 * - Compact: Tool-only slots, inline display
 */
import { memo, useState, useMemo, useCallback, type ReactNode } from 'react'
import { Check, AlertTriangle, ChevronDown, ChevronRight, Wrench, Brain, Zap, Sparkles, Image as ImageIcon } from 'lucide-react'
import clsx from 'clsx'
import BlockRenderer from '../../BlockRenderer'
import { resolveMediaUrlForRender } from '../../../../utils/mediaUrl'
import { extractToolResultMediaPreview } from '../tool_call/resultRender'

/** Block data */
interface BlockData {
  type: string
  content?: string
  result?: unknown
  toolName?: string
  [key: string]: unknown
}

/** Parallel slot data */
interface ParallelSlot {
  nodeId: string
  title?: string
  status: 'running' | 'waiting' | 'completed' | 'error'
  blocks: BlockData[]
  isTerminal?: boolean
}

/** Slot importance level for Bento sizing */
type SlotImportance = 'primary' | 'active' | 'standard' | 'compact'

/** Status style configuration */
interface StatusStyle {
  dot: string
  icon: ReactNode
  ring: string
  bg: string
}

const statusStyles: Record<string, StatusStyle> = {
  running: {
    dot: 'bg-emerald-400',
    icon: <Zap size={12} className="text-emerald-400" />,
    ring: 'ring-emerald-400/20',
    bg: 'bg-emerald-500/5',
  },
  waiting: {
    dot: 'bg-amber-300',
    icon: null,
    ring: 'ring-amber-300/20',
    bg: 'bg-amber-500/5',
  },
  completed: {
    dot: 'bg-emerald-400',
    icon: <Check size={12} className="text-emerald-400" />,
    ring: 'ring-ide-border/50',
    bg: 'bg-ide-bg/50',
  },
  error: {
    dot: 'bg-rose-400',
    icon: <AlertTriangle size={12} className="text-rose-400" />,
    ring: 'ring-rose-400/30',
    bg: 'bg-rose-500/5',
  },
}


interface SlotImagePreview {
  url: string
  altText: string
  label: string
}

const MARKDOWN_IMAGE_PATTERN = /!\[([^\]]*)\]\(([^)\s]+)(?:\s+["'][^"']*["'])?\)/g
const IMAGE_PREVIEW_LABEL = 'Image preview ready'

function resolvePreviewUrl(rawUrl: string | null | undefined): string | null {
  const trimmed = String(rawUrl || '').trim()
  if (!trimmed) return null
  return resolveMediaUrlForRender(trimmed) || trimmed
}

function extractMarkdownImagePreviews(content: unknown, maxCount = 4): SlotImagePreview[] {
  if (typeof content !== 'string') return []
  const previews: SlotImagePreview[] = []
  const pattern = new RegExp(MARKDOWN_IMAGE_PATTERN)
  let match: RegExpExecArray | null

  while ((match = pattern.exec(content)) && previews.length < maxCount) {
    const url = resolvePreviewUrl(match[2])
    if (!url) continue
    const altText = match[1]?.trim() || 'Generated image preview'
    previews.push({
      url,
      altText,
      label: IMAGE_PREVIEW_LABEL,
    })
  }

  return previews
}

function stripMarkdownImageSyntax(content: string): string {
  return content
    .replace(MARKDOWN_IMAGE_PATTERN, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

function extractSlotImagePreviews(slotBlocks: BlockData[] = [], maxCount = 4): SlotImagePreview[] {
  const previews: SlotImagePreview[] = []

  for (const slotBlock of slotBlocks) {
    if (slotBlock.type === 'content') {
      previews.push(...extractMarkdownImagePreviews(slotBlock.content, maxCount - previews.length))
      if (previews.length >= maxCount) return previews
    }
  }

  for (const slotBlock of slotBlocks) {
    if (!('result' in slotBlock)) continue
    const mediaPreview = extractToolResultMediaPreview(slotBlock.result)
    if (!mediaPreview || mediaPreview.kind !== 'image') continue
    const url = resolvePreviewUrl(mediaPreview.url)
    if (!url) continue
    previews.push({
      url,
      altText: mediaPreview.label || mediaPreview.fileName || 'Generated image preview',
      label: mediaPreview.label || mediaPreview.fileName || IMAGE_PREVIEW_LABEL,
    })
    if (previews.length >= maxCount) return previews
  }

  return previews
}

/** Determine slot importance based on content and status */
function getSlotImportance(slot: ParallelSlot, isLast: boolean): SlotImportance {
  // Terminal slots are primary
  if (slot.isTerminal) return 'primary'

  // Running slots with content are active
  if (slot.status === 'running') {
    const hasContent = slot.blocks.some((b) => b.type === 'content' && b.content)
    return hasContent ? 'active' : 'standard'
  }

  // Error slots get attention
  if (slot.status === 'error') return 'active'

  // Completed slots - check content length
  const contentLength = slot.blocks
    .filter((b) => b.type === 'content')
    .reduce((acc, b) => acc + (b.content?.length || 0), 0)

  if (contentLength > 300) return 'active'
  if (contentLength > 50) return 'standard'

  // Tool-only or thinking-only slots are compact
  const hasOnlyTools = slot.blocks.length > 0 &&
    slot.blocks.every((b) => b.type === 'tool_call' || b.type === 'thinking')
  if (hasOnlyTools) return 'compact'

  return 'standard'
}

/** Get slot type badge */
function getSlotTypeBadge(slot: ParallelSlot): ReactNode {
  const hasThinking = slot.blocks.some((b) => b.type === 'thinking')
  const toolCount = slot.blocks.filter((b) => b.type === 'tool_call').length

  if (hasThinking && toolCount > 0) {
    return (
      <div className="flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] text-ide-accent">
        <Brain size={10} />
        <span>+{toolCount}</span>
        <Wrench size={9} />
      </div>
    )
  }
  if (hasThinking) {
    return (
      <div className="flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] text-ide-accent">
        <Brain size={10} />
        <span>Thinking</span>
      </div>
    )
  }
  if (toolCount > 0) {
    return (
      <div className="flex items-center gap-1 px-1.5 py-0.5 rounded bg-blue-500/10 text-blue-400 text-[10px]">
        <Wrench size={10} />
        <span>{toolCount > 1 ? `${toolCount} tools` : 'Tool'}</span>
      </div>
    )
  }
  return null
}

/** Build preview text from slot blocks */
function buildPreview(slotBlocks: BlockData[] = [], maxLength = 180): string {
  const imagePreviews = extractSlotImagePreviews(slotBlocks, 1)
  const contentBlocks = slotBlocks.filter((slotBlock) => slotBlock.type === 'content')
  const contentText = contentBlocks.map((slotBlock) => slotBlock.content || '').join('')
  if (contentText.trim()) {
    const textWithoutImages = stripMarkdownImageSyntax(contentText)
    if (textWithoutImages) {
      return textWithoutImages.length > maxLength
        ? `${textWithoutImages.slice(0, maxLength)}…`
        : textWithoutImages
    }
    if (imagePreviews.length > 0) return IMAGE_PREVIEW_LABEL
  }
  const toolBlock = slotBlocks.find((slotBlock) => slotBlock.type === 'tool_call' && slotBlock.result)
  if (toolBlock?.result) {
    const mediaPreview = extractToolResultMediaPreview(toolBlock.result)
    if (mediaPreview?.kind === 'image') return IMAGE_PREVIEW_LABEL
    const rawPreview = typeof toolBlock.result === 'string'
      ? toolBlock.result
      : JSON.stringify(toolBlock.result, null, 2)
    return rawPreview.length > maxLength ? `${rawPreview.slice(0, maxLength)}…` : rawPreview
  }
  if (imagePreviews.length > 0) return IMAGE_PREVIEW_LABEL
  const firstTool = slotBlocks.find((b) => b.type === 'tool_call')
  if (firstTool?.toolName) return `🔧 ${firstTool.toolName}`
  return ''
}

/** Parallel container block data */
export interface ParallelContainerBlock {
  groupId?: string
  expectedNodes?: string[]
  slots?: ParallelSlot[]
  [key: string]: unknown
}

/** Component props */
export interface ParallelContainerProps {
  block: ParallelContainerBlock
  isStreaming?: boolean
  sessionId?: string | null
}

/** Slot component props */
interface ParallelSlotItemProps {
  slot: ParallelSlot
  importance: SlotImportance
  isExpanded: boolean
  onToggle: () => void
  isStreaming?: boolean
  sessionId?: string | null
}

/** Importance-based style classes */
const importanceStyles: Record<SlotImportance, { container: string; content: string }> = {
  primary: {
    container: 'col-span-full row-span-2',
    content: 'min-h-[160px]',
  },
  active: {
    container: 'col-span-full row-span-1',
    content: 'min-h-[80px]',
  },
  standard: {
    container: 'col-span-1 row-span-1',
    content: '',
  },
  compact: {
    container: 'col-span-1 row-span-1',
    content: '',
  },
}

function CollapsedImagePreview({
  previews,
  caption,
  importance,
}: {
  previews: SlotImagePreview[]
  caption: string
  importance: SlotImportance
}) {
  const primaryPreview = previews[0]
  if (!primaryPreview) return null
  const remainingCount = Math.max(0, previews.length - 1)

  return (
    <div className="overflow-hidden rounded-md ring-1">
      <div
        className={clsx(
          'relative overflow-hidden bg-ide-bg',
          importance === 'primary' ? 'h-32' : 'h-20',
        )}
      >
        <img
          src={primaryPreview.url}
          alt={primaryPreview.altText}
          loading="lazy"
          className="h-full w-full object-cover"
        />
        <div className="pointer-events-none absolute inset-x-0 bottom-0 flex items-center justify-between gap-2 bg-black/55 px-2 py-1 text-white">
          <div className="flex min-w-0 items-center gap-1.5 text-[11px] font-medium">
            <ImageIcon size={12} className="shrink-0" />
            <span className="truncate">{primaryPreview.label || IMAGE_PREVIEW_LABEL}</span>
          </div>
          {remainingCount > 0 && (
            <span className="shrink-0 rounded-full bg-white/18 px-1.5 py-0.5 text-[10px] font-medium">
              +{remainingCount}
            </span>
          )}
        </div>
      </div>
      {caption && caption !== IMAGE_PREVIEW_LABEL && (
        <div className="px-2 py-1.5 text-[11px] leading-snug text-ide-muted line-clamp-2">
          {caption}
        </div>
      )}
    </div>
  )
}

/** Memoized slot component for efficient rendering */
const ParallelSlotItem = memo(function ParallelSlotItem({
  slot,
  importance,
  isExpanded,
  onToggle,
  isStreaming,
  sessionId,
}: ParallelSlotItemProps) {
  const status = statusStyles[slot.status] || statusStyles.running
  const preview = useMemo(
    () => buildPreview(slot.blocks, importance === 'primary' ? 400 : 180),
    [slot.blocks, importance]
  )
  const imagePreviews = useMemo(() => extractSlotImagePreviews(slot.blocks), [slot.blocks])
  const hasImagePreview = imagePreviews.length > 0
  const typeBadge = useMemo(() => getSlotTypeBadge(slot), [slot.blocks])
  const styles = importanceStyles[importance]

  // Content visibility triggered only by user toggle
  const showContent = isExpanded

  return (
    <div
      className={clsx(
        'relative bg-ide-bg border rounded-lg transition-colors duration-150',
        styles.container,
        showContent && 'col-span-full',
        status.ring,
        status.bg,
        slot.status === 'running' && 'ring-1',
        slot.status === 'error' && 'ring-1 border-rose-500/30',
        importance === 'primary' && '',
        importance !== 'primary' && 'border-ide-border/50 hover:border-ide-border',
      )}
    >
      {/* Header */}
      <button
        type="button"
        onClick={onToggle}
        className={clsx(
          'w-full flex items-center justify-between gap-2 text-left transition-colors',
          importance === 'primary' ? 'px-3 py-2' : 'px-2.5 py-1.5',
          importance === 'compact' && 'py-1.5',
        )}
        aria-expanded={isExpanded}
      >
        <div className="flex items-center gap-2 min-w-0">
          <span className={clsx('h-2 w-2 rounded-full flex-shrink-0', status.dot)} />
          <span
            className={clsx(
              'text-ide-text truncate',
              importance === 'primary' ? 'text-sm font-medium' : 'text-xs',
            )}
          >
            {slot.title || 'Parallel Slot'}
          </span>
          {importance === 'primary' && slot.status === 'running' && (
            <span className="flex items-center gap-1 px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-400 text-[10px]">
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
              <span>Live</span>
            </span>
          )}
        </div>
        <div className="flex items-center gap-2 flex-shrink-0">
          {hasImagePreview && (
            <span className="flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-ide-accent">
              <ImageIcon size={10} />
              <span>Image</span>
            </span>
          )}
          {typeBadge}
          {status.icon}
          {importance !== 'primary' && (
            showContent ? (
              <ChevronDown size={14} className="text-ide-muted" />
            ) : (
              <ChevronRight size={14} className="text-ide-muted" />
            )
          )}
        </div>
      </button>

      {/* Content */}
      <div
        className={clsx(
          'transition-all duration-200',
          importance === 'primary' ? 'px-3 pb-3' : 'px-2.5 pb-2.5',
          importance === 'compact' && 'px-2 pb-2',
          styles.content,
        )}
      >
        {showContent ? (
          (slot.blocks || []).length > 0 ? (
            <div className="min-w-0 space-y-2 overflow-hidden">
              {(slot.blocks || []).map((slotBlock, idx) => (
                <BlockRenderer
                  key={`${slot.nodeId}-${idx}`}
                  block={slotBlock}
                  isLast={idx === slot.blocks.length - 1}
                  isStreaming={isStreaming && slot.status === 'running'}
                  sessionId={sessionId}
                />
              ))}
            </div>
          ) : (
            <div className="text-xs text-ide-muted flex items-center gap-2">
              {slot.status === 'completed' ? (
                <>
                  <Check size={12} className="text-emerald-400" />
                  <span>Completed</span>
                </>
              ) : (
                <>
                  <div className="w-2 h-2 rounded-full" />
                  <span>Awaiting output...</span>
                </>
              )}
            </div>
          )
        ) : hasImagePreview ? (
          <CollapsedImagePreview
            previews={imagePreviews}
            caption={preview}
            importance={importance}
          />
        ) : preview ? (
          <div
            className={clsx(
              'text-xs text-ide-muted break-words',
              importance === 'compact' ? 'line-clamp-2' : 'line-clamp-3',
            )}
          >
            {preview}
          </div>
        ) : (
          <div className="text-xs">Tap to expand</div>
        )}
      </div>
    </div>
  )
})

function ParallelContainer({ block, isStreaming, sessionId }: ParallelContainerProps) {
  const [expandedSlots, setExpandedSlots] = useState<Record<string, boolean>>({})

  // Memoize resolved slots with importance
  const resolvedSlots = useMemo(() => {
    const expectedNodes = block.expectedNodes || []
    const slots: ParallelSlot[] = (block.slots || []).length
      ? block.slots!
      : expectedNodes.map((nodeId, index) => ({
        nodeId,
        title: `Slot ${index + 1}`,
        status: 'waiting' as const,
        blocks: [],
      }))

    // Calculate importance for each slot
    return slots.map((slot, idx) => ({
      slot,
      importance: getSlotImportance(slot, idx === slots.length - 1),
    }))
  }, [block.expectedNodes, block.slots])



  // Stable toggle handler creator
  const createToggleHandler = useCallback(
    (nodeId: string) => () => {
      setExpandedSlots((prev) => ({
        ...prev,
        [nodeId]: !prev[nodeId],
      }))
    },
    []
  )

  // Count active/completed stats
  const stats = useMemo(() => {
    const running = resolvedSlots.filter(({ slot }) => slot.status === 'running').length
    const completed = resolvedSlots.filter(({ slot }) => slot.status === 'completed').length
    const total = resolvedSlots.length
    return { running, completed, total }
  }, [resolvedSlots])

  return (
    <div className="rounded-lg border border-ide-border/40 bg-ide-panel/[0.18] px-2.5 py-2">
      {/* Header */}
      <div className="mb-2 flex items-center justify-between">
        <div className="flex items-center gap-2 text-[11px] text-ide-muted uppercase tracking-[0.15em]">
          <span>Parallel Stream</span>
          {stats.running > 0 && (
            <span className="flex items-center gap-1 px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-400 normal-case tracking-normal">
              <span className="w-1.5 h-1.5 rounded-full bg-emerald-400" />
              {stats.running} active
            </span>
          )}
          {stats.completed > 0 && stats.running === 0 && (
            <span className="flex items-center gap-1 px-1.5 py-0.5 rounded text-ide-accent normal-case tracking-normal">
              <Check size={10} />
              {stats.completed}/{stats.total}
            </span>
          )}
        </div>
        {block.groupId && (
          <span className="text-[10px] tracking-[0.2em] font-mono">
            {block.groupId.slice(0, 8)}
          </span>
        )}
      </div>

      {/* Bento Grid */}
      <div className="grid grid-cols-[repeat(auto-fit,minmax(min(11rem,100%),1fr))] gap-3 auto-rows-min">
        {resolvedSlots.map(({ slot, importance }) => (
          <ParallelSlotItem
            key={slot.nodeId}
            slot={slot}
            importance={importance}
            isExpanded={!!expandedSlots[slot.nodeId]}
            onToggle={createToggleHandler(slot.nodeId)}
            isStreaming={isStreaming}
            sessionId={sessionId}
          />
        ))}
      </div>
    </div>
  )
}

/** Shallow equality check for ParallelContainerBlock */
function arePropsEqual(
  prevProps: ParallelContainerProps,
  nextProps: ParallelContainerProps
): boolean {
  if (prevProps.isStreaming !== nextProps.isStreaming) return false
  if (prevProps.sessionId !== nextProps.sessionId) return false

  const prevBlock = prevProps.block
  const nextBlock = nextProps.block

  if (prevBlock.groupId !== nextBlock.groupId) return false

  const prevExpected = prevBlock.expectedNodes
  const nextExpected = nextBlock.expectedNodes
  if (prevExpected !== nextExpected) {
    if (!prevExpected || !nextExpected) return false
    if (prevExpected.length !== nextExpected.length) return false
    for (let i = 0; i < prevExpected.length; i++) {
      if (prevExpected[i] !== nextExpected[i]) return false
    }
  }

  const prevSlots = prevBlock.slots
  const nextSlots = nextBlock.slots
  if (prevSlots !== nextSlots) {
    if (!prevSlots || !nextSlots) return false
    if (prevSlots.length !== nextSlots.length) return false
    for (let i = 0; i < prevSlots.length; i++) {
      const prevSlot = prevSlots[i]
      const nextSlot = nextSlots[i]
      if (prevSlot.nodeId !== nextSlot.nodeId) return false
      if (prevSlot.status !== nextSlot.status) return false
      if (prevSlot.title !== nextSlot.title) return false
      if (prevSlot.blocks !== nextSlot.blocks) return false
    }
  }

  return true
}

export default memo(ParallelContainer, arePropsEqual)
