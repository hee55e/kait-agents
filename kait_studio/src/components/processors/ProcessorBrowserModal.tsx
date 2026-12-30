import { memo, useCallback, useEffect, useMemo, useRef, useState, type ElementType } from 'react'
import {
  Brain,
  Cpu,
  Layers,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Route,
  Star,
  Trash2,
  Wrench,
  Zap,
} from 'lucide-react'
import { shallow } from 'zustand/shallow'
import clsx from 'clsx'
import { useTranslation } from '../../locales'
import apiClient from '../../api/client'
import { loadProcessorsCached } from '../../resources/processorDiscoveryResource'
import useStore from '../../stores/useStore'
import { Modal, ModalBody } from '../ui/Modal'
import { Button, ConfirmModal, EmptyState, Spinner, useConfirm } from '../ui'

// --- Icons ---

interface IconProps {
  size?: number
  className?: string
}

const AnthropicIcon = ({ size = 24, className }: IconProps) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="currentColor" className={className}>
    <path d="M17.304 3.541l-5.304 16.918-5.304-16.918h-3.696l7 21.459h4l7-21.459h-3.696z" />
  </svg>
)

const OpenAIIcon = ({ size = 24, className }: IconProps) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="currentColor" className={className}>
    <path d="M22.282 9.821a5.985 5.985 0 0 0-.516-4.91 6.046 6.046 0 0 0-6.51-2.9A6.065 6.065 0 0 0 4.981 4.18a5.985 5.985 0 0 0-3.998 2.9 6.046 6.046 0 0 0 .743 7.097 5.98 5.98 0 0 0 .51 4.911 6.051 6.051 0 0 0 6.515 2.9A5.985 5.985 0 0 0 13.26 24a6.056 6.056 0 0 0 5.772-4.206 5.99 5.99 0 0 0 3.997-2.9 6.056 6.056 0 0 0-.747-7.073zM13.26 22.43a4.476 4.476 0 0 1-2.876-1.04l.141-.081 4.779-2.758a.795.795 0 0 0 .392-.681v-6.737l2.02 1.168a.071.071 0 0 1 .038.052v5.583a4.504 4.504 0 0 1-4.494 4.494zM3.6 18.304a4.47 4.47 0 0 1-.535-3.014l.142.085 4.783 2.759a.771.771 0 0 0 .78 0l5.843-3.369v2.332a.08.08 0 0 1-.033.062L9.74 19.95a4.5 4.5 0 0 1-6.14-1.646zM2.34 7.896a4.485 4.485 0 0 1 2.366-1.973V11.6a.766.766 0 0 0 .388.676l5.815 3.355-2.02 1.168a.076.076 0 0 1-.071 0l-4.83-2.786A4.504 4.504 0 0 1 2.34 7.896zm16.597 3.855l-5.833-3.387L15.119 7.2a.076.076 0 0 1 .071 0l4.83 2.791a4.494 4.494 0 0 1-.676 8.105v-5.678a.79.79 0 0 0-.407-.667zm2.01-3.023l-.141-.085-4.774-2.782a.776.776 0 0 0-.785 0L9.409 9.23V6.897a.066.066 0 0 1 .028-.061l4.83-2.787a4.5 4.5 0 0 1 6.68 4.66zm-12.64 4.135l-2.02-1.164a.08.08 0 0 1-.038-.057V6.075a4.5 4.5 0 0 1 7.375-3.453l-.142.08-4.778 2.758a.795.795 0 0 0-.393.681zm1.097-2.365l2.602-1.5 2.607 1.5v2.999l-2.597 1.5-2.607-1.5z" />
  </svg>
)

const GoogleIcon = ({ size = 24, className }: IconProps) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="currentColor" className={className}>
    <path d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z" />
    <path d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" />
    <path d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z" />
    <path d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z" />
  </svg>
)

interface ProcessorConfig {
  provider?: string
  model?: string
}

interface Processor {
  processor_id: string
  name: string
  description?: string
  processor_type?: string
  created_at?: string
  updated_at?: string
  config?: ProcessorConfig
  allowed_tools?: string[]
  perception_pipeline?: string[]
  [key: string]: unknown
}

interface ProcessorVisual {
  icon: ElementType<IconProps>
  color: string
  bg: string
  border: string
  badge: string
  label: string
}

const FAVORITES_KEY = 'kait_sidebar_favorites'


// ProcessorCard Component
interface ProcessorCardProps {
  processor: Processor
  visual: ProcessorVisual
  isFavorite: boolean
  onToggleFavoriteId?: (id: string) => void
  onEditId?: (id: string) => void
  onDeleteId?: (id: string) => void
  mode?: 'browse' | 'select'
  selected?: boolean
  onSelect?: (id: string) => void
}

function ProcessorCard({
  processor,
  visual,
  isFavorite,
  onToggleFavoriteId,
  onEditId,
  onDeleteId,
  mode = 'browse',
  selected = false,
  onSelect,
}: ProcessorCardProps) {
  const { t, locale } = useTranslation()
  const handleToggleFavorite = useCallback((e: React.MouseEvent) => {
    e.stopPropagation()
    if (onToggleFavoriteId) {
      onToggleFavoriteId(processor.processor_id)
    }
  }, [onToggleFavoriteId, processor.processor_id])

  const handleEdit = useCallback((e: React.MouseEvent) => {
    e.stopPropagation()
    if (onEditId) {
      onEditId(processor.processor_id)
    }
  }, [onEditId, processor.processor_id])

  const handleDelete = useCallback((e: React.MouseEvent) => {
    e.stopPropagation()
    if (onDeleteId) {
      onDeleteId(processor.processor_id)
    }
  }, [onDeleteId, processor.processor_id])

  // Click handler for selection
  const handleClick = useCallback(() => {
    if (mode === 'select' && onSelect) {
      onSelect(processor.processor_id)
    }
  }, [mode, onSelect, processor.processor_id])

  const updatedAtLabel = useMemo(() => {
    if (!processor.updated_at) return null
    return new Date(processor.updated_at).toLocaleDateString(locale)
  }, [processor.updated_at, locale])

  const Icon = visual.icon

  return (
    <div
      onClick={handleClick}
      className={clsx(
        'group relative flex flex-col rounded-card border transition-all duration-300',
        'border-ide-border bg-ide-surface bg-gradient-to-br',
        mode === 'select' ? 'cursor-pointer' : 'hover:-translate-y-0.5',
        mode === 'select' && selected ? 'ring-2 ring-ide-accent ring-offset-2 ring-offset-ide-bg z-10' : '',
        visual.bg,
        visual.border
      )}
    >
      {/* Selection Overlay */}
      {mode === 'select' && (
        <div className="absolute top-2 right-2 z-20">
          <div className={clsx(
            "w-5 h-5 rounded flex items-center justify-center border transition-colors",
            selected ? "bg-ide-accent border-ide-accent text-white" : "border-ide-border"
          )}>
            {selected && <Plus size={14} className="rotate-45" />}
          </div>
        </div>
      )}

      <div className={clsx(
        "overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-sm p-2.5 pb-1.5 flex items-start",
        mode === 'select' ? "justify-start gap-3" : "justify-between"
      )}>
        <div
          className={clsx(
            'w-8 h-8 rounded-lg flex items-center justify-center border border-white/5',
            'bg-ide-surface',
            visual.color
          )}
        >
          <Icon size={16} />
        </div>

        {/* Actions - Visible in all modes */}
        <div className="overlay-rail overlay-rail--top-end overlay-reveal gap-1 transition-opacity duration-200">
          <button
            onClick={handleToggleFavorite}
            className={clsx(
              'p-1.5 rounded-button transition-colors hover:bg-ide-surface border border-transparent hover:border-ide-border',
              isFavorite ? 'text-yellow-400 opacity-100' : 'text-ide-muted'
            )}
          >
            <Star size={13} fill={isFavorite ? 'currentColor' : 'none'} />
          </button>
          <button
            onClick={handleEdit}
            className="p-1.5 rounded-button text-ide-muted hover:text-ide-text hover:bg-ide-surface border border-transparent hover:border-ide-border transition-colors"
          >
            <Pencil size={13} />
          </button>
          <button
            onClick={handleDelete}
            className="p-1.5 rounded-button text-ide-muted hover:text-red-400 hover:bg-ide-surface border border-transparent hover:border-ide-border transition-colors"
            title={t('sidebarPanel.confirm.deleteProcessorTitle')}
          >
            <Trash2 size={13} />
          </button>
        </div>

      </div>

      {/* Content */}
      <div className="px-2.5 pb-2.5 flex-1">
        <div className="flex items-center gap-1.5 mb-1.5">
          <span
            className={clsx(
              'px-1.5 py-0.5 rounded text-[9px] uppercase tracking-wider font-bold border',
              visual.badge
            )}
          >
            {visual.label}
          </span>
          {processor.config?.model && (
            <span className="text-[9px] bg-ide-panel px-1.5 py-0.5 rounded border border-transparent truncate max-w-[80px]">
              {processor.config.model}
            </span>
          )}
        </div>

        <h3 className="text-sm font-bold text-ide-text mb-1 truncate group-hover:text-ide-accent transition-colors">
          {processor.name}
        </h3>
        <p className="text-[10px] line-clamp-2 min-h-[2.5em] leading-relaxed">
          {processor.description || t('aiExplorer.card.noDescription')}
        </p>
      </div>

      {/* Footer Stats */}
      <div className="px-2.5 py-1.5 border-t border-ide-border flex items-center gap-3 text-[10px] text-ide-muted font-medium bg-ide-panel rounded-b-card">
        {(processor.allowed_tools?.length || 0) > 0 && (
          <div className="flex items-center gap-1">
            <Wrench size={10} className="text-amber-400/80" />
            <span>{processor.allowed_tools?.length}</span>
          </div>
        )}
        {(processor.perception_pipeline?.length || 0) > 0 && (
          <div className="flex items-center gap-1">
            <Layers size={10} className="text-indigo-400/80" />
            <span>{processor.perception_pipeline?.length}</span>
          </div>
        )}
        {updatedAtLabel && (
          <div className="ml-auto text-[9px] opacity-60">
            {updatedAtLabel}
          </div>
        )}
      </div>



    </div>
  )
}

const MemoizedProcessorCard = memo(ProcessorCard)

function ProcessorBrowserModal() {
  const { t } = useTranslation()
  const {
    processorBrowserOpen,
    closeProcessorBrowser,
    openProcessorEditor,
    processors,
    setProcessors,
    processorBrowserMode,
    completeProcessorBrowserSelection
  } = useStore(
    (state) => ({
      processorBrowserOpen: state.processorBrowserOpen,
      closeProcessorBrowser: state.closeProcessorBrowser,
      openProcessorEditor: state.openProcessorEditor,
      processors: state.processors,
      setProcessors: state.setProcessors,
      processorBrowserMode: state.processorBrowserMode,
      completeProcessorBrowserSelection: state.completeProcessorBrowserSelection
    }),
    shallow
  )

  const [searchQuery, setSearchQuery] = useState('')
  const [loading, setLoading] = useState(false)
  const [confirmDelete, confirmModalProps] = useConfirm('processor-browser-delete')
  const processorByIdRef = useRef<Map<string, Processor>>(new Map())

  // Selection State
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())

  // Reset selection when modal opens
  useEffect(() => {
    if (processorBrowserOpen) {
      setSelectedIds(new Set())
    }
  }, [processorBrowserOpen])

  const handleSelect = useCallback((id: string) => {
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }, [])

  const handleCompleteSelection = useCallback(() => {
    const selected = processors.filter((p) => typeof p.processor_id === 'string' && selectedIds.has(p.processor_id))
    completeProcessorBrowserSelection(selected)
  }, [processors, selectedIds, completeProcessorBrowserSelection])

  const [favorites, setFavorites] = useState<Set<string>>(() => {
    try {
      const saved = localStorage.getItem(FAVORITES_KEY)
      return new Set(saved ? JSON.parse(saved) : [])
    } catch {
      return new Set()
    }
  })

  // ... (keep usage of toggleFavorite, refreshProcessors, useEffects)

  const toggleFavorite = useCallback((id: string) => {
    setFavorites((prev) => {
      const next = new Set(prev)
      if (next.has(id)) {
        next.delete(id)
      } else {
        next.add(id)
      }
      localStorage.setItem(FAVORITES_KEY, JSON.stringify([...next]))
      return next
    })
  }, [])

  const refreshProcessors = useCallback(async () => {
    setLoading(true)
    try {
      const data = await loadProcessorsCached()
      setProcessors(Array.isArray(data) ? (data as unknown as Processor[]) : [])
    } catch (error) {
      console.error('[ProcessorBrowser] Failed to load processors:', error)
    } finally {
      setLoading(false)
    }
  }, [setProcessors])

  useEffect(() => {
    // Only refresh if opening or empty (kept original logic but modified dependency)
    if (processorBrowserOpen) {
      setSearchQuery('')
      if (processors.length === 0) refreshProcessors()
    }
  }, [processorBrowserOpen]) // removed refreshProcessors from dependency to avoid loop if it changes, though it is memoized

  const filteredProcessors = useMemo((): Processor[] => {
    const list: Processor[] = Array.isArray(processors) ? (processors as Processor[]) : []
    const query = searchQuery.trim().toLowerCase()
    if (!query) return list
    return list.filter((processor) => {
      const name = processor.name?.toLowerCase() || ''
      const desc = processor.description?.toLowerCase() || ''
      const type = processor.processor_type?.toLowerCase() || ''
      return name.includes(query) || desc.includes(query) || type.includes(query)
    })
  }, [processors, searchQuery])

  const sortedProcessors = useMemo((): Processor[] => {
    return [...filteredProcessors].sort((a, b) => (a.name || '').localeCompare(b.name || ''))
  }, [filteredProcessors])

  useEffect(() => {
    const map = new Map<string, Processor>()
    sortedProcessors.forEach((processor) => map.set(processor.processor_id, processor))
    processorByIdRef.current = map
  }, [sortedProcessors])

  const handleDelete = useCallback(
    async (processor: Processor) => {
      const confirmed = await confirmDelete({
        title: t('sidebarPanel.confirm.deleteProcessorTitle'),
        message: t('sidebarPanel.confirm.deleteProcessorMessage', { name: processor.name }),
        variant: 'danger',
        confirmText: t('common.delete'),
        cancelText: t('common.cancel'),
      })
      if (!confirmed) return

      try {
        await apiClient.deleteProcessor(processor.processor_id)
        await refreshProcessors()
      } catch (error: unknown) {
        console.error('[ProcessorBrowser] Failed to delete processor:', error)
        const err = error as { response?: { data?: { detail?: string } }; message?: string }
        alert(t('processorBrowser.deleteFailed', { message: err.response?.data?.detail || err.message || '' }))
      }
    },
    [confirmDelete, refreshProcessors, t]
  )

  const handleCreate = useCallback(() => {
    openProcessorEditor?.(null)
  }, [openProcessorEditor])

  const handleEdit = useCallback(
    (processorId: string) => {
      openProcessorEditor?.(processorId)
    },
    [openProcessorEditor]
  )

  const handleDeleteById = useCallback((processorId: string) => {
    const processor = processorByIdRef.current.get(processorId)
    if (processor) {
      void handleDelete(processor)
    }
  }, [handleDelete])

  const handleToggleFavoriteById = useCallback((processorId: string) => {
    toggleFavorite(processorId)
  }, [toggleFavorite])

  // ... (keep getProcessorVisuals and processorVisuals)

  const getProcessorVisuals = useCallback((processor: Processor) => {
    // 1. Check for specific LLM providers
    const config = processor.config || {}
    const provider = (config.provider || '').toLowerCase()
    const type = (processor.processor_type || 'custom').toLowerCase()

    if (provider.includes('anthropic')) {
      return {
        icon: AnthropicIcon,
        color: 'text-orange-400',
        bg: 'from-orange-500/10 to-orange-500/5',
        border: 'group-hover:border-orange-500/30',
        badge: 'bg-orange-500/10 text-orange-300 border-orange-500/20',
        label: 'Anthropic',
      }
    }
    if (provider.includes('openai')) {
      return {
        icon: OpenAIIcon,
        color: 'text-emerald-400',
        bg: 'from-emerald-500/10 to-emerald-500/5',
        border: 'group-hover:border-emerald-500/30',
        badge: 'bg-emerald-500/10 text-emerald-300 border-emerald-500/20',
        label: 'OpenAI',
      }
    }
    if (provider.includes('google')) {
      return {
        icon: GoogleIcon,
        color: 'text-blue-400',
        bg: 'from-blue-500/10 to-blue-500/5',
        border: 'group-hover:border-blue-500/30',
        badge: 'bg-blue-500/10 text-blue-300 border-blue-500/20',
        label: 'Google',
      }
    }

    // 2. Check for generic types
    switch (type) {
      case 'system_one':
        return {
          icon: Route,
          color: 'text-cyan-300',
          bg: 'from-cyan-500/10 to-sky-500/5',
          border: 'group-hover:border-cyan-400/35',
          badge: 'bg-cyan-500/10 text-cyan-200 border-cyan-400/20',
          label: t('processorBrowser.systemOne'),
        }
      case 'tool':
        return {
          icon: Wrench,
          color: 'text-amber-400',
          bg: 'from-amber-500/10 to-amber-500/5',
          border: 'group-hover:border-amber-500/30',
          badge: 'bg-amber-500/10 text-amber-300 border-amber-500/20',
          label: t('processorBrowser.tool'),
        }
      case 'corpus':
        return {
          icon: Layers,
          color: 'text-indigo-400',
          bg: 'from-indigo-500/10 to-indigo-500/5',
          border: 'group-hover:border-indigo-500/30',
          badge: 'bg-indigo-500/10 text-indigo-300 border-indigo-500/20',
          label: t('processorBrowser.corpus'),
        }
      default:
        // Default Brain / Generic
        return {
          icon: Brain,
          color: 'text-ide-accent',
          bg: 'from-ide-bg to-ide-surface',
          border: 'group-hover:border-ide-accent/40',
          badge: 'bg-ide-surface text-ide-muted border-ide-border',
          label: type.toUpperCase(),
        }
      }
  }, [t])

  const processorVisuals = useMemo(() => {
    const map = new Map<string, ProcessorVisual>()
    sortedProcessors.forEach((processor) => {
      map.set(processor.processor_id, getProcessorVisuals(processor))
    })
    return map
  }, [sortedProcessors, getProcessorVisuals])


  return (
    <>
      <Modal
        open={processorBrowserOpen}
        onClose={closeProcessorBrowser}
        size="4xl"
        className="modal-solid"
      >
        <div className="flex items-center justify-between px-6 py-5 border-b border-ide-border bg-ide-surface">
          <div className="flex items-center gap-4">
            <div className="w-12 h-12 rounded-2xl bg-gradient-to-br flex items-center justify-center text-ide-accent">
              <Cpu size={26} />
            </div>
            <div>
              <h2 className="text-xl font-bold text-ide-text tracking-tight">{t('processorBrowser.title')}</h2>
              <p className="text-sm font-medium">
                {processorBrowserMode === 'select'
                  ? t('processorBrowser.selectDescription')
                  : t('processorBrowser.manageDescription')
                }
              </p>
            </div>
          </div>
          <div className="flex items-center gap-3">
            {processorBrowserMode === 'select' && (
              <Button
                variant="primary"
                size="sm"
                icon={<Plus size={16} />}
                onClick={handleCompleteSelection}
                disabled={selectedIds.size === 0}
                className="h-9 px-4"
              >
                {t('processorBrowser.addSelected', { count: selectedIds.size })}
              </Button>
            )}
            <Button
              variant="secondary"
              size="sm"
              icon={<RefreshCw size={14} className={loading ? 'animate-spin' : ''} />}
              onClick={refreshProcessors}
              disabled={loading}
              className="h-9 px-4"
            >
              {t('common.refresh')}
            </Button>
            <Button
              variant="primary"
              size="sm"
              icon={<Plus size={16} />}
              onClick={handleCreate}
              className="h-9 px-4"
            >
              {t('processorEditor.newProcessor')}
            </Button>
          </div>
        </div>

        <ModalBody className="p-0 bg-ide-bg overflow-hidden rounded-b-[20px]">
          <div className="px-6 py-4 border-b border-ide-border flex items-center gap-4 bg-ide-surface">
            <div className="relative flex-1 group">
              <Search
                size={16}
                className="absolute left-3.5 top-1/2 -translate-y-1/2 text-ide-muted group-focus-within:text-ide-accent transition-colors"
              />
              <input
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder={t('processorBrowser.searchPlaceholder')}
                className="w-full bg-ide-bg border border-ide-border rounded-xl py-2.5 pl-10 pr-4 text-sm focus:outline-none focus:ring-2 transition-all"
              />
            </div>
            <div className="text-xs font-medium px-2 py-1 bg-ide-surface rounded-lg border border-ide-border">
              {t('processorBrowser.itemCount', { count: sortedProcessors.length })}
            </div>
          </div>

          <div className="p-6 h-[70vh] overflow-y-auto custom-scrollbar rounded-b-[20px]">
            {loading ? (
              <div className="flex flex-col items-center justify-center h-full text-ide-muted gap-3">
                <Spinner size="lg" />
                <span className="text-sm">{t('processorBrowser.loading')}</span>
              </div>
            ) : sortedProcessors.length === 0 ? (
              <div className="h-full flex items-center justify-center">
                <EmptyState
                  icon={<Cpu size={48} className="" />}
                  title={t('processorBrowser.emptyTitle')}
                  description={t('processorBrowser.emptyDescription')}
                  actionLabel={t('processorBrowser.create')}
                  onAction={handleCreate}
                />
              </div>
            ) : (
              <div className="grid grid-cols-[repeat(auto-fill,minmax(160px,1fr))] gap-3">
                {sortedProcessors.map((processor: Processor) => {
                  const isFavorite = favorites.has(processor.processor_id)
                  const visual = processorVisuals.get(processor.processor_id)
                  if (!visual) return null

                  return (
                    <MemoizedProcessorCard
                      key={processor.processor_id}
                      processor={processor}
                      visual={visual}
                      isFavorite={isFavorite}
                      onToggleFavoriteId={handleToggleFavoriteById}
                      onEditId={handleEdit}
                      onDeleteId={handleDeleteById}
                      mode={processorBrowserMode}
                      selected={selectedIds.has(processor.processor_id)}
                      onSelect={handleSelect}
                    />
                  )
                })}
              </div>
            )}
          </div>
        </ModalBody>
      </Modal>

      <ConfirmModal {...confirmModalProps} />
    </>
  )
}

export default ProcessorBrowserModal
