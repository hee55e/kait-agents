import { useCallback, useEffect, useMemo, useState } from 'react'
import { shallow } from 'zustand/shallow'
import {
  X,
  Check,
  Grid,
  List,
  Plus,
  Search,
  SlidersHorizontal,
  BookmarkCheck,
  BookmarkPlus,
  Trash2,
  Code2,
  Plug,
  ChevronDown,
  ChevronRight,
} from 'lucide-react'
import clsx from 'clsx'
import useStore from '../../../stores/useStore'
import ToolBrowserHeader from './ToolBrowserHeader'
import ToolCategoryNav from './ToolCategoryNav'
import ToolGrid from './ToolGrid'
import ToolDetailPanel from './ToolDetailPanel'
import ToolTemplateSaveModal from './ToolTemplateSaveModal'
import { Modal } from '../../ui/Modal'
import type { BrowserTool, ToolCategory } from '../../../stores/toolBrowserStore'
import useMediaQuery from '../../../hooks/useMediaQuery'
import './ToolBrowser.css'

/** Tool browser mode */
type ToolBrowserMode = 'browse' | 'select'

/** View mode */
type ViewMode = 'grid' | 'list'
type ToolSource = 'all' | 'utcp' | 'custom' | 'mcp'

interface ToolTemplateOption {
  template_id: string
  name: string
  category: string
  description?: string | null
  tool_names: string[]
  scope?: 'system' | 'custom'
}

/** Store state slice */
interface StoreState {
  // UI 상태 (uiStore)
  toolBrowserOpen: boolean
  toolBrowserMode: ToolBrowserMode
  closeToolBrowser: () => void
  completeToolBrowserSelection: (tools: string[]) => void
  toolBrowserCallback: ((tools: string[]) => void) | null
  openConnectorsModal: (options?: {
    mode?: string
    processorId?: string | null
    processorName?: string | null
    callback?: ((tools: string[]) => void) | null
  }) => void

  // 도구 Create (uiStore)
  openToolBuilder: (toolId?: string | null) => void

  // 데이터 상태 (toolBrowserStore)
  allTools: BrowserTool[]
  toolCategories: ToolCategory[]

  toolTemplates: ToolTemplateOption[]
  toolsLoading: boolean
  toolsError: string | null
  getFilteredTools: () => BrowserTool[]
  loadAllTools: () => void
  loadToolTemplates: () => void

  // 필터 상태
  toolViewMode: ViewMode
  setToolViewMode: (mode: ViewMode) => void
  focusedToolName: string | null
  setFocusedTool: (name: string | null) => void
  toolSearchQuery: string
  setToolSearchQuery: (query: string) => void
  selectedToolCategory: string
  selectedToolSource: ToolSource
  setToolSource: (source: ToolSource) => void
  resetToolFilters: () => void

  // Select 상태
  pendingToolSelection: string[]
  clearToolSelection: () => void
  toggleToolSelection: (toolName: string) => void

  // Template 상태
  selectedToolTemplateId: string | null
  setSelectedToolTemplate: (templateId: string | null) => void
  createToolTemplate: (payload: {
    name: string
    category?: string
    description?: string
    toolNames: string[]
  }) => Promise<unknown>
  applyToolTemplate: (templateId: string) => Promise<{ resolved: string[]; missing: string[] }>
  deleteToolTemplate: (templateId: string) => Promise<void>
}

const SOURCE_LABELS: Record<ToolSource, string> = {
  all: 'All Sources',
  utcp: 'System Tools',
  custom: 'My Tools',
  mcp: 'MCP Tools',
}

const TOOL_BROWSER_MOBILE_QUERY = '(max-width: 980px), (hover: none) and (pointer: coarse)'

function normalizeTemplateCategory(categoryId: string): string {
  const normalized = String(categoryId || '').trim()
  if (!normalized || normalized === 'all') return 'general'
  if (normalized.startsWith('mcp:')) return 'mcp'
  return normalized
}


function ToolBrowserAmbientBackdrop() {
  return (
    <div className="tool-browser-ambient" aria-hidden="true">
      <svg className="tool-browser-ambient-routes" viewBox="0 0 1440 720" fill="none" preserveAspectRatio="none" focusable="false">
        <path d="M36 116H178C214 116 232 134 232 170v48c0 36 18 54 54 54h146" />
        <path d="M914 58h170c38 0 58 20 58 58v58c0 36 18 54 54 54h186" />
        <path d="M806 636H650c-38 0-58-20-58-58v-46c0-36-18-54-54-54H370" />
        <path d="M1088 626h128c36 0 54-18 54-54v-46c0-36 18-54 54-54h92" />
        <circle cx="432" cy="272" r="4.5" />
        <circle cx="592" cy="478" r="4.5" />
        <circle cx="1142" cy="228" r="4.5" />
        <circle cx="1270" cy="526" r="4.5" />
      </svg>
    </div>
  )
}

/**
 * Tool Browser - 도구 탐색/Select 모달
 *
 * 두 가지 모드:
 * - browse: 도구 탐색만 (상세 Info, 테스트)
 * - select: 도구 Select 후 Apply (ToolSelector 연동)
 */
function ToolBrowser() {
  'use no memo'

  const isMobile = useMediaQuery(TOOL_BROWSER_MOBILE_QUERY, {
    defaultValue: typeof window !== 'undefined' ? window.innerWidth <= 980 : false,
  })
  const [mobileFiltersOpen, setMobileFiltersOpen] = useState(false)
  const [mobileDetailToolName, setMobileDetailToolName] = useState<string | null>(null)
  const [mobileSaveTemplateOpen, setMobileSaveTemplateOpen] = useState(false)
  const [mobileTemplateMessage, setMobileTemplateMessage] = useState<string | null>(null)
  const [templateBusy, setTemplateBusy] = useState(false)
  const [showAllSelectedGroups, setShowAllSelectedGroups] = useState(false)

  const {
    toolBrowserOpen,
    toolBrowserMode,
    closeToolBrowser,
    completeToolBrowserSelection,
    toolBrowserCallback,
    openConnectorsModal,
    openToolBuilder,
    allTools,
    toolCategories,
    toolTemplates,
    toolsLoading,
    toolsError,
    getFilteredTools,
    loadAllTools,
    loadToolTemplates,
    toolViewMode,
    setToolViewMode,
    focusedToolName,
    setFocusedTool,
    toolSearchQuery,
    setToolSearchQuery,
    selectedToolCategory,
    selectedToolSource,
    setToolSource,
    resetToolFilters,
    pendingToolSelection,
    clearToolSelection,
    toggleToolSelection,
    selectedToolTemplateId,
    setSelectedToolTemplate,
    createToolTemplate,
    applyToolTemplate,
    deleteToolTemplate,
  } = useStore((state) => ({
    toolBrowserOpen: (state as any).toolBrowserOpen,
    toolBrowserMode: (state as any).toolBrowserMode,
    closeToolBrowser: (state as any).closeToolBrowser,
    completeToolBrowserSelection: (state as any).completeToolBrowserSelection,
    toolBrowserCallback: (state as any).toolBrowserCallback,
    openConnectorsModal: (state as any).openConnectorsModal,
    openToolBuilder: (state as any).openToolBuilder,
    allTools: (state as any).allTools,
    toolCategories: (state as any).toolCategories,
    toolTemplates: (state as any).toolTemplates,
    toolsLoading: (state as any).toolsLoading,
    toolsError: (state as any).toolsError,
    getFilteredTools: (state as any).getFilteredTools,
    loadAllTools: (state as any).loadAllTools,
    loadToolTemplates: (state as any).loadToolTemplates,
    toolViewMode: (state as any).toolViewMode,
    setToolViewMode: (state as any).setToolViewMode,
    focusedToolName: (state as any).focusedToolName,
    setFocusedTool: (state as any).setFocusedTool,
    toolSearchQuery: (state as any).toolSearchQuery,
    setToolSearchQuery: (state as any).setToolSearchQuery,
    selectedToolCategory: (state as any).selectedToolCategory,
    selectedToolSource: (state as any).selectedToolSource,
    setToolSource: (state as any).setToolSource,
    resetToolFilters: (state as any).resetToolFilters,
    pendingToolSelection: (state as any).pendingToolSelection,
    clearToolSelection: (state as any).clearToolSelection,
    toggleToolSelection: (state as any).toggleToolSelection,
    selectedToolTemplateId: (state as any).selectedToolTemplateId,
    setSelectedToolTemplate: (state as any).setSelectedToolTemplate,
    createToolTemplate: (state as any).createToolTemplate,
    applyToolTemplate: (state as any).applyToolTemplate,
    deleteToolTemplate: (state as any).deleteToolTemplate,
  }), shallow) as StoreState

  // 모달 열릴 때 도구 로드
  useEffect(() => {
    if (toolBrowserOpen) {
      loadAllTools()
      loadToolTemplates()

    }
  }, [toolBrowserOpen, loadAllTools, loadToolTemplates])

  useEffect(() => {
    if (!toolBrowserOpen) {
      setMobileFiltersOpen(false)
      setMobileDetailToolName(null)
      setMobileSaveTemplateOpen(false)
      setMobileTemplateMessage(null)
      setTemplateBusy(false)
      setShowAllSelectedGroups(false)
      return
    }

    if (isMobile) {
      setToolViewMode('list')
    }
  }, [isMobile, setToolViewMode, toolBrowserMode, toolBrowserOpen])

  useEffect(() => {
    if (!isMobile) {
      setMobileFiltersOpen(false)
      setMobileDetailToolName(null)
      return
    }

    if (toolBrowserMode === 'browse' && focusedToolName && !mobileDetailToolName) {
      setMobileDetailToolName(focusedToolName)
    }
  }, [focusedToolName, isMobile, mobileDetailToolName, toolBrowserMode])

  const filteredTools = getFilteredTools()

  const selectionSummaryProfiles = useMemo(() => {
    const bySource = new Map<string, string[]>()
    for (const toolName of pendingToolSelection) {
      const tool = allTools.find((item) => item.name === toolName)
      const key = tool?.connectorDisplayName || tool?.connectorId || tool?.source || 'Tools'
      const existing = bySource.get(key) || []
      existing.push(toolName)
      bySource.set(key, existing)
    }
    return Array.from(bySource.entries()).map(([id, names]) => ({
      id,
      displayName: id,
      selectedToolNames: names,
    }))
  }, [allTools, pendingToolSelection])

  const focusedTool = useMemo((): BrowserTool | null => {
    if (!focusedToolName) return null
    return allTools.find((tool) => tool.name === focusedToolName) || null
  }, [focusedToolName, allTools])

  const mobileFocusedTool = useMemo((): BrowserTool | null => {
    if (!mobileDetailToolName) return null
    return allTools.find((tool) => tool.name === mobileDetailToolName) || null
  }, [mobileDetailToolName, allTools])

  const sourceSummary = useMemo(() => {
    const counts = { utcp: 0, custom: 0, mcp: 0 }
    for (const tool of allTools || []) {
      if (tool.source === 'mcp') counts.mcp += 1
      else if (tool.source === 'custom') counts.custom += 1
      else counts.utcp += 1
    }
    return counts
  }, [allTools])

  const selectedTemplate = useMemo(
    () => (toolTemplates || []).find((item) => item.template_id === selectedToolTemplateId) || null,
    [toolTemplates, selectedToolTemplateId],
  )

  const selectedConnectorChips = useMemo(() => {
    const consumed = new Set<string>()
    const chips: Array<{ id: string; label: string; names: string[] }> = []

    for (const profile of selectionSummaryProfiles) {
      const names = profile.selectedToolNames.filter((name) => !consumed.has(name))
      if (names.length === 0) continue
      names.forEach((name) => consumed.add(name))
      const preview = names
        .slice(0, 2)
        .map((name) => name.replace(/^mcp_[^_]+_/, '').split(/[/:]/).filter(Boolean).pop() || name)
        .join(', ')
      chips.push({
        id: profile.id,
        names,
        label: `${profile.displayName}: ${preview}${names.length > 2 ? ` +${names.length - 2}` : ''}`,
      })
    }

    const leftovers = pendingToolSelection.filter((name) => !consumed.has(name))
    for (const name of leftovers) {
      chips.push({ id: name, names: [name], label: name })
    }

    return chips
  }, [pendingToolSelection, selectionSummaryProfiles])

  const visibleSelectedConnectorChips = showAllSelectedGroups ? selectedConnectorChips : selectedConnectorChips.slice(0, 10)
  const hiddenSelectedGroupCount = Math.max(0, selectedConnectorChips.length - visibleSelectedConnectorChips.length)

  const selectedCategoryLabel = useMemo(() => {
    if (!selectedToolCategory || selectedToolCategory === 'all') return 'All Tools'
    const found = (toolCategories || []).find((category) => category.id === selectedToolCategory)
    return found?.label || selectedToolCategory
  }, [selectedToolCategory, toolCategories])

  const effectiveViewMode: ViewMode = isMobile ? 'list' : toolViewMode
  const isSelectMode = toolBrowserMode === 'select'
  const isConnectorSurface = false
  const hasActiveFilters = Boolean(toolSearchQuery.trim())
    || selectedToolSource !== 'all'
    || selectedToolCategory !== 'all'
    || Boolean(selectedToolTemplateId)

  const mobileSummaryText = useMemo(() => {
    if (!allTools.length) return 'No tools loaded yet'
    if (filteredTools.length === allTools.length) {
      return `${allTools.length} tools available`
    }
    return `${filteredTools.length} of ${allTools.length} tools shown`
  }, [allTools.length, filteredTools.length])

  const mobileFilterSummary = useMemo(() => {
    const parts: string[] = []
    if (selectedToolSource !== 'all') parts.push(SOURCE_LABELS[selectedToolSource])
    if (selectedToolCategory !== 'all') parts.push(selectedCategoryLabel)
    if (selectedTemplate) parts.push(`Template · ${selectedTemplate.name}`)
    return parts.length > 0 ? parts.join(' · ') : null
  }, [selectedCategoryLabel, selectedTemplate, selectedToolCategory, selectedToolSource])

  const handleApplySelection = useCallback(() => {
    completeToolBrowserSelection(pendingToolSelection)
    clearToolSelection()
    setMobileFiltersOpen(false)
    setMobileDetailToolName(null)
    setFocusedTool(null)
  }, [clearToolSelection, completeToolBrowserSelection, pendingToolSelection, setFocusedTool])

  const handleClose = useCallback(() => {
    closeToolBrowser()
    clearToolSelection()
    setMobileFiltersOpen(false)
    setMobileDetailToolName(null)
    setMobileSaveTemplateOpen(false)
    setMobileTemplateMessage(null)
    setFocusedTool(null)
  }, [clearToolSelection, closeToolBrowser, setFocusedTool])

  // Switch back to the Connectors binding surface (the default tool browser),
  // keeping the shared pendingToolSelection and handing the callback across so
  // Apply still binds to the same processor field.
  const handleSwitchToConnectors = useCallback(() => {
    const callback = toolBrowserCallback
    closeToolBrowser()
    openConnectorsModal({ mode: 'processor_tool_binding', callback: callback || null })
  }, [toolBrowserCallback, closeToolBrowser, openConnectorsModal])

  const handleMobileDetailOpen = useCallback((toolName: string) => {
    if (!isMobile) return
    setFocusedTool(toolName)
    setMobileDetailToolName(toolName)
  }, [isMobile, setFocusedTool])

  const handleMobileDetailBack = useCallback(() => {
    setMobileDetailToolName(null)
    setFocusedTool(null)
  }, [setFocusedTool])

  const handleTemplateApply = useCallback(async () => {
    if (!selectedToolTemplateId) return
    setTemplateBusy(true)
    setMobileTemplateMessage(null)
    try {
      const result = await applyToolTemplate(selectedToolTemplateId)
      if (result.missing.length > 0) {
        setMobileTemplateMessage(`${result.missing.length} missing tools were skipped.`)
      } else {
        setMobileTemplateMessage(`Applied ${result.resolved.length} tools.`)
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Failed to apply template.'
      setMobileTemplateMessage(message)
    } finally {
      setTemplateBusy(false)
    }
  }, [applyToolTemplate, selectedToolTemplateId])

  const handleTemplateDelete = useCallback(async () => {
    if (!selectedTemplate) return
    const shouldDelete = window.confirm(`Delete template "${selectedTemplate.name}"?`)
    if (!shouldDelete) return

    setTemplateBusy(true)
    setMobileTemplateMessage(null)
    try {
      await deleteToolTemplate(selectedTemplate.template_id)
      setMobileTemplateMessage('Template deleted.')
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Failed to delete template.'
      setMobileTemplateMessage(message)
    } finally {
      setTemplateBusy(false)
    }
  }, [deleteToolTemplate, selectedTemplate])

  const handleOpenMobileTemplateSave = useCallback(() => {
    if (pendingToolSelection.length === 0) return
    setMobileTemplateMessage(null)
    setMobileSaveTemplateOpen(true)
  }, [pendingToolSelection.length])

  const handleResetFilters = useCallback(() => {
    resetToolFilters()
    setMobileTemplateMessage(null)
  }, [resetToolFilters])

  return (
    <>
      <ToolTemplateSaveModal
        open={mobileSaveTemplateOpen}
        onClose={() => setMobileSaveTemplateOpen(false)}
        defaultCategory={normalizeTemplateCategory(selectedToolCategory)}
        onSubmit={async (payload) => {
          if (!pendingToolSelection || pendingToolSelection.length === 0) {
            throw new Error('Select at least one tool to save a template.')
          }
          await createToolTemplate({
            name: payload.name,
            category: payload.category,
            description: payload.description,
            toolNames: pendingToolSelection,
          })
          setMobileTemplateMessage(`Template "${payload.name}" saved.`)
        }}
      />

      <Modal
        open={toolBrowserOpen}
        onClose={handleClose}
        size="full"
        mobileLayout={isMobile ? 'fullscreen' : 'dialog'}
        className={clsx(
          'tool-browser-modal modal-solid relative flex flex-col !p-0 overflow-hidden animate-in fade-in zoom-in-95 duration-200',
          isMobile
            ? 'h-full !max-h-none !max-w-none rounded-[28px] sm:h-[90vh] sm:!max-h-[90vh] sm:!max-w-[95vw] sm:rounded-[30px]'
            : 'h-[90vh] !max-w-[95vw] rounded-[30px]',
        )}
      >
        <ToolBrowserAmbientBackdrop />

        {/* Header */}
        <div className={clsx(
          'tool-browser-hero shrink-0',
          isMobile ? 'px-4 pb-4 pt-4' : 'px-6 py-4'
        )}>
          <div className="flex items-center justify-between gap-3">
            <div className="flex min-w-0 items-center gap-3">
              <div className={clsx(
                'tool-browser-title-icon flex items-center justify-center rounded-xl bg-gradient-to-br from-ide-accent via-emerald-400 to-cyan-500 text-white',
                isMobile ? 'h-9 w-9' : 'w-8 h-8'
              )}>
                <Search size={isMobile ? 16 : 16} strokeWidth={2.5} />
              </div>
              <div className="min-w-0">
                <h2 className={clsx('font-bold tracking-tight text-ide-text', isMobile ? 'text-[18px]' : 'text-lg')}>
                  {isSelectMode ? 'Select Tools' : 'Explore Tools'}
                </h2>
                <p className={clsx('font-medium text-ide-muted', isMobile ? 'text-[12px] mt-0.5' : 'text-xs')}>
                  {isMobile
                    ? `${mobileSummaryText}${isSelectMode ? ` · ${pendingToolSelection.length} selected` : ''}`
                    : `System ${sourceSummary.utcp} · My ${sourceSummary.custom} · MCP ${sourceSummary.mcp}`}
                </p>
              </div>
            </div>

            {!isMobile && (
              <div className="flex items-center gap-3">
                <div className="tool-browser-window-dots" aria-hidden="true">
                  <span />
                  <span />
                  <span />
                </div>

                <div className="tool-browser-view-toggle flex items-center rounded-xl p-1">
                  <button
                    type="button"
                    onClick={() => setToolViewMode('grid')}
                    className={clsx(
                      'tool-browser-view-toggle-button p-1.5 rounded-lg transition-all duration-200',
                      toolViewMode === 'grid'
                        ? 'is-active bg-ide-active text-ide-accent shadow-none'
                        : 'text-ide-muted hover:text-ide-text hover:bg-ide-hover'
                    )}
                    title="Grid view"
                  >
                    <Grid size={16} />
                  </button>
                  <button
                    type="button"
                    onClick={() => setToolViewMode('list')}
                    className={clsx(
                      'tool-browser-view-toggle-button p-1.5 rounded-lg transition-all duration-200',
                      toolViewMode === 'list'
                        ? 'is-active bg-ide-active text-ide-accent shadow-none'
                        : 'text-ide-muted hover:text-ide-text hover:bg-ide-hover'
                    )}
                    title="List view"
                  >
                    <List size={16} />
                  </button>
                </div>

                <div className="mx-1 h-6 w-px bg-ide-border" />

                {!isSelectMode && (
                  <button
                    type="button"
                    onClick={() => openToolBuilder(null)}
                    className="btn-secondary h-9 rounded-lg px-4 text-xs flex items-center gap-2 hover:bg-ide-hover transition-colors"
                    title="Create New Tool"
                  >
                    <Plus size={16} />
                    <span className="hidden sm:inline font-medium">New Tool</span>
                  </button>
                )}

                {isSelectMode && (
                  <button
                    type="button"
                    onClick={handleApplySelection}
                    className="tool-browser-primary-action btn-primary h-9 rounded-xl px-5 text-xs flex items-center gap-2 font-semibold transition-all"
                  >
                    <Check size={16} />
                    Apply ({pendingToolSelection.length})
                  </button>
                )}

                <button
                  type="button"
                  onClick={handleClose}
                  className="tool-browser-icon-button ml-1 rounded-xl p-2 text-ide-muted hover:text-ide-text"
                >
                  <X size={20} />
                </button>
              </div>
            )}

            {isMobile && (
              <button
                type="button"
                onClick={handleClose}
                className="tool-browser-icon-button rounded-full p-2 text-ide-muted hover:text-ide-text"
                aria-label="Close tool browser"
              >
                <X size={18} />
              </button>
            )}
          </div>

          {isMobile && (
            <div className="mt-3 space-y-2.5">
              <div className="flex items-center gap-2">
                <div className="tool-browser-search-field focus-owner-shell relative min-w-0 flex-1 rounded-2xl bg-ide-panel">
                  <div className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2">
                    <Search size={15} className="text-ide-muted" />
                  </div>
                  <input
                    type="text"
                    value={toolSearchQuery}
                    onChange={(event) => setToolSearchQuery(event.target.value)}
                    placeholder="Search connectors or tools"
                    className={clsx(
                      'focus-owner-input h-11 w-full pl-10 pr-10 text-sm text-ide-text transition-all duration-200',
                      'placeholder:text-ide-muted'
                    )}
                  />
                  {toolSearchQuery && (
                    <button
                      type="button"
                      onClick={() => setToolSearchQuery('')}
                      className="absolute right-3 top-1/2 -translate-y-1/2 rounded-full p-0.5 text-ide-muted transition-colors hover:bg-ide-border hover:text-ide-text"
                    >
                      <X size={14} />
                    </button>
                  )}
                </div>

                <button
                  type="button"
                  onClick={() => setMobileFiltersOpen(true)}
                  className={clsx(
                    'tool-browser-filter-button flex h-11 items-center gap-2 rounded-2xl border px-3.5 text-sm font-medium transition-colors',
                    hasActiveFilters
                      ? 'border-ide-accent/30 text-ide-accent'
                      : 'border-ide-border bg-ide-panel text-ide-text hover:bg-ide-hover'
                  )}
                >
                  <SlidersHorizontal size={16} />
                  <span>Filters</span>
                </button>

                {!isSelectMode && (
                  <button
                    type="button"
                    onClick={() => openToolBuilder(null)}
                    className="flex h-11 w-11 items-center justify-center rounded-2xl border border-ide-border bg-ide-panel text-ide-text transition-colors hover:bg-ide-hover"
                    aria-label="Create new tool"
                  >
                    <Plus size={18} />
                  </button>
                )}
              </div>

              {mobileFilterSummary && (
                <div className="truncate text-[11px]">
                  {mobileFilterSummary}
                </div>
              )}
            </div>
          )}
        </div>

        {isSelectMode && (
          <div className="tool-browser-modebar shrink-0 px-4 py-2 sm:px-6">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="tool-browser-segmented flex items-center gap-2 rounded-2xl p-1">
                <button
                  type="button"
                  onClick={handleSwitchToConnectors}
                  className="tool-browser-segmented-button inline-flex h-8 items-center gap-2 rounded-xl px-3 text-xs font-semibold text-ide-muted transition-colors hover:text-ide-text"
                  title="Switch to the Connectors binding view"
                >
                  <Plug size={14} />
                  Connectors
                </button>
                <span className="tool-browser-segmented-button is-active inline-flex h-8 items-center gap-2 rounded-xl bg-ide-accent px-3 text-xs font-bold text-white shadow-none">
                  <Code2 size={14} />
                  Developer Raw Registry
                </span>
              </div>
              <p className="text-[11px] leading-5 text-ide-muted">
                Switch to Connectors for guided binding. This raw registry is for developer inspection and overrides.
              </p>
            </div>
          </div>
        )}

        {!isMobile && <ToolBrowserHeader />}

        {/* Main Content */}
        <div className="tool-browser-main relative flex min-h-0 flex-1 overflow-hidden">
          {isMobile && mobileFocusedTool && !isConnectorSurface ? (
            <ToolDetailPanel
              tool={mobileFocusedTool}
              layout="mobile"
              onRequestBack={handleMobileDetailBack}
              onRequestClose={handleMobileDetailBack}
            />
          ) : (
            <>
              {!isMobile && !isConnectorSurface && <ToolCategoryNav />}

              <div className="flex min-h-0 flex-1 flex-col overflow-hidden bg-transparent">
                {toolsLoading ? (
                  <div className="flex flex-1 flex-col items-center justify-center gap-3">
                    <div className="h-8 w-8 animate-spin rounded-full border-2 border-ide-accent border-t-transparent" />
                    <div className="animate-pulse text-sm font-medium text-ide-muted">Loading tools...</div>
                  </div>
                ) : toolsError ? (
                  <div className="flex flex-1 flex-col items-center justify-center gap-2 px-6 text-center">
                    <div className="font-medium text-red-400">Failed to load tools</div>
                    <div className="text-sm text-ide-muted">{toolsError}</div>
                  </div>
                ) : filteredTools.length === 0 ? (
                  <div className="flex flex-1 flex-col items-center justify-center gap-3 px-6 text-center opacity-70">
                    <Search size={48} className="text-ide-border" strokeWidth={1} />
                    <div className="text-sm text-ide-muted">No tools found matching your filters</div>
                    {hasActiveFilters && (
                      <button
                        type="button"
                        onClick={handleResetFilters}
                        className="rounded-full border border-ide-border bg-ide-panel px-3 py-1.5 text-xs font-medium text-ide-text transition-colors hover:bg-ide-hover"
                      >
                        Reset filters
                      </button>
                    )}
                  </div>
                ) : (
                  <ToolGrid
                    tools={filteredTools}
                    viewMode={effectiveViewMode}
                    isSelectMode={isSelectMode}
                    isMobile={isMobile}
                    onOpenToolDetails={handleMobileDetailOpen}
                  />
                )}
              </div>

              {!isMobile && !isConnectorSurface && focusedTool && (
                <ToolDetailPanel tool={focusedTool} />
              )}
            </>
          )}

          {isMobile && mobileFiltersOpen && (
            <div
              className="absolute inset-0 z-20 flex items-end bg-black/45"
              onClick={() => setMobileFiltersOpen(false)}
            >
              <div
                className="flex max-h-[72dvh] w-full flex-col overflow-hidden rounded-t-[28px] border border-ide-border bg-ide-bg"
                onClick={(event) => event.stopPropagation()}
              >
                <div className="flex items-center justify-between border-b border-ide-border px-4 py-3">
                  <div>
                    <div className="text-sm font-semibold text-ide-text">Refine Tools</div>
                    <div className="text-xs text-ide-muted">
                      {mobileSummaryText}{isSelectMode ? ` · ${pendingToolSelection.length} selected` : ''}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => setMobileFiltersOpen(false)}
                    className="rounded-full border border-ide-border/70 bg-ide-bg p-2 text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text"
                    aria-label="Close filters"
                  >
                    <X size={16} />
                  </button>
                </div>

                <div className="flex-1 space-y-3 overflow-y-auto p-3.5 custom-scrollbar">
                  {mobileTemplateMessage && (
                    <div className="rounded-2xl border border-ide-border/70 px-3 py-2 text-[11px] text-ide-text">
                      {mobileTemplateMessage}
                    </div>
                  )}

                  <div className="space-y-2">
                    <label className="block text-[11px] font-bold uppercase tracking-wider text-ide-muted">
                      Source
                    </label>
                    <select
                      value={selectedToolSource}
                      onChange={(event) => setToolSource(event.target.value as ToolSource)}
                      className="calm-focus-field h-10 w-full rounded-2xl border border-ide-border bg-ide-panel px-3 text-sm font-medium text-ide-text outline-none transition-colors"
                    >
                      <option value="all">All Sources ({allTools.length})</option>
                      <option value="utcp">System Tools ({sourceSummary.utcp})</option>
                      <option value="custom">My Tools ({sourceSummary.custom})</option>
                      <option value="mcp">MCP Tools ({sourceSummary.mcp})</option>
                    </select>
                  </div>

                  <div className="space-y-2">
                    <label className="block text-[11px] font-bold uppercase tracking-wider text-ide-muted">
                      Template
                    </label>
                    <select
                      value={selectedToolTemplateId || ''}
                      onChange={(event) => setSelectedToolTemplate(event.target.value || null)}
                      className="calm-focus-field h-10 w-full rounded-2xl border border-ide-border bg-ide-panel px-3 text-sm font-medium text-ide-text outline-none transition-colors"
                    >
                      <option value="">Tool Template</option>
                      {(toolTemplates || []).map((template) => (
                        <option key={template.template_id} value={template.template_id}>
                          [{template.scope === 'system' ? 'system' : template.category}] {template.name} ({template.tool_names.length})
                        </option>
                      ))}
                    </select>
                    <div className="flex flex-wrap gap-2">
                      {isSelectMode && (
                        <button
                          type="button"
                          onClick={handleTemplateApply}
                          disabled={!selectedToolTemplateId || templateBusy}
                          className="flex h-10 items-center gap-1.5 rounded-full border border-ide-border px-3 text-xs font-medium text-ide-text transition-colors hover:bg-ide-hover disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          <BookmarkCheck size={14} />
                          Apply Template
                        </button>
                      )}

                      {isSelectMode && (
                        <button
                          type="button"
                          onClick={handleOpenMobileTemplateSave}
                          disabled={pendingToolSelection.length === 0}
                          className="flex h-10 items-center gap-1.5 rounded-full border px-3 text-xs font-medium text-ide-accent transition-colors disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          <BookmarkPlus size={14} />
                          Save ({pendingToolSelection.length})
                        </button>
                      )}

                      {selectedTemplate && selectedTemplate.scope !== 'system' && (
                        <button
                          type="button"
                          onClick={handleTemplateDelete}
                          disabled={templateBusy}
                          className="flex h-10 items-center gap-1.5 rounded-full border border-red-500/20 px-3 text-xs font-medium text-red-300 transition-colors hover:bg-red-500/10 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          <Trash2 size={14} />
                          Delete
                        </button>
                      )}
                    </div>
                  </div>

                  {!isConnectorSurface && (
                    <div className="space-y-2">
                      <div className="flex items-center justify-between gap-3">
                        <div>
                          <div className="text-[11px] font-bold uppercase tracking-wider text-ide-muted">Category</div>
                          <div className="mt-0.5 text-xs">{selectedCategoryLabel}</div>
                        </div>
                        {hasActiveFilters && (
                          <button
                            type="button"
                            onClick={handleResetFilters}
                            className="rounded-full border border-ide-border px-3 py-1.5 text-[11px] font-medium text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text"
                          >
                            Reset
                          </button>
                        )}
                      </div>
                      <ToolCategoryNav
                        layout="sheet"
                        onCategorySelected={() => setMobileFiltersOpen(false)}
                      />
                    </div>
                  )}
                </div>

                <div className="flex items-center gap-2 border-t border-ide-border px-3.5 py-3">
                  <button
                    type="button"
                    onClick={() => setMobileFiltersOpen(false)}
                    className="flex-1 rounded-2xl bg-ide-accent px-4 py-2.5 text-sm font-semibold text-white transition-colors"
                  >
                    Show {filteredTools.length} tools
                  </button>
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        {isMobile ? (
          isSelectMode && (
            <div className="tool-browser-mobile-footer shrink-0 px-3.5 py-2.5">
              <div className="flex items-center justify-between gap-2">
                <div className="min-w-0 flex-1 truncate text-sm font-semibold text-ide-text">
                  {pendingToolSelection.length} selected
                </div>
                <button
                  type="button"
                  onClick={handleApplySelection}
                  disabled={pendingToolSelection.length === 0}
                  className="flex h-10 shrink-0 items-center gap-2 rounded-xl bg-ide-accent px-3.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:opacity-45"
                >
                  <Check size={15} />
                  Apply ({pendingToolSelection.length})
                </button>
              </div>
            </div>
          )
        ) : (
          isSelectMode && pendingToolSelection.length > 0 && (
            <div className="tool-browser-selection-dock shrink-0 px-6 py-3">
              <div className="custom-scrollbar flex items-center gap-3 overflow-x-auto pb-1 text-sm text-ide-muted">
                <span className="shrink-0 font-medium text-ide-text">Selected ({pendingToolSelection.length}):</span>
                {visibleSelectedConnectorChips.map((chip) => (
                  <span
                    key={chip.id}
                    title={chip.names.join(', ')}
                    className="tool-browser-selected-chip flex shrink-0 items-center gap-1.5 rounded-xl px-2.5 py-1 text-xs font-semibold"
                  >
                    {chip.label}
                    <button
                      type="button"
                      onClick={(event) => {
                        event.stopPropagation()
                        chip.names.forEach((name) => toggleToolSelection(name))
                      }}
                      className="hover:text-red-400"
                      aria-label={`Remove ${chip.label} from selection`}
                    >
                      <X size={12} />
                    </button>
                  </span>
                ))}
                {selectedConnectorChips.length > 10 && (
                  <button
                    type="button"
                    onClick={() => setShowAllSelectedGroups((value) => !value)}
                    className="inline-flex shrink-0 items-center gap-1 rounded-lg px-2 py-1 text-xs font-medium text-ide-muted transition-colors hover:text-ide-text focus:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/40"
                    aria-expanded={showAllSelectedGroups}
                    aria-label={showAllSelectedGroups ? 'Show fewer selected connector groups' : `Show ${hiddenSelectedGroupCount} more selected connector groups`}
                  >
                    {showAllSelectedGroups ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                    <span>{showAllSelectedGroups ? 'Show fewer groups' : `Show ${hiddenSelectedGroupCount} more groups`}</span>
                  </button>
                )}
              </div>
            </div>
          )
        )}
      </Modal>
    </>
  )
}

export default ToolBrowser
