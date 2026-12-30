import { type ChangeEvent, useMemo, useState } from 'react'
import { Search, X, Filter, SlidersHorizontal, BookmarkCheck, BookmarkPlus, Trash2 } from 'lucide-react'
import { shallow } from 'zustand/shallow'
import useStore from '../../../stores/useStore'
import clsx from 'clsx'
import ToolTemplateSaveModal from './ToolTemplateSaveModal'

/** Store state slice */
interface StoreState {
  allTools: Array<{ source?: string }>
  toolSearchQuery: string
  setToolSearchQuery: (query: string) => void
  selectedToolSource: string
  setToolSource: (source: string) => void
  toolBrowserMode: 'browse' | 'select'
  pendingToolSelection: string[]
  selectedToolCategory: string
  toolTemplates: Array<{
    template_id: string
    name: string
    category: string
    description?: string | null
    tool_names: string[]
    scope?: 'system' | 'custom'
  }>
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
  resetToolFilters: () => void
}

function normalizeTemplateCategory(categoryId: string): string {
  const normalized = String(categoryId || '').trim()
  if (!normalized || normalized === 'all') return 'general'
  if (normalized.startsWith('mcp:')) return 'mcp'
  return normalized
}

/**
 * Tool Browser Header - Search 및 필터 UI
 */
function ToolBrowserHeader() {
  'use no memo'

  const {
    allTools,
    toolSearchQuery,
    setToolSearchQuery,
    selectedToolSource,
    setToolSource,
    toolBrowserMode,
    pendingToolSelection,
    selectedToolCategory,
    toolTemplates,
    selectedToolTemplateId,
    setSelectedToolTemplate,
    createToolTemplate,
    applyToolTemplate,
    deleteToolTemplate,
    resetToolFilters,
  } = useStore(
    (state) => ({
      allTools: (state as any).allTools,
      toolSearchQuery: (state as any).toolSearchQuery,
      setToolSearchQuery: (state as any).setToolSearchQuery,
      selectedToolSource: (state as any).selectedToolSource,
      setToolSource: (state as any).setToolSource,
      toolBrowserMode: (state as any).toolBrowserMode,
      pendingToolSelection: (state as any).pendingToolSelection,
      selectedToolCategory: (state as any).selectedToolCategory,
      toolTemplates: (state as any).toolTemplates,
      selectedToolTemplateId: (state as any).selectedToolTemplateId,
      setSelectedToolTemplate: (state as any).setSelectedToolTemplate,
      createToolTemplate: (state as any).createToolTemplate,
      applyToolTemplate: (state as any).applyToolTemplate,
      deleteToolTemplate: (state as any).deleteToolTemplate,
      resetToolFilters: (state as any).resetToolFilters,
    }),
    shallow,
  ) as StoreState

  const [saveModalOpen, setSaveModalOpen] = useState(false)
  const [templateMessage, setTemplateMessage] = useState<string | null>(null)
  const [templateBusy, setTemplateBusy] = useState(false)

  const hasFilters = toolSearchQuery || selectedToolSource !== 'all'
  const isSelectMode = toolBrowserMode === 'select'

  const sourceCounts = useMemo(() => {
    const counts = { all: 0, utcp: 0, custom: 0, mcp: 0 }
    for (const tool of allTools || []) {
      counts.all += 1
      const source = String(tool.source || 'utcp')
      if (source === 'mcp') counts.mcp += 1
      else if (source === 'custom') counts.custom += 1
      else counts.utcp += 1
    }
    return counts
  }, [allTools])

  const selectedTemplate = useMemo(
    () => (toolTemplates || []).find((item) => item.template_id === selectedToolTemplateId) || null,
    [toolTemplates, selectedToolTemplateId],
  )

  const handleSearchChange = (e: ChangeEvent<HTMLInputElement>) => {
    setToolSearchQuery(e.target.value)
  }

  const handleSourceChange = (e: ChangeEvent<HTMLSelectElement>) => {
    setToolSource(e.target.value)
  }

  const handleTemplateApply = async () => {
    if (!selectedToolTemplateId) return
    setTemplateBusy(true)
    setTemplateMessage(null)
    try {
      const result = await applyToolTemplate(selectedToolTemplateId)
      if (result.missing.length > 0) {
        setTemplateMessage(`${result.missing.length} missing tools were skipped.`)
      } else {
        setTemplateMessage(`Applied ${result.resolved.length} tools.`)
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Failed to apply template.'
      setTemplateMessage(message)
    } finally {
      setTemplateBusy(false)
    }
  }

  const handleTemplateDelete = async () => {
    if (!selectedTemplate) return
    const shouldDelete = window.confirm(`Delete template "${selectedTemplate.name}"?`)
    if (!shouldDelete) return

    setTemplateBusy(true)
    setTemplateMessage(null)
    try {
      await deleteToolTemplate(selectedTemplate.template_id)
      setTemplateMessage('Template deleted.')
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Failed to delete template.'
      setTemplateMessage(message)
    } finally {
      setTemplateBusy(false)
    }
  }

  return (
    <>
      <ToolTemplateSaveModal
        open={saveModalOpen}
        onClose={() => setSaveModalOpen(false)}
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
          setTemplateMessage(`Template "${payload.name}" saved.`)
        }}
      />

      <div className="tool-browser-toolbar flex shrink-0 items-center gap-4 px-6 py-3 sticky top-0 z-10">
        {/* Search Input */}
        <div className="tool-browser-search-field focus-owner-shell relative flex-1 rounded-2xl bg-ide-panel">
          <div className="absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none">
            <Search size={15} className="text-ide-muted" />
          </div>
          <input
            type="text"
            value={toolSearchQuery}
            onChange={handleSearchChange}
            placeholder="Search connectors, capabilities, raw tools, or tags..."
            className={clsx(
              "focus-owner-input w-full h-10 pl-10 pr-10 text-sm transition-all duration-200",
              "placeholder:text-ide-muted text-ide-text"
            )}
          />
          {toolSearchQuery && (
            <button
              onClick={() => setToolSearchQuery('')}
              className="absolute right-3 top-1/2 -translate-y-1/2 p-0.5 rounded-full hover:bg-ide-border text-ide-muted hover:text-ide-text transition-colors"
            >
              <X size={14} />
            </button>
          )}
        </div>

        {/* 구분선 */}
        <div className="h-6 w-px bg-ide-border" />

        {/* Source 필터 */}
        <div className="flex items-center gap-2 relative">
          <SlidersHorizontal size={15} className="text-ide-muted absolute left-3 pointer-events-none" />
          <select
            value={selectedToolSource}
            onChange={handleSourceChange}
            className={clsx(
              "tool-browser-select calm-focus-field h-10 pl-9 pr-8 text-xs bg-ide-panel border border-ide-border rounded-2xl appearance-none cursor-pointer transition-colors focus:outline-none",
              "hover:bg-ide-hover",
              "text-ide-text font-medium min-w-[140px]"
            )}
          >
            <option value="all">All Sources ({sourceCounts.all})</option>
            <option value="utcp">System Tools ({sourceCounts.utcp})</option>
            <option value="custom">My Tools ({sourceCounts.custom})</option>
            <option value="mcp">MCP Tools ({sourceCounts.mcp})</option>
          </select>
          <div className="absolute right-3 top-1/2 -translate-y-1/2 pointer-events-none text-ide-muted">
            <Filter size={10} className="opacity-50" />
          </div>
        </div>

        <div className="h-6 w-px bg-ide-border" />

        {/* Tool Template */}
        <div className="flex items-center gap-2">
          <select
            value={selectedToolTemplateId || ''}
            onChange={(event) => setSelectedToolTemplate(event.target.value || null)}
            className={clsx(
              "tool-browser-select calm-focus-field h-10 px-3 text-xs bg-ide-panel border border-ide-border rounded-2xl appearance-none cursor-pointer transition-colors focus:outline-none",
              "hover:bg-ide-hover",
              "text-ide-text font-medium min-w-[200px]"
            )}
          >
            <option value="">Tool Template</option>
            {(toolTemplates || []).map((template) => (
              <option key={template.template_id} value={template.template_id}>
                [{template.scope === 'system' ? 'system' : template.category}] {template.name} ({template.tool_names.length})
              </option>
            ))}
          </select>

          {isSelectMode && (
            <button
              onClick={handleTemplateApply}
              disabled={!selectedToolTemplateId || templateBusy}
              className="tool-browser-secondary-action h-10 px-3 text-xs rounded-2xl text-ide-text hover:bg-ide-hover disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1.5"
              title="Apply selected template to current selection"
            >
              <BookmarkCheck size={14} />
              Apply
            </button>
          )}

          {isSelectMode && (
            <button
              onClick={() => setSaveModalOpen(true)}
              disabled={pendingToolSelection.length === 0}
              className="tool-browser-soft-badge h-10 px-3 text-xs rounded-2xl disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1.5"
              title="Save current selection as template"
            >
              <BookmarkPlus size={14} />
              Save ({pendingToolSelection.length})
            </button>
          )}

          {selectedTemplate && selectedTemplate.scope !== 'system' && (
            <button
              onClick={handleTemplateDelete}
              disabled={templateBusy}
              className="h-10 px-3 text-xs rounded-2xl border border-red-500/20 text-red-300 hover:bg-red-500/10 disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1.5"
              title="Delete selected template"
            >
              <Trash2 size={14} />
              Delete
            </button>
          )}
        </div>

        {/* 필터 Reset */}
        {hasFilters && (
          <button
            onClick={resetToolFilters}
            className="h-10 px-3 text-xs font-medium text-ide-muted hover:text-red-400 hover:bg-red-400/10 rounded-xl transition-all flex items-center gap-1.5"
          >
            <X size={14} />
            Reset
          </button>
        )}
      </div>

      {templateMessage && (
        <div className="tool-browser-message px-6 py-2 text-[11px] text-ide-text">
          {templateMessage}
        </div>
      )}
    </>
  )
}

export default ToolBrowserHeader
