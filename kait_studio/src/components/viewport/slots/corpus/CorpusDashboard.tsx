import { useTranslation, type UseTranslationReturn, type Locale } from '../../../../locales'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowRight,
  Bot,
  Brain,
  Check,
  ChevronDown,
  Cpu,
  Edit3,
  FileText,
  Loader2,
  MoreHorizontal,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  User,
  X,
} from 'lucide-react'
import clsx from 'clsx'

import { toRenderableProfileImageUrl } from '../../../../utils/profileImageGuard'
import { schedulePostPaintIdle } from '../../../../utils/postPaintIdle'
import type { CorpusDashboardLens, CorpusDashboardLinkedProcessor } from './dashboardLenses'
import { CORPUS_CARD_VISIBILITY_STYLE } from './layout'

interface Corpus {
  id: string
  name: string
  description?: string
  updated_at?: string
  category?: string
}

const DASHBOARD_INITIAL_RENDER_ITEM_LIMIT = 18
const DASHBOARD_INCREMENTAL_RENDER_BATCH_SIZE = 54
const DASHBOARD_INCREMENTAL_RENDER_TIMEOUT_MS = 600

interface DashboardRenderLimitState {
  key: string
  limit: number
}

function createDashboardRenderLimit(itemCount: number): number {
  return Math.min(itemCount, DASHBOARD_INITIAL_RENDER_ITEM_LIMIT)
}

function useDashboardIncrementalRenderLimit(itemCount: number, resetKey: string): number {
  const [state, setState] = useState<DashboardRenderLimitState>(() => ({
    key: resetKey,
    limit: createDashboardRenderLimit(itemCount),
  }))

  const effectiveLimit = state.key === resetKey
    ? Math.min(state.limit, itemCount)
    : createDashboardRenderLimit(itemCount)

  useEffect(() => {
    setState((current) => {
      if (current.key !== resetKey) {
        return {
          key: resetKey,
          limit: createDashboardRenderLimit(itemCount),
        }
      }

      const minimumLimit = createDashboardRenderLimit(itemCount)
      const nextLimit = Math.min(itemCount, Math.max(current.limit, minimumLimit))
      return nextLimit === current.limit ? current : { ...current, limit: nextLimit }
    })
  }, [itemCount, resetKey])

  useEffect(() => {
    if (effectiveLimit >= itemCount) return undefined

    return schedulePostPaintIdle(() => {
      setState((current) => {
        const baseLimit = current.key === resetKey
          ? current.limit
          : createDashboardRenderLimit(itemCount)
        const nextLimit = Math.min(
          itemCount,
          Math.max(
            DASHBOARD_INITIAL_RENDER_ITEM_LIMIT,
            baseLimit + DASHBOARD_INCREMENTAL_RENDER_BATCH_SIZE
          )
        )
        return { key: resetKey, limit: nextLimit }
      })
    }, { timeout: DASHBOARD_INCREMENTAL_RENDER_TIMEOUT_MS })
  }, [effectiveLimit, itemCount, resetKey])

  return effectiveLimit
}

interface CorpusDashboardProps {
  corpora: Corpus[]
  profileLenses?: CorpusDashboardLens[]
  linkedProcessorsByLensId?: Record<string, CorpusDashboardLinkedProcessor[]>
  onSelect: (id: string) => void
  onSelectProcessor?: (processorId: string) => void
  onCreate: (title: string) => void
  onUpdate: (id: string, details: { name: string; description: string }) => void | Promise<void>
  onDelete: (id: string) => void
  onRefresh: () => void
  isRefreshing?: boolean
  isCreating?: boolean
  createError?: string | null
  updatingCorpusId?: string | null
  deletingCorpusId?: string | null
}

function formatDateLabel(raw: string | undefined, t: UseTranslationReturn['t'], locale: Locale): string {
  if (!raw) return t('corpus.dashboard.justNow')
  const date = new Date(raw)
  if (Number.isNaN(date.getTime())) return t('corpus.dashboard.unknownDate')
  return date.toLocaleDateString(locale)
}

function formatLensCount(lens: CorpusDashboardLens, t: UseTranslationReturn['t']): string {
  if (lens.linkedKind === 'processor') {
    return lens.linkedCount === 1 ? t('corpus.dashboard.linkedProcessor') : t('corpus.dashboard.linkedProcessors', { count: lens.linkedCount })
  }
  return lens.linkedCount === 1 ? t('corpus.dashboard.corpusWorkspace') : t('corpus.dashboard.workspaceCount', { count: lens.linkedCount })
}

function resolveLensStatusClass(lens: CorpusDashboardLens): string {
  if (lens.kind === 'self') return 'status-dot-info ring-2 ring-ide-accent/20'
  return lens.linkedCount > 0 ? 'status-dot-success' : 'status-dot-muted'
}

function renderLensAvatar(lens: CorpusDashboardLens) {
  const profileImageUrl = toRenderableProfileImageUrl(lens.profileImageUrl)
  if (profileImageUrl) {
    return (
      <img
        src={profileImageUrl}
        alt={lens.name}
        className="h-full w-full object-cover"
        loading="lazy"
        decoding="async"
      />
    )
  }

  const Icon = lens.kind === 'self' ? User : Bot
  return <Icon size={16} className="text-ide-muted" />
}

function filterTypeLabel(filterTypes: Array<'corpus' | 'user_corpus'>, t: UseTranslationReturn['t']): string {
  if (filterTypes.includes('user_corpus') && filterTypes.includes('corpus')) return t('corpus.dashboard.selfUserFilter')
  if (filterTypes.includes('user_corpus')) return t('corpus.dashboard.userFilter')
  return t('corpus.dashboard.corpusFilter')
}

interface CorpusCardActionsProps {
  corpus: Corpus
  isDeleting: boolean
  onEdit: (corpus: Corpus) => void
  onDelete: (id: string) => void
}

function CorpusCardActions({ corpus, isDeleting, onEdit, onDelete }: CorpusCardActionsProps) {
  const { t } = useTranslation()
  const actionsRef = useRef<HTMLDivElement | null>(null)
  const triggerRef = useRef<HTMLButtonElement | null>(null)
  const [isOpen, setIsOpen] = useState(false)

  const closeMenu = useCallback((restoreFocus = false) => {
    setIsOpen(false)
    if (restoreFocus) triggerRef.current?.focus()
  }, [])

  useEffect(() => {
    if (!isOpen) return undefined

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target
      if (!(target instanceof Node)) return
      if (actionsRef.current?.contains(target)) return
      closeMenu()
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      closeMenu(true)
    }

    document.addEventListener('pointerdown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [closeMenu, isOpen])

  return (
    <div
      ref={actionsRef}
      className={clsx(
        'corpus-card-actions absolute right-3 top-3 z-20',
        isDeleting && 'pointer-events-none opacity-60'
      )}
    >
      <button
        ref={triggerRef}
        type="button"
        className="corpus-card-action-button flex h-8 w-8 items-center justify-center rounded-lg border text-ide-muted outline-none transition-colors hover:text-ide-text focus-visible:ring-2 focus-visible:ring-ide-accent/40 motion-reduce:transition-none"
        aria-label={t('corpus.dashboard.manage', { name: corpus.name })}
        aria-expanded={isOpen}
        aria-controls={`corpus-actions-${corpus.id}`}
        title={t('corpus.dashboard.manage', { name: corpus.name })}
        onClick={() => setIsOpen((open) => !open)}
      >
        <MoreHorizontal size={16} />
      </button>
      {isOpen ? (
        <div
          id={`corpus-actions-${corpus.id}`}
          aria-label={t('corpus.dashboard.actions', { name: corpus.name })}
          className="corpus-card-actions-menu absolute right-0 top-full mt-2 w-44 rounded-xl border p-1.5 text-xs"
        >
          <button
            type="button"
            className="corpus-card-menu-item flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-ide-text outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ide-accent/35 motion-reduce:transition-none"
            onClick={() => {
              onEdit(corpus)
              closeMenu()
            }}
            aria-label={t('corpus.dashboard.editNamed', { name: corpus.name })}
          >
            <Edit3 size={14} />
            {t('corpus.dashboard.editDetails')}
          </button>
          <button
            type="button"
            className="corpus-card-menu-item corpus-card-menu-item--danger flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-status-error outline-none transition-colors focus-visible:ring-2 focus-visible:ring-status-error/40 disabled:cursor-wait disabled:opacity-60 motion-reduce:transition-none"
            onClick={() => {
              onDelete(corpus.id)
              closeMenu(true)
            }}
            disabled={isDeleting}
            aria-label={t('corpus.dashboard.deleteNamed', { name: corpus.name })}
          >
            {isDeleting ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}
            {isDeleting ? t('corpus.dashboard.deleting') : t('corpus.dashboard.deleteWorkspace')}
          </button>
        </div>
      ) : null}
    </div>
  )
}

export function CorpusDashboard({
  corpora,
  profileLenses = [],
  linkedProcessorsByLensId = {},
  onSelect,
  onSelectProcessor,
  onCreate,
  onUpdate,
  onDelete,
  onRefresh,
  isRefreshing = false,
  isCreating = false,
  createError = null,
  updatingCorpusId = null,
  deletingCorpusId = null,
}: CorpusDashboardProps) {
  const { t, locale } = useTranslation()
  const [filter, setFilter] = useState('')
  const [newCorpusTitle, setNewCorpusTitle] = useState('')
  const [createPanelOpen, setCreatePanelOpen] = useState(false)
  const [selectedLensId, setSelectedLensId] = useState(profileLenses[0]?.id || 'self')
  const [profileMenuOpen, setProfileMenuOpen] = useState(false)
  const [editingCorpusId, setEditingCorpusId] = useState<string | null>(null)
  const [editingCorpusName, setEditingCorpusName] = useState('')
  const [editingCorpusDescription, setEditingCorpusDescription] = useState('')
  const [updateError, setUpdateError] = useState<string | null>(null)
  const profileMenuRef = useRef<HTMLDivElement | null>(null)
  const profileTriggerRef = useRef<HTMLButtonElement | null>(null)
  const createInputRef = useRef<HTMLInputElement | null>(null)
  const editNameInputRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    if (profileLenses.some((lens) => lens.id === selectedLensId)) return
    setSelectedLensId(profileLenses[0]?.id || 'self')
  }, [profileLenses, selectedLensId])

  useEffect(() => {
    if (!editingCorpusId) return
    if (corpora.some((corpus) => corpus.id === editingCorpusId)) return
    setEditingCorpusId(null)
    setEditingCorpusName('')
    setEditingCorpusDescription('')
    setUpdateError(null)
  }, [corpora, editingCorpusId])

  useEffect(() => {
    if (!createPanelOpen) return undefined
    if (typeof window.requestAnimationFrame === 'function') {
      const frame = window.requestAnimationFrame(() => createInputRef.current?.focus())
      return () => window.cancelAnimationFrame(frame)
    }

    const timeout = window.setTimeout(() => createInputRef.current?.focus(), 0)
    return () => window.clearTimeout(timeout)
  }, [createPanelOpen])

  useEffect(() => {
    if (!editingCorpusId) return undefined
    if (typeof window.requestAnimationFrame === 'function') {
      const frame = window.requestAnimationFrame(() => {
        editNameInputRef.current?.focus()
        editNameInputRef.current?.select()
      })
      return () => window.cancelAnimationFrame(frame)
    }

    const timeout = window.setTimeout(() => {
      editNameInputRef.current?.focus()
      editNameInputRef.current?.select()
    }, 0)
    return () => window.clearTimeout(timeout)
  }, [editingCorpusId])

  useEffect(() => {
    if (!profileMenuOpen) return undefined

    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target
      if (!(target instanceof Node)) return
      if (profileMenuRef.current?.contains(target)) return
      setProfileMenuOpen(false)
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      setProfileMenuOpen(false)
      profileTriggerRef.current?.focus()
    }

    window.addEventListener('mousedown', handlePointerDown)
    window.addEventListener('keydown', handleKeyDown)
    return () => {
      window.removeEventListener('mousedown', handlePointerDown)
      window.removeEventListener('keydown', handleKeyDown)
    }
  }, [profileMenuOpen])

  const selectedLens = useMemo(() => {
    const fallbackLens: CorpusDashboardLens = {
      id: 'self',
      kind: 'self',
      name: t('corpus.dashboard.you'),
      linkedCount: corpora.length,
      linkedKind: 'corpus',
      isCurrentAI: false,
    }
    return profileLenses.find((lens) => lens.id === selectedLensId) || profileLenses[0] || fallbackLens
  }, [corpora.length, profileLenses, selectedLensId, t])

  const currentAiLens = useMemo(() => (
    profileLenses.find((lens) => lens.kind === 'ai' && lens.isCurrentAI) || null
  ), [profileLenses])

  const selectProfileLens = (lensId: string) => {
    setSelectedLensId(lensId)
    setProfileMenuOpen(false)
    setCreatePanelOpen(false)
  }

  const filteredCorpora = useMemo(() => {
    if (selectedLens.linkedKind !== 'corpus') return []
    const lowered = filter.toLowerCase()
    return corpora.filter((corpus) => {
      if (!lowered) return true
      return (
        corpus.name.toLowerCase().includes(lowered)
        || corpus.description?.toLowerCase().includes(lowered)
      )
    })
  }, [corpora, filter, selectedLens])

  const visibleLinkedProcessors = useMemo(() => {
    if (selectedLens.linkedKind !== 'processor') return []
    const lowered = filter.toLowerCase()
    const items = linkedProcessorsByLensId[selectedLens.id] || []
    if (!lowered) return items
    return items.filter((processor) => (
      processor.name.toLowerCase().includes(lowered)
      || processor.description?.toLowerCase().includes(lowered)
      || processor.processorType?.toLowerCase().includes(lowered)
    ))
  }, [filter, linkedProcessorsByLensId, selectedLens])

  const dashboardItemCount = selectedLens.linkedKind === 'corpus'
    ? filteredCorpora.length
    : visibleLinkedProcessors.length
  const dashboardRenderResetKey = `${selectedLens.id}:${selectedLens.linkedKind}:${filter}`
  const dashboardRenderLimit = useDashboardIncrementalRenderLimit(
    dashboardItemCount,
    dashboardRenderResetKey
  )
  const visibleCorpusCards = useMemo(
    () => filteredCorpora.slice(0, dashboardRenderLimit),
    [dashboardRenderLimit, filteredCorpora]
  )
  const visibleLinkedProcessorCards = useMemo(
    () => visibleLinkedProcessors.slice(0, dashboardRenderLimit),
    [dashboardRenderLimit, visibleLinkedProcessors]
  )

  const canCreate = newCorpusTitle.trim().length > 0 && !isCreating
  const canManageCorpusUnits = selectedLens.kind === 'self'
  const submitCreate = () => {
    const nextTitle = newCorpusTitle.trim()
    if (!nextTitle || isCreating || !canManageCorpusUnits) return
    onCreate(nextTitle)
    setNewCorpusTitle('')
  }

  const startEdit = (corpus: Corpus) => {
    setEditingCorpusId(corpus.id)
    setEditingCorpusName(corpus.name)
    setEditingCorpusDescription(corpus.description || '')
    setUpdateError(null)
  }

  const cancelEdit = () => {
    if (editingCorpusId && updatingCorpusId === editingCorpusId) return
    setEditingCorpusId(null)
    setEditingCorpusName('')
    setEditingCorpusDescription('')
    setUpdateError(null)
  }

  const submitUpdate = async () => {
    if (!editingCorpusId || updatingCorpusId === editingCorpusId) return
    const nextName = editingCorpusName.trim()
    const nextDescription = editingCorpusDescription.trim()
    if (!nextName) {
      setUpdateError('Corpus name is required.')
      return
    }

    const currentCorpus = corpora.find((corpus) => corpus.id === editingCorpusId)
    if (
      currentCorpus
      && currentCorpus.name === nextName
      && (currentCorpus.description || '') === nextDescription
    ) {
      cancelEdit()
      return
    }

    try {
      setUpdateError(null)
      await onUpdate(editingCorpusId, { name: nextName, description: nextDescription })
      setEditingCorpusId(null)
      setEditingCorpusName('')
      setEditingCorpusDescription('')
    } catch (error) {
      const message = error instanceof Error && error.message.trim()
        ? error.message
        : t('corpus.dashboard.updateFailed')
      setUpdateError(message)
    }
  }

  const selectedLensSummary = selectedLens.kind === 'self'
    ? t('corpus.dashboard.selfSummary')
    : selectedLens.linkedCount > 0
      ? t('corpus.dashboard.profileSummary', { name: selectedLens.name })
      : t('corpus.dashboard.profileEmpty', { name: selectedLens.name })

  const emptyMessage = selectedLens.kind === 'self'
    ? t('corpus.dashboard.emptyCorpora')
    : selectedLens.linkedCount === 0
      ? t('corpus.dashboard.emptyProcessors')
      : t('corpus.dashboard.emptyLinked')

  const emptyHint = selectedLens.kind === 'self'
    ? t('corpus.dashboard.emptySearchHint')
    : t('corpus.dashboard.emptyProfileHint')

  const profileMenuPanelClassName = 'corpus-lens-menu overflow-hidden rounded-2xl border border-ide-border/90 supports-[backdrop-filter]:backdrop-blur-md'
  const profileMenuListClassName = 'corpus-lens-menu-list space-y-2 p-3'

  return (
    <div className="corpus-viewport-shell corpus-viewport-shell--dashboard flex-1 h-full overflow-hidden">
      <div className="corpus-dashboard-scroll h-full overflow-y-auto">
        <div className="corpus-dashboard-content mx-auto max-w-7xl">
          <header className="corpus-dashboard-header relative z-20">
            <div className="corpus-dashboard-header-row flex gap-4">
              <div className="max-w-3xl">
                <div className="mb-2 inline-flex items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.14em] text-ide-muted">
                  <Brain size={13} className="text-ide-accent" />
                  {t('corpus.dashboard.studio')}
                </div>
                <h2 className="corpus-dashboard-title font-semibold tracking-tight text-ide-text">{t('corpus.dashboard.title')}</h2>
                <p className="mt-2 max-w-2xl text-sm leading-6 text-ide-muted">
                  {t('corpus.dashboard.subtitle')}
                </p>
              </div>

              {canManageCorpusUnits ? (
                <button
                  type="button"
                  onClick={() => setCreatePanelOpen((current) => !current)}
                  className="corpus-primary-action corpus-dashboard-create-trigger inline-flex h-10 items-center justify-center gap-2 rounded-xl border px-4 text-sm font-semibold outline-none transition-colors focus-visible:ring-2 motion-reduce:transition-none"
                  aria-expanded={createPanelOpen}
                  aria-controls="corpus-create-panel"
                >
                  {createPanelOpen ? <X size={16} /> : <Plus size={16} />}
                  {createPanelOpen ? t('corpus.dashboard.close') : t('corpus.dashboard.newCorpus')}
                </button>
              ) : null}
            </div>
          </header>

          <section className="corpus-context-strip relative z-20 rounded-2xl border" aria-label={t('corpus.dashboard.activeContext')}>
            <div className="corpus-context-row gap-3">
              <div ref={profileMenuRef} className={clsx('corpus-context-lens relative min-w-0', profileMenuOpen && 'z-30')}>
                <button
                  ref={profileTriggerRef}
                  type="button"
                  onClick={() => setProfileMenuOpen((current) => !current)}
                  className="corpus-context-trigger inline-flex w-full min-w-0 items-center gap-3 rounded-xl border px-3 py-2 text-left outline-none transition-colors hover:border-ide-accent/40 focus-visible:ring-2 focus-visible:ring-ide-accent/35 motion-reduce:transition-none"
                  aria-label={t('corpus.dashboard.lensLabel', { name: selectedLens.name })}
                  aria-expanded={profileMenuOpen}
                  aria-haspopup="menu"
                >
                  <span className="corpus-avatar-shell relative flex h-10 w-10 shrink-0 items-center justify-center overflow-hidden rounded-xl border">
                    {renderLensAvatar(selectedLens)}
                    <span
                      className={clsx(
                        'absolute bottom-0.5 right-0.5 h-2.5 w-2.5 rounded-full border border-ide-bg',
                        resolveLensStatusClass(selectedLens)
                      )}
                      aria-hidden="true"
                    />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-semibold text-ide-text">{selectedLens.name}</span>
                    <span className="block truncate text-[11px] uppercase tracking-[0.12em] text-ide-muted">
                      {selectedLens.kind === 'self' ? t('corpus.dashboard.selfWorkspace') : t('corpus.dashboard.aiLens')} · {formatLensCount(selectedLens, t)}
                    </span>
                  </span>
                  <ChevronDown
                    size={16}
                    className={clsx('shrink-0 text-ide-muted transition-transform motion-reduce:transition-none', profileMenuOpen && 'rotate-180')}
                  />
                </button>

                {profileMenuOpen ? (
                  <div role="menu" className={clsx(profileMenuPanelClassName, 'corpus-floating-panel')}>
                    <div className="corpus-floating-panel-header border-b px-4 py-3 text-[11px] font-semibold uppercase tracking-[0.12em] text-ide-muted">
                      Knowledge Profile Lens
                    </div>
                    <div className={profileMenuListClassName}>
                      {profileLenses.map((lens) => {
                        const isSelected = lens.id === selectedLens.id
                        return (
                          <button
                            key={lens.id}
                            type="button"
                            role="menuitemradio"
                            aria-checked={isSelected}
                            onClick={() => selectProfileLens(lens.id)}
                            className={clsx(
                              'flex w-full items-center gap-3 rounded-xl border px-3 py-2.5 text-left outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ide-accent/35 motion-reduce:transition-none',
                              isSelected
                                ? 'border-ide-accent/45'
                                : 'corpus-control-surface hover:border-ide-border'
                            )}
                          >
                            <span className="corpus-avatar-shell relative flex h-11 w-11 shrink-0 items-center justify-center overflow-hidden rounded-xl border">
                              {renderLensAvatar(lens)}
                              <span
                                className={clsx(
                                  'absolute bottom-0.5 right-0.5 h-2.5 w-2.5 rounded-full border border-ide-bg',
                                  resolveLensStatusClass(lens)
                                )}
                                aria-hidden="true"
                              />
                            </span>
                            <span className="min-w-0 flex-1">
                              <span className="flex items-center gap-2">
                                <span className="truncate text-sm font-semibold text-ide-text">{lens.name}</span>
                                {lens.isCurrentAI && lens.kind === 'ai' ? (
                                  <span className="rounded-full border border-ide-accent/30 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-ide-accent">
                                    {t('corpus.dashboard.current')}
                                  </span>
                                ) : null}
                              </span>
                              <span className="mt-0.5 block truncate text-xs text-ide-muted">
                                {lens.kind === 'self' ? t('corpus.dashboard.selfWorkspace') : lens.subtitle || t('corpus.dashboard.aiProfile')}
                              </span>
                            </span>
                            <span className="text-right">
                              <span className="block text-xs font-semibold text-ide-text">{formatLensCount(lens, t)}</span>
                              <span className="block text-[11px] text-ide-muted">
                                {lens.linkedKind === 'processor'
                                  ? (lens.linkedCount > 0 ? t('corpus.dashboard.corpusProcessors') : t('corpus.dashboard.noCorpusProcessor'))
                                  : (lens.linkedCount > 0 ? t('corpus.dashboard.corpusWorkspaces') : t('corpus.dashboard.noCorpus'))}
                              </span>
                            </span>
                          </button>
                        )
                      })}
                    </div>
                  </div>
                ) : null}
              </div>

              <div className="corpus-context-copy min-w-0">
                <p className="text-xs font-semibold uppercase tracking-[0.12em] text-ide-muted">
                  {selectedLens.kind === 'self' ? t('corpus.dashboard.selfContext') : t('corpus.dashboard.viewingLens', { name: selectedLens.name })}
                </p>
                <p className="mt-1 text-sm leading-5 text-ide-muted">{selectedLensSummary}</p>
              </div>

              {currentAiLens && currentAiLens.id !== selectedLens.id ? (
                <button
                  type="button"
                  onClick={() => selectProfileLens(currentAiLens.id)}
                  className="corpus-context-jump group inline-flex min-w-0 items-center justify-center gap-2 rounded-lg border px-3 py-2 text-xs font-semibold text-ide-muted outline-none transition-colors hover:text-ide-text focus-visible:ring-2 focus-visible:ring-ide-accent/35 motion-reduce:transition-none"
                  aria-label={t('corpus.dashboard.openLens', { name: currentAiLens.name })}
                >
                  <Bot size={14} className="text-ide-accent" />
                  <span className="truncate">{t('corpus.dashboard.currentAI', { name: currentAiLens.name })}</span>
                  <ArrowRight size={13} className="transition-transform group-hover:translate-x-0.5 motion-reduce:transition-none" />
                </button>
              ) : null}
            </div>
          </section>

          {canManageCorpusUnits && createPanelOpen ? (
            <section id="corpus-create-panel" className="corpus-create-panel rounded-2xl border" aria-labelledby="corpus-create-heading">
              <div className="corpus-create-layout flex gap-4">
                <div className="min-w-0 flex-1">
                  <h3 id="corpus-create-heading" className="text-sm font-semibold text-ide-text">{t('corpus.dashboard.createTitle')}</h3>
                  <p className="mt-1 text-xs leading-5 text-ide-muted">{t('corpus.dashboard.createHint')}</p>
                  <label className="sr-only" htmlFor="corpus-create-name">{t('corpus.dashboard.name')}</label>
                  <input
                    ref={createInputRef}
                    id="corpus-create-name"
                    type="text"
                    value={newCorpusTitle}
                    onChange={(event) => setNewCorpusTitle(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter') submitCreate()
                      if (event.key === 'Escape' && !isCreating) setCreatePanelOpen(false)
                    }}
                    placeholder={t('corpus.dashboard.name')}
                    disabled={isCreating}
                    aria-invalid={Boolean(createError)}
                    aria-describedby={createError ? 'corpus-create-error' : 'corpus-create-help'}
                    className="corpus-control-surface mt-3 w-full rounded-xl border px-3 py-2.5 text-sm text-ide-text outline-none focus:border-ide-accent disabled:cursor-wait disabled:opacity-70"
                  />
                  <p id="corpus-create-help" className="sr-only">{t('corpus.dashboard.createHelp')}</p>
                  {createError ? (
                    <p id="corpus-create-error" role="alert" className="mt-2 text-xs text-status-error">{createError}</p>
                  ) : null}
                </div>
                <div className="corpus-create-actions flex gap-2">
                  <button
                    type="button"
                    onClick={() => setCreatePanelOpen(false)}
                    disabled={isCreating}
                    className="corpus-secondary-action inline-flex h-10 items-center justify-center rounded-xl border px-3 text-sm font-semibold text-ide-muted outline-none transition-colors hover:text-ide-text focus-visible:ring-2 focus-visible:ring-ide-accent/35 disabled:cursor-wait disabled:opacity-60 motion-reduce:transition-none"
                  >
                    {t('corpus.dashboard.cancel')}
                  </button>
                  <button
                    type="button"
                    onClick={submitCreate}
                    disabled={!canCreate}
                    className="corpus-primary-action inline-flex h-10 items-center justify-center gap-2 rounded-xl border px-4 text-sm font-semibold outline-none transition-colors focus-visible:ring-2 disabled:cursor-not-allowed disabled:opacity-55 motion-reduce:transition-none"
                  >
                    {isCreating ? <Loader2 size={15} className="animate-spin" /> : <Plus size={15} />}
                    {isCreating ? t('corpus.dashboard.creating') : t('corpus.dashboard.create')}
                  </button>
                </div>
              </div>
            </section>
          ) : null}

          <section className="corpus-dashboard-toolbar rounded-2xl border p-3" aria-label={t('corpus.dashboard.searchAndRefresh')}>
            <div className="corpus-dashboard-toolbar-row gap-3">
              <div className="relative min-w-0 flex-1">
                <label className="sr-only" htmlFor="corpus-dashboard-search">{t('corpus.dashboard.searchInventory')}</label>
                <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted" aria-hidden="true" />
                <input
                  id="corpus-dashboard-search"
                  type="search"
                  value={filter}
                  onChange={(event) => setFilter(event.target.value)}
                  placeholder={selectedLens.linkedKind === 'processor' ? t('corpus.dashboard.searchProcessors') : t('corpus.dashboard.searchCorpus')}
                  aria-describedby="corpus-dashboard-result-summary"
                  className="corpus-control-surface h-10 w-full rounded-xl border py-2 pl-9 pr-3 text-sm text-ide-text outline-none focus:border-ide-accent"
                />
              </div>
              <p id="corpus-dashboard-result-summary" className="shrink-0 text-xs text-ide-muted">
                {dashboardRenderLimit < dashboardItemCount
                  ? t('corpus.dashboard.renderingCount', { visible: dashboardRenderLimit, total: dashboardItemCount })
                  : t(selectedLens.linkedKind === 'processor' ? 'corpus.dashboard.processorsCount' : 'corpus.dashboard.workspacesCount', { count: dashboardItemCount })}
              </p>
              <button
                type="button"
                onClick={onRefresh}
                disabled={isRefreshing}
                className="corpus-control-surface corpus-control-surface--button inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border text-ide-muted outline-none transition-colors hover:text-ide-text focus-visible:ring-2 focus-visible:ring-ide-accent/35 disabled:cursor-wait disabled:opacity-65 motion-reduce:transition-none"
                title={isRefreshing ? t('corpus.dashboard.refreshing') : t('corpus.dashboard.refresh')}
                aria-label={isRefreshing ? t('corpus.dashboard.refreshing') : t('corpus.dashboard.refresh')}
                aria-busy={isRefreshing}
              >
                <RefreshCw size={16} className={clsx(isRefreshing && 'animate-spin')} />
              </button>
            </div>
          </section>

          <section className="corpus-dashboard-grid relative z-0 grid gap-4" aria-label={t('corpus.dashboard.inventory')}>
            {selectedLens.linkedKind === 'corpus' ? visibleCorpusCards.map((corpus) => {
              const isEditingCorpus = editingCorpusId === corpus.id
              const isUpdatingCorpus = updatingCorpusId === corpus.id
              const currentDescription = corpus.description || ''
              const canSubmitUpdate = editingCorpusName.trim().length > 0
                && !isUpdatingCorpus
                && (
                  editingCorpusName.trim() !== corpus.name
                  || editingCorpusDescription.trim() !== currentDescription
                )

              return (
                <article
                  key={corpus.id}
                  className={clsx(
                    'corpus-tone-card group relative min-h-[180px] overflow-visible rounded-2xl border',
                    isEditingCorpus && 'corpus-tone-card--editing'
                  )}
                  style={CORPUS_CARD_VISIBILITY_STYLE}
                >
                  {canManageCorpusUnits && !isEditingCorpus ? (
                    <CorpusCardActions
                      corpus={corpus}
                      isDeleting={deletingCorpusId === corpus.id}
                      onEdit={startEdit}
                      onDelete={onDelete}
                    />
                  ) : null}

                  {isEditingCorpus ? (
                    <div className="corpus-card-body">
                      <div className="mb-4 flex items-center gap-3">
                        <span className="corpus-card-glyph inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-ide-accent">
                          <Edit3 size={16} />
                        </span>
                        <div>
                          <h3 className="text-sm font-semibold text-ide-text">{t('corpus.dashboard.editDetails')}</h3>
                          <p className="text-xs text-ide-muted">{t('corpus.dashboard.editHint')}</p>
                        </div>
                      </div>
                      <label className="block text-xs font-semibold text-ide-muted" htmlFor={`corpus-name-${corpus.id}`}>
                        {t('corpus.dashboard.nameLabel')}
                      </label>
                      <input
                        id={`corpus-name-${corpus.id}`}
                        ref={editNameInputRef}
                        type="text"
                        value={editingCorpusName}
                        onChange={(event) => setEditingCorpusName(event.target.value)}
                        onKeyDown={(event) => {
                          if (event.key === 'Enter') {
                            event.preventDefault()
                            void submitUpdate()
                          }
                          if (event.key === 'Escape') {
                            event.preventDefault()
                            cancelEdit()
                          }
                        }}
                        disabled={isUpdatingCorpus}
                        aria-label={t('corpus.dashboard.workspaceName')}
                        aria-invalid={Boolean(updateError)}
                        aria-describedby={updateError ? `corpus-update-error-${corpus.id}` : undefined}
                        className="corpus-control-surface mt-1 w-full rounded-xl border px-3 py-2 text-base font-semibold text-ide-text outline-none focus:border-ide-accent disabled:cursor-wait disabled:opacity-80"
                      />
                      <label className="mt-3 block text-xs font-semibold text-ide-muted" htmlFor={`corpus-description-${corpus.id}`}>
                        {t('corpus.dashboard.description')}
                      </label>
                      <textarea
                        id={`corpus-description-${corpus.id}`}
                        value={editingCorpusDescription}
                        onChange={(event) => setEditingCorpusDescription(event.target.value)}
                        onKeyDown={(event) => {
                          if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
                            event.preventDefault()
                            void submitUpdate()
                          }
                          if (event.key === 'Escape') {
                            event.preventDefault()
                            cancelEdit()
                          }
                        }}
                        disabled={isUpdatingCorpus}
                        rows={3}
                        placeholder={t('corpus.dashboard.descriptionPlaceholder')}
                        aria-label={t('corpus.dashboard.workspaceDescription')}
                        aria-invalid={Boolean(updateError)}
                        aria-describedby={updateError ? `corpus-update-error-${corpus.id}` : undefined}
                        className="corpus-control-surface mt-1 w-full resize-none rounded-xl border px-3 py-2 text-sm leading-5 text-ide-text outline-none focus:border-ide-accent disabled:cursor-wait disabled:opacity-80"
                      />
                      {updateError ? (
                        <p id={`corpus-update-error-${corpus.id}`} role="alert" className="mt-2 text-xs text-status-error">{updateError}</p>
                      ) : null}
                      <div className="mt-3 flex flex-wrap gap-2">
                        <button
                          type="button"
                          onClick={() => void submitUpdate()}
                          disabled={!canSubmitUpdate}
                          className="corpus-primary-action inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ide-accent/40 disabled:cursor-not-allowed disabled:opacity-55 motion-reduce:transition-none"
                        >
                          {isUpdatingCorpus ? <Loader2 size={13} className="animate-spin" /> : <Check size={13} />}
                          {t('corpus.dashboard.saveDetails')}
                        </button>
                        <button
                          type="button"
                          onClick={cancelEdit}
                          disabled={isUpdatingCorpus}
                          className="corpus-secondary-action inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold text-ide-muted outline-none transition-colors hover:text-ide-text focus-visible:ring-2 focus-visible:ring-ide-accent/35 disabled:cursor-wait disabled:opacity-60 motion-reduce:transition-none"
                        >
                          <X size={13} />
                          {t('corpus.dashboard.cancel')}
                        </button>
                      </div>
                    </div>
                  ) : (
                    <button
                      type="button"
                      onClick={() => onSelect(corpus.id)}
                      className="corpus-card-open corpus-card-body corpus-card-body--managed flex min-h-[180px] w-full flex-col rounded-[inherit] text-left outline-none"
                      aria-label={t('corpus.dashboard.openNamed', { name: corpus.name })}
                    >
                      <span className="flex items-start gap-3">
                        <span className="corpus-card-glyph inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-ide-accent">
                          <FileText size={17} />
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="corpus-card-title block truncate font-semibold text-ide-text">{corpus.name}</span>
                          <span className="mt-1 block line-clamp-2 text-sm leading-6 text-ide-muted">
                            {corpus.description || t('corpus.dashboard.noDescription')}
                          </span>
                        </span>
                      </span>
                      <span className="mt-auto flex items-center justify-between gap-3 border-t border-ide-border/60 pt-3 text-xs text-ide-muted">
                        <span>{formatDateLabel(corpus.updated_at, t, locale)}</span>
                        <span className="inline-flex items-center gap-1 font-semibold text-ide-accent">
                          {t('corpus.dashboard.openWorkspace')}
                          <ArrowRight size={13} className="transition-transform group-hover:translate-x-0.5 motion-reduce:transition-none" />
                        </span>
                      </span>
                    </button>
                  )}
                </article>
              )
            }) : visibleLinkedProcessorCards.map((processor) => (
              <article
                key={processor.id}
                className="corpus-tone-card group relative min-h-[180px] rounded-2xl border"
                style={CORPUS_CARD_VISIBILITY_STYLE}
              >
                <button
                  type="button"
                  onClick={() => onSelectProcessor?.(processor.id)}
                  className="corpus-card-open corpus-card-body flex min-h-[180px] w-full flex-col rounded-[inherit] text-left outline-none"
                  aria-label={t('corpus.dashboard.openNamed', { name: processor.name })}
                >
                  <span className="flex items-start gap-3">
                    <span className="corpus-card-glyph inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-ide-accent">
                      <Cpu size={17} />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="flex items-center gap-2">
                        <span className="corpus-card-title min-w-0 flex-1 truncate font-semibold text-ide-text">{processor.name}</span>
                        <span
                          className={clsx(
                            'inline-flex h-2 w-2 shrink-0 rounded-full',
                            processor.corpusStatus === 'active' ? 'status-dot-success' : 'status-dot-muted'
                          )}
                          aria-hidden="true"
                        />
                      </span>
                      <span className="mt-0.5 block text-xs uppercase tracking-[0.12em] text-ide-muted">
                        {processor.processorType || t('corpus.dashboard.processor')} · {processor.corpusStatus === 'active' ? t('corpus.dashboard.filterActive') : t('corpus.dashboard.filterDisabled')}
                      </span>
                      <span className="mt-2 block line-clamp-2 text-sm leading-6 text-ide-muted">
                        {processor.description || t('corpus.dashboard.processorHint')}
                      </span>
                    </span>
                  </span>
                  <span className="mt-auto flex items-center justify-between gap-3 border-t border-ide-border/60 pt-3 text-xs text-ide-muted">
                    <span>{filterTypeLabel(processor.filterTypes, t)}</span>
                    <span className="inline-flex items-center gap-1 font-semibold text-ide-accent">
                      {t('corpus.dashboard.openProcessor')}
                      <ArrowRight size={13} className="transition-transform group-hover:translate-x-0.5 motion-reduce:transition-none" />
                    </span>
                  </span>
                </button>
              </article>
            ))}
          </section>

          {dashboardItemCount === 0 ? (
            <section className="corpus-tone-section corpus-dashboard-empty rounded-2xl border text-center">
              <p className="text-sm text-ide-text">{emptyMessage}</p>
              <p className="mt-1 text-xs text-ide-muted">{emptyHint}</p>
            </section>
          ) : null}
        </div>
      </div>
    </div>
  )
}
