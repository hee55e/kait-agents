import { memo, useCallback, useEffect, useMemo, useState } from 'react'
import {
  Activity,
  ChevronRight,
  CircleStop,
  Check,
  Command,
  FileCode,
  FilePlus,
  FolderTree,
  Info,
  Search,
  Plug,
  ToggleRight,
  User,
  UserCog,
  UserRoundPen,
  Zap,
  Wrench,
  Globe,
  Terminal,
  Box,
  MessageSquare,
  Image as ImageIcon,
  BrainCircuit,
  Database,
  FileText,
  Trash2,
  List as ListIcon,
  SquarePen,
  type LucideIcon,
} from 'lucide-react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import useStore from '../../../stores/useStore'
import type { BrowserTool } from '../../../stores/toolBrowserStore'
import { getThemedToolIconStyle, isThemedToolIconUrl, ThemedToolIcon } from '../../common/ThemedToolIcon'

/** Source badge config */
interface SourceBadge {
  label: string
  color: string
  bg: string
  icon?: LucideIcon
}

// 소스별 배지 스타일 (More refined colors)
const SOURCE_BADGES: Record<string, SourceBadge> = {
  utcp: { label: 'System', color: 'text-blue-400', bg: 'bg-blue-400/10', icon: Wrench },
  custom: { label: 'My Tool', color: 'text-emerald-400', bg: 'bg-emerald-400/10', icon: User },
  mcp: { label: 'MCP', color: 'text-violet-400', bg: 'bg-violet-400/10', icon: Plug },
  native: { label: 'Native', color: 'text-amber-400', bg: 'bg-amber-400/10', icon: Zap },
}

// 카테고리별 기본 아이콘 매핑
const CATEGORY_ICONS: Record<string, LucideIcon> = {
  web_search: Globe,
  filesystem: Terminal,
  code: Terminal,
  media: ImageIcon,
  communication: MessageSquare,
  ai_builder: BrainCircuit,
  corpus_manager: Database,
  rag: Database,
  ai: Box, // Generic AI
}

const ICON_TOKEN_ICONS: Record<string, LucideIcon> = {
  'brain-circuit': BrainCircuit,
  'file-plus': FilePlus,
  'file-text': FileText,
  trash: Trash2,
  'trash-2': Trash2,
  list: ListIcon,
  search: Search,
  info: Info,
  'toggle-right': ToggleRight,
  'folder-tree': FolderTree,
  'folder-root': FolderTree,
  'file-code': FileCode,
  command: Command,
  pulse: Activity,
  stop: CircleStop,
  'user-cog': UserCog,
  'user-round-pen': UserRoundPen,
  console: Terminal,
  terminal: Terminal,
  'file-pen': SquarePen,
}

const ICON_TOKEN_PATTERN = /^[a-z0-9]+(?:[-_][a-z0-9]+)*$/i

function isImageIcon(value: string): boolean {
  return (
    value.startsWith('http://')
    || value.startsWith('https://')
    || value.startsWith('/')
    || value.startsWith('data:image/')
  )
}

function isEmojiIcon(value: string): boolean {
  if (!value || isImageIcon(value)) return false
  if (ICON_TOKEN_PATTERN.test(value)) return false
  return /\p{Extended_Pictographic}|\p{Emoji}/u.test(value)
}

/** Component props */
interface ToolGridProps {
  tools: BrowserTool[]
  viewMode: 'grid' | 'list'
  isSelectMode: boolean
  isMobile?: boolean
  onOpenToolDetails?: (toolName: string) => void
}

/** Tool card/list item props */
interface ToolItemProps {
  tool: BrowserTool
  isSelected: boolean
  isFocused: boolean
  isSelectMode: boolean
  isMobile?: boolean
  onSelectTool: (toolName: string) => void
  onOpenToolDetails?: (toolName: string) => void
}

interface ToolGridStoreSlice {
  focusedToolName: string | null
  pendingToolSelection: string[]
  setFocusedTool: (name: string | null) => void
  toggleToolSelection: (toolName: string) => void
}

const INITIAL_VISIBLE_COUNT: Record<'grid' | 'list', number> = {
  grid: 48,
  list: 80,
}

const VISIBLE_BATCH_STEP = 96

/**
 * Tool Grid/List - 도구 목록 표시
 */
function ToolGrid({
  tools,
  viewMode,
  isSelectMode,
  isMobile = false,
  onOpenToolDetails,
}: ToolGridProps) {
  'use no memo'

  const {
    focusedToolName,
    setFocusedTool,
    pendingToolSelection,
    toggleToolSelection,
  } = useStore(
    (state) => ({
      focusedToolName: (state as any).focusedToolName,
      setFocusedTool: (state as any).setFocusedTool,
      pendingToolSelection: (state as any).pendingToolSelection,
      toggleToolSelection: (state as any).toggleToolSelection,
    }),
    shallow,
  ) as ToolGridStoreSlice

  const pendingSelectionSet = useMemo(
    () => new Set((pendingToolSelection || []).filter(Boolean)),
    [pendingToolSelection],
  )

  const handleToolSelect = useCallback((toolName: string) => {
    if (isSelectMode) {
      toggleToolSelection(toolName)
      if (!isMobile) {
        setFocusedTool(toolName)
      }
      return
    }

    setFocusedTool(toolName)
    onOpenToolDetails?.(toolName)
  }, [isMobile, isSelectMode, onOpenToolDetails, setFocusedTool, toggleToolSelection])

  const handleToolDetailsOpen = useCallback((toolName: string) => {
    setFocusedTool(toolName)
    onOpenToolDetails?.(toolName)
  }, [onOpenToolDetails, setFocusedTool])

  const [visibleCount, setVisibleCount] = useState<number>(() => (
    Math.min(tools.length, INITIAL_VISIBLE_COUNT[viewMode])
  ))

  useEffect(() => {
    const initialCount = Math.min(tools.length, INITIAL_VISIBLE_COUNT[viewMode])
    if (typeof window === 'undefined') {
      return
    }

    let rafId = 0
    let stopped = false

    const applyInitialRange = () => {
      if (stopped) return
      setVisibleCount(initialCount)
      if (tools.length <= initialCount) return
      rafId = window.requestAnimationFrame(expandVisibleRange)
    }

    const expandVisibleRange = () => {
      if (stopped) return
      setVisibleCount((current) => {
        if (current >= tools.length) return current
        const next = Math.min(current + VISIBLE_BATCH_STEP, tools.length)
        if (next < tools.length) {
          rafId = window.requestAnimationFrame(expandVisibleRange)
        }
        return next
      })
    }

    rafId = window.requestAnimationFrame(applyInitialRange)
    return () => {
      stopped = true
      if (rafId) window.cancelAnimationFrame(rafId)
    }
  }, [tools, viewMode])

  const visibleTools = useMemo(
    () => tools.slice(0, visibleCount),
    [tools, visibleCount],
  )

  const remainingTools = tools.length - visibleTools.length

  if (viewMode === 'list') {
    return (
      <div className={clsx('flex-1 overflow-y-auto custom-scrollbar', isMobile ? 'px-4 py-3' : 'p-4')}>
        <div className="space-y-2">
          {visibleTools.map((tool) => (
            <ToolListItem
              key={tool.name}
              tool={tool}
              isSelected={pendingSelectionSet.has(tool.name)}
              isFocused={focusedToolName === tool.name}
              isSelectMode={isSelectMode}
              isMobile={isMobile}
              onSelectTool={handleToolSelect}
              onOpenToolDetails={handleToolDetailsOpen}
            />
          ))}
          {remainingTools > 0 && (
            <div className="px-3 py-2 text-[11px]">
              Loading {remainingTools} more tools...
            </div>
          )}
        </div>
      </div>
    )
  }

  return (
    <div className={clsx('flex-1 overflow-y-auto custom-scrollbar', isMobile ? 'px-4 py-3' : 'p-6')}>
      <div className={clsx(
        'pb-10',
        isMobile
          ? 'grid grid-cols-1 gap-3'
          : 'grid grid-cols-[repeat(auto-fill,minmax(240px,1fr))] gap-4'
      )}>
        {visibleTools.map((tool) => (
          <ToolCard
            key={tool.name}
            tool={tool}
            isSelected={pendingSelectionSet.has(tool.name)}
            isFocused={focusedToolName === tool.name}
            isSelectMode={isSelectMode}
            isMobile={isMobile}
            onSelectTool={handleToolSelect}
            onOpenToolDetails={handleToolDetailsOpen}
          />
        ))}
        {remainingTools > 0 && (
          <div className="col-span-full py-2 text-center text-[11px]">
            Loading {remainingTools} more tools...
          </div>
        )}
      </div>
    </div>
  )
}

/**
 * Helper: 아이콘 결정 훅
 */
function useToolIcon(tool: BrowserTool) {
  return useMemo(() => {
    // 1. 명시적 icon_url (URL / emoji / token)
    const rawIcon = (
      (typeof (tool as any).icon_url === 'string' && (tool as any).icon_url)
      || (typeof tool.metadata?.icon_url === 'string' && tool.metadata.icon_url)
      || ''
    ).trim()
    const iconUrl = rawIcon && isImageIcon(rawIcon) ? rawIcon : null
    const emojiIcon = rawIcon && isEmojiIcon(rawIcon) ? rawIcon : null
    const tokenFallbackIcon = rawIcon ? ICON_TOKEN_ICONS[rawIcon.toLowerCase()] : undefined

    // 2. Provider URL에서 Favicon 추출
    let faviconUrl: string | null = null
    const providerUrl = tool.tool_provider?.url as string
    if (!emojiIcon && providerUrl) {
      try {
        const urlObj = new URL(providerUrl)
        // Google Favicon API 사용 (size=64 for high DPI)
        faviconUrl = `https://www.google.com/s2/favicons?domain=${urlObj.hostname}&sz=64`
      } catch {
        // invalid url
      }
    }

    // 3. Fallback Icon based on category/source
    let FallbackIcon = tokenFallbackIcon || Wrench
    const categoryPath = tool.categoryPath || tool.category
    if (categoryPath) {
      const categories = categoryPath.split(/[/:]/).filter(Boolean)
      const rootCat = categories[0]
      const leafCat = categories[categories.length - 1]
      FallbackIcon =
        tokenFallbackIcon
        || (leafCat ? CATEGORY_ICONS[leafCat] : undefined)
        || (rootCat ? CATEGORY_ICONS[rootCat] : undefined)
        || CATEGORY_ICONS[categoryPath]
        || Wrench
    }

    return { iconUrl, emojiIcon, faviconUrl, FallbackIcon }
  }, [tool])
}

function getToolIconIdentity(tool: BrowserTool): string {
  const explicitIconUrl =
    (typeof (tool as any).icon_url === 'string' ? (tool as any).icon_url : '')
    || (typeof tool.metadata?.icon_url === 'string' ? tool.metadata.icon_url : '')
  const providerUrl = typeof tool.tool_provider?.url === 'string' ? tool.tool_provider.url : ''
  return `${tool.name}::${explicitIconUrl.trim()}::${providerUrl.trim()}`
}

/**
 * Tool Icon Component
 */
const ToolIconDisplay = memo(function ToolIconDisplay({ tool, className }: { tool: BrowserTool, className?: string }) {
  const { iconUrl, emojiIcon, faviconUrl, FallbackIcon } = useToolIcon(tool)
  const primaryUrl = iconUrl || faviconUrl
  const secondaryUrl = iconUrl && faviconUrl ? faviconUrl : null
  const [imgUrl, setImgUrl] = useState<string | null>(() => primaryUrl)

  if (emojiIcon) {
    return <div className={clsx('flex select-none items-center justify-center text-3xl', className)}>{emojiIcon}</div>
  }

  if (imgUrl && isThemedToolIconUrl(imgUrl)) {
    return (
      <div className={clsx('flex items-center justify-center text-ide-text', className)}>
        <ThemedToolIcon iconUrl={imgUrl} className="h-full w-full" style={getThemedToolIconStyle(imgUrl)} />
      </div>
    )
  }

  if (imgUrl) {
    return (
      <img
        src={imgUrl}
        alt={tool.displayName}
        className={clsx('select-none rounded-md object-contain', className)}
        loading="lazy"
        decoding="async"
        onError={() => {
          if (secondaryUrl && imgUrl !== secondaryUrl) {
            setImgUrl(secondaryUrl)
            return
          }
          setImgUrl(null)
        }}
      />
    )
  }

  return (
    <div className={clsx('flex items-center justify-center rounded-md bg-ide-panel text-ide-muted', className)}>
      <FallbackIcon size={24} strokeWidth={1.5} />
    </div>
  )
})

function areToolItemPropsEqual(prev: ToolItemProps, next: ToolItemProps): boolean {
  return (
    prev.tool === next.tool
    && prev.isSelected === next.isSelected
    && prev.isFocused === next.isFocused
    && prev.isSelectMode === next.isSelectMode
    && prev.isMobile === next.isMobile
    && prev.onSelectTool === next.onSelectTool
    && prev.onOpenToolDetails === next.onOpenToolDetails
  )
}

/**
 * Tool Card (Grid View) - Redesigned
 */
const ToolCard = memo(function ToolCard({
  tool,
  isSelected,
  isFocused,
  isSelectMode,
  isMobile = false,
  onSelectTool,
  onOpenToolDetails,
}: ToolItemProps) {
  const sourceBadge = SOURCE_BADGES[tool.source || 'utcp'] || SOURCE_BADGES.utcp
  const handleClick = useCallback(() => {
    onSelectTool(tool.name)
  }, [onSelectTool, tool.name])

  return (
    <div
      onClick={handleClick}
      className={clsx(
        'tool-browser-tool-card group relative flex cursor-pointer flex-col rounded-[22px] border transition-all duration-200',
        isMobile ? 'p-3.5' : 'p-4 hover:-translate-y-1',
        isFocused
          ? 'is-focused border-ide-accent bg-ide-active ring-1 shadow-none'
          : 'border-ide-border bg-ide-panel hover:bg-ide-elevated hover:border-ide-accent',
        isSelected && 'is-selected ring-2 ring-ide-accent ring-offset-2 ring-offset-ide-bg',
      )}
    >
      {/* Header: Icon & Badge */}
      <div className="mb-3 flex items-start justify-between gap-3">
        <div className={clsx(
          'tool-browser-profile-icon flex items-center justify-center overflow-hidden rounded-2xl border border-ide-border bg-ide-bg transition-transform duration-300 shadow-none',
          isMobile ? 'h-11 w-11' : 'h-12 w-12 group-hover:scale-105'
        )}>
          <ToolIconDisplay key={getToolIconIdentity(tool)} tool={tool} className={isMobile ? 'h-7 w-7' : 'h-8 w-8'} />
        </div>

        <div className="flex items-center gap-2">
          {!isSelectMode && (
            <div className={clsx(
              'rounded-full border border-transparent px-2 py-0.5 font-medium tracking-wide',
              isMobile ? 'text-[9px]' : 'text-[10px]',
              sourceBadge.color,
              sourceBadge.bg,
            )}>
              {sourceBadge.label}
            </div>
          )}

          {isSelectMode && (
            <div
              className={clsx(
                'flex h-5 w-5 items-center justify-center rounded border transition-colors',
                isSelected
                  ? 'border-ide-control-checked-border bg-ide-control-checked-bg'
                  : 'border-ide-border bg-ide-bg group-hover:border-ide-accent',
              )}
            >
              {isSelected && <Check size={12} className="text-ide-control-checked-fg" strokeWidth={3} />}
            </div>
          )}

          {isMobile && isSelectMode && onOpenToolDetails && (
            <button
              type="button"
              aria-label={`Show details for ${tool.displayName}`}
              onClick={(event) => {
                event.stopPropagation()
                onOpenToolDetails(tool.name)
              }}
              className="flex h-8 w-8 items-center justify-center rounded-full border border-ide-border/70 bg-ide-bg text-ide-muted transition-colors hover:border-ide-accent/40 hover:text-ide-text"
            >
              <Info size={14} />
            </button>
          )}
        </div>
      </div>

      {/* Content */}
      <div className="min-w-0 flex-1">
        <h4 className={clsx('mb-1 truncate pr-2 font-semibold text-ide-text', isMobile && 'text-[15px]')} title={tool.displayName}>
          {tool.displayName}
        </h4>

        <p className={clsx('mb-3 line-clamp-2 text-xs leading-relaxed text-ide-muted', isMobile ? 'min-h-[2.5rem]' : 'h-8')}>
          {tool.description || 'No description available'}
        </p>

        {/* Footer info */}
        <div className={clsx('flex items-center gap-2 text-[10px]', isMobile ? 'flex-wrap' : 'justify-between')}>
          <span className={clsx('truncate rounded px-1.5 py-0.5', isMobile ? 'max-w-full' : 'max-w-[60%]')}>
            {tool.categoryPath || tool.category}
          </span>
          <span className={clsx(
            'rounded-full px-1.5 py-0.5 text-[9px] uppercase tracking-wide',
            sourceBadge.color,
            sourceBadge.bg,
          )}>
            {sourceBadge.label}
          </span>
        </div>
      </div>
    </div>
  )
}, areToolItemPropsEqual)

/**
 * Tool List Item (List View) - Redesigned
 */
const ToolListItem = memo(function ToolListItem({
  tool,
  isSelected,
  isFocused,
  isSelectMode,
  isMobile = false,
  onSelectTool,
  onOpenToolDetails,
}: ToolItemProps) {
  const sourceBadge = SOURCE_BADGES[tool.source || 'utcp'] || SOURCE_BADGES.utcp
  const handleClick = useCallback(() => {
    onSelectTool(tool.name)
  }, [onSelectTool, tool.name])

  return (
    <div
      onClick={handleClick}
      className={clsx(
        'tool-browser-tool-list-item flex rounded-[22px] border cursor-pointer transition-all duration-200',
        isMobile ? 'items-start gap-3 px-3 py-2.5' : 'items-center gap-4 px-4 py-3',
        'hover:border-ide-accent/30',
        isFocused
          ? 'is-focused bg-ide-active'
          : 'border-transparent hover:bg-ide-panel',
        isSelected && 'is-selected ring-1 ring-ide-accent',
      )}
    >
      {/* Checkbox (Select Mode) */}
      {isSelectMode && (
        <div
          className={clsx(
            'flex shrink-0 items-center justify-center rounded border transition-colors',
            isMobile ? 'mt-0.5 h-[18px] w-[18px]' : 'h-5 w-5',
            isSelected
              ? 'border-ide-control-checked-border bg-ide-control-checked-bg'
              : 'border-ide-border bg-ide-bg hover:border-ide-muted',
          )}
        >
          {isSelected && <Check size={12} className="text-ide-control-checked-fg" strokeWidth={3} />}
        </div>
      )}

      {/* Icon */}
      <div className={clsx(
        'shrink-0 items-center justify-center overflow-hidden border border-ide-border/50 bg-ide-bg',
        isMobile ? 'mt-0.5 flex h-8 w-8 rounded-md' : 'flex h-10 w-10 rounded-lg'
      )}>
        <ToolIconDisplay
          key={getToolIconIdentity(tool)}
          tool={tool}
          className={isMobile ? 'h-5 w-5' : 'h-6 w-6'}
        />
      </div>

      {/* Main Info */}
      <div className="flex min-w-0 flex-1 flex-col justify-center">
        {isMobile ? (
          <div className={clsx('mb-1 text-[10px] font-semibold uppercase tracking-[0.14em]', sourceBadge.color)}>
            {sourceBadge.label}
          </div>
        ) : null}
        <div className="mb-0.5 flex items-center gap-2">
          <h4 className={clsx('truncate font-semibold text-ide-text', isMobile ? 'text-[13px]' : 'text-sm')}>
            {tool.displayName}
          </h4>
          {!isMobile && (
            <span className={clsx(
              'rounded-full px-1.5 py-px text-[9px] font-medium uppercase tracking-wide',
              sourceBadge.color,
              sourceBadge.bg,
            )}>
              {sourceBadge.label}
            </span>
          )}
        </div>
        <p className={clsx('text-xs text-ide-muted', isMobile ? 'line-clamp-2 leading-[1.3rem]' : 'max-w-[90%] truncate')}>
          {tool.description || 'No description'}
        </p>
      </div>

      {/* Category & Meta */}
      {isMobile ? (
        <div className="shrink-0 flex items-center gap-1.5 text-ide-muted">
          {isSelectMode && onOpenToolDetails ? (
            <button
              type="button"
              aria-label={`Show details for ${tool.displayName}`}
              onClick={(event) => {
                event.stopPropagation()
                onOpenToolDetails(tool.name)
              }}
              className="flex h-7 w-7 items-center justify-center rounded-full border border-ide-border/70 bg-ide-bg text-ide-muted transition-colors hover:border-ide-accent/40 hover:text-ide-text"
            >
              <Info size={13} />
            </button>
          ) : (
            <ChevronRight size={16} className="opacity-60" />
          )}
        </div>
      ) : (
        <div className="shrink-0 flex items-center gap-3 text-xs text-ide-muted">
          <span className="rounded-md bg-ide-bg px-2 py-0.5 text-[10px]">
            {tool.categoryPath || tool.category}
          </span>
        </div>
      )}
    </div>
  )
}, areToolItemPropsEqual)

export default ToolGrid
