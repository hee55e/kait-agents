import { useTranslation, type TranslationKey } from '../../locales'
import { memo, useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'
import {
  CheckCircle2,
  CheckSquare2,
  Code2,
  FileText,
  FolderTree,
  Loader2,
  MinusSquare,
  RefreshCw,
  Search,
  SlidersHorizontal,
  X,
} from 'lucide-react'

import {
  loadAvailableSkillPackage,
  loadAvailableSkillPackageFile,
  type AvailableSkillCatalogItem,
  type AvailableSkillCatalogLimitation,
  type AvailableSkillWorkDomainCatalogFacet,
} from '../../resources/skillDiscoveryResource'
import type { AvailableSkillPackage, AvailableSkillPackageFile } from '../../api/client'
import { Modal } from '../ui/Modal'
import SkillGlyph from './SkillGlyph'
import SkillIconEditor from './SkillIconEditor'
import SkillStatusSwitch from './SkillStatusSwitch'
import UserSkillSettingsModal from './UserSkillSettingsModal'
import SkillUsageExamples from './SkillUsageExamples'
import SkillCommentsPanel from './SkillCommentsPanel'

import SkillFavoriteButton from './SkillFavoriteButton'
import SkillRatingButtons from './SkillRatingButtons'
import SkillAdmissionPanel from './SkillAdmissionPanel'
import SkillLifecyclePanel from './SkillLifecyclePanel'
import SkillLibraryHistory from './SkillLibraryHistory'
import { loadSkillFavorites, useSkillFavorites } from '../../resources/skillFavoritesResource'
import { loadSkillRatings } from '../../resources/skillRatingsResource'
import {
  getSkillArgumentLabel,
  getSkillCategoryHueClass,
  getSkillCategoryLabel,
  getSkillCreatorFilterKey,
  getSkillCreatorKindLabel,
  getSkillCreatorLabel,
  getSkillModeLabel,
  getSkillSearchText,
  getSkillSourceVisual,
} from './skillPresentation'


export function resolveSkillDetailProjectRoot(
  skill: Pick<AvailableSkillCatalogItem, 'sourceKind' | 'raw'> | null | undefined,
  explicitProjectRoot?: string | null
): string | null {
  const explicit = typeof explicitProjectRoot === 'string' ? explicitProjectRoot.trim() : ''
  if (explicit) return explicit
  if (!skill || skill.sourceKind !== 'project') return null
  const raw = skill.raw as { source_ref?: unknown } | undefined
  const sourceRef = typeof raw?.source_ref === 'string' ? raw.source_ref.trim() : ''
  if (!sourceRef) return null
  const normalized = sourceRef.replace(/\\/g, '/')
  for (const marker of ['/.kait/skills/', '/.claude/skills/']) {
    const markerIndex = normalized.lastIndexOf(marker)
    if (markerIndex > 0) {
      return normalized.slice(0, markerIndex)
    }
  }
  return null
}

interface SkillBrowserModalProps {
  open: boolean
  processorId?: string
  projectRoot?: string | null
  skills: AvailableSkillCatalogItem[]
  workDomains: AvailableSkillWorkDomainCatalogFacet[] | null
  loading: boolean
  error?: string | null
  statusMessage?: string | null
  limitations: AvailableSkillCatalogLimitation[]
  pendingSkillName?: string | null
  pendingSkillNames?: string[]
  bulkPending?: boolean
  isSkillActive: (skillName: string) => boolean
  onToggleSkill: (skillName: string, enabled: boolean) => void
  onBulkToggleSkills?: (skillNames: string[], mode: 'enable' | 'disable' | 'replace') => void
  onRefresh?: () => void
  onClose: () => void
}

type SkillStatusFilter = 'all' | 'active' | 'inactive'

type SkillPackageError = { message: string } | { translationKey: TranslationKey }

const STATUS_FILTERS: Array<{ value: SkillStatusFilter; label: TranslationKey }> = [
  { value: 'all', label: 'skills.browser.status.all' },
  { value: 'active', label: 'skills.browser.status.active' },
  { value: 'inactive', label: 'skills.browser.status.inactive' },
]

function packageEntryDepth(path: string): number {
  return Math.max(path.split('/').filter(Boolean).length - 1, 0)
}

function packageEntryGlyph(kind: 'directory' | 'file') {
  if (kind === 'directory') return FolderTree
  return FileText
}

function SkillBrowserLoadingRows() {
  return (
    <div className="divide-y divide-ide-border/50">
      {Array.from({ length: 8 }).map((_, index) => (
        <div key={index} className="flex items-center gap-3 px-5 py-4">
          <div className="h-9 w-9 animate-pulse rounded-xl bg-ide-panel" />
          <div className="min-w-0 flex-1 space-y-2">
            <div className="h-3 w-52 max-w-[60%] animate-pulse rounded-full bg-ide-panel" />
            <div className="h-2.5 w-80 max-w-[78%] animate-pulse rounded-full" />
          </div>
          <div className="h-7 w-[68px] animate-pulse rounded-full bg-ide-panel" />
        </div>
      ))}
    </div>
  )
}

function SkillBrowserModal({
  open,
  processorId,
  projectRoot,
  skills,
  workDomains,
  loading,
  error,
  statusMessage,
  limitations,
  pendingSkillName,
  pendingSkillNames = [],
  bulkPending = false,
  isSkillActive,
  onToggleSkill,
  onBulkToggleSkills,
  onRefresh,
  onClose,
}: SkillBrowserModalProps) {
  const { t, locale } = useTranslation()

  const favorites = useSkillFavorites()
  const [favoritesOnly, setFavoritesOnly] = useState(false)

  const [authorSettingsOpen, setAuthorSettingsOpen] = useState(false)
  const [examplesRevision, setExamplesRevision] = useState(0)
  useEffect(() => { if (!open) setAuthorSettingsOpen(false) }, [open])
  const [mobileFiltersOpen, setMobileFiltersOpen] = useState(false)
  useEffect(() => { if (open) void loadSkillFavorites() }, [open])
  useEffect(() => { if (open) void loadSkillRatings() }, [open])
  const favoriteCount = skills.filter((skill) => favorites.names.has(skill.name)).length
  const [query, setQuery] = useState('')
  const [workDomainFilter, setWorkDomainFilter] = useState('all')
  const [categoryFilter, setCategoryFilter] = useState('all')
  const [sourceFilter, setSourceFilter] = useState('all')
  const [creatorFilter, setCreatorFilter] = useState('all')
  const [modeFilter, setModeFilter] = useState('all')
  const [statusFilter, setStatusFilter] = useState<SkillStatusFilter>('all')
  const [selectedSkillName, setSelectedSkillName] = useState<string | null>(null)
  // Local icon overrides so an edit shows immediately without refetching the catalog.
  const [iconOverrides, setIconOverrides] = useState<Record<string, string | null>>({})
  const iconUrlFor = useCallback(
    (skill: AvailableSkillCatalogItem) => (skill.name in iconOverrides ? iconOverrides[skill.name] : skill.iconUrl ?? null),
    [iconOverrides],
  )
  const [selectedDetailTab, setSelectedDetailTab] = useState<'overview' | 'files' | 'usage' | 'community' | 'lifecycle'>('overview')
  const [selectedSkillPackage, setSelectedSkillPackage] = useState<AvailableSkillPackage | null>(null)
  const [selectedSkillPackageLoading, setSelectedSkillPackageLoading] = useState(false)
  const [selectedSkillPackageError, setSelectedSkillPackageError] = useState<SkillPackageError | null>(null)
  const [selectedPackageFilePath, setSelectedPackageFilePath] = useState<string | null>(null)
  const [selectedPackageFile, setSelectedPackageFile] = useState<AvailableSkillPackageFile | null>(null)
  const [selectedPackageFileLoading, setSelectedPackageFileLoading] = useState(false)
  const [selectedPackageFileError, setSelectedPackageFileError] = useState<SkillPackageError | null>(null)
  const [selectedSkillNames, setSelectedSkillNames] = useState<Set<string>>(new Set())
  const [visibleRange, setVisibleRange] = useState({ start: 0, end: 100 })
  const listViewportRef = useRef<HTMLDivElement | null>(null)

  const detailOpenerRef = useRef<HTMLButtonElement | null>(null)
  const deferredQuery = useDeferredValue(query)

  const activeCount = useMemo(
    () => skills.filter((skill) => isSkillActive(skill.name)).length,
    [isSkillActive, skills],
  )
  const inactiveCount = Math.max(skills.length - activeCount, 0)

  const skillsInWorkDomain = useMemo(
    () => workDomainFilter === 'all'
      ? skills
      : skills.filter((skill) => skill.workDomains?.includes(workDomainFilter) === true),
    [skills, workDomainFilter],
  )

  const categories = useMemo(() => {
    const seen = new Map<string, number>()
    for (const skill of skillsInWorkDomain) {
      const category = getSkillCategoryLabel(skill.category)
      seen.set(category, (seen.get(category) || 0) + 1)
    }
    return Array.from(seen.entries()).sort(([a], [b]) => a.localeCompare(b))
  }, [skillsInWorkDomain])

  const currentWorkDomain = useMemo(
    () => workDomains?.find((domain) => domain.id === workDomainFilter) || null,
    [workDomainFilter, workDomains],
  )

  const getWorkDomainLabel = useCallback(
    (domain: AvailableSkillWorkDomainCatalogFacet) => locale === 'ko' ? domain.label : domain.labelEn,
    [locale],
  )

  const getWorkDomainDescription = useCallback(
    (domain: AvailableSkillWorkDomainCatalogFacet) => locale === 'ko' ? domain.description : domain.descriptionEn,
    [locale],
  )


  const workDomainById = useMemo(
    () => new Map((workDomains || []).map((domain) => [domain.id, domain] as const)),
    [workDomains],
  )

  const getSkillWorkDomainSummary = useCallback((skill: AvailableSkillCatalogItem) => {
    const labels = (skill.workDomains || [])
      .map((id) => workDomainById.get(id))
      .filter((domain): domain is AvailableSkillWorkDomainCatalogFacet => Boolean(domain))
      .map(getWorkDomainLabel)
    if (labels.length === 0) return ''
    return labels.length === 1 ? labels[0] : `${labels[0]} +${labels.length - 1}`
  }, [getWorkDomainLabel, workDomainById])

  const sources = useMemo(() => {
    const seen = new Map<string, number>()
    for (const skill of skills) {
      const source = String(skill.sourceKind || 'skill')
      seen.set(source, (seen.get(source) || 0) + 1)
    }
    return Array.from(seen.entries()).sort(([a], [b]) => a.localeCompare(b))
  }, [skills])

  const creators = useMemo(() => {
    const seen = new Map<string, { label: string; count: number; unknown: boolean }>()
    for (const skill of skills) {
      const key = getSkillCreatorFilterKey(skill)
      const label = getSkillCreatorLabel(skill)
      const prior = seen.get(key)
      seen.set(key, {
        label,
        count: (prior?.count || 0) + 1,
        unknown: !skill.creator,
      })
    }
    return Array.from(seen.entries()).sort(([, a], [, b]) => {
      if (a.unknown !== b.unknown) return a.unknown ? 1 : -1
      return a.label.localeCompare(b.label)
    })
  }, [skills, locale])

  const modes = useMemo(() => {
    const seen = new Set<string>()
    for (const skill of skills) {
      seen.add(String(skill.mode || 'inline'))
    }
    return Array.from(seen).sort((a, b) => a.localeCompare(b))
  }, [skills])

  const filteredSkills = useMemo(() => {
    const queryTokens = deferredQuery.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean)
    return skills.filter((skill) => {

      if (favoritesOnly && !favorites.names.has(skill.name)) return false
      const active = isSkillActive(skill.name)
      const source = String(skill.sourceKind || 'skill')
      const mode = String(skill.mode || 'inline')
      const category = getSkillCategoryLabel(skill.category)
      const creatorKey = getSkillCreatorFilterKey(skill)

      if (workDomainFilter !== 'all' && skill.workDomains?.includes(workDomainFilter) !== true) return false

      if (categoryFilter !== 'all' && category !== categoryFilter) return false
      if (sourceFilter !== 'all' && source !== sourceFilter) return false
      if (creatorFilter !== 'all' && creatorKey !== creatorFilter) return false
      if (modeFilter !== 'all' && mode !== modeFilter) return false
      if (statusFilter === 'active' && !active) return false
      if (statusFilter === 'inactive' && active) return false
      if (queryTokens.length > 0) {
        const domainSearchText = (skill.workDomains || [])
          .map((id) => workDomainById.get(id))
          .filter((domain): domain is AvailableSkillWorkDomainCatalogFacet => Boolean(domain))
          .flatMap((domain) => [domain.id, domain.label, domain.labelEn, domain.description, domain.descriptionEn])
          .join(' ')
          .toLocaleLowerCase()
        const searchText = `${getSkillSearchText(skill)} ${domainSearchText}`
        if (!queryTokens.every((token) => searchText.includes(token))) return false
      }
      return true
    })
  }, [categoryFilter, creatorFilter, deferredQuery, isSkillActive, modeFilter, skills, sourceFilter, statusFilter, locale, workDomainById, workDomainFilter, favoritesOnly, favorites.names])

  useEffect(() => {
    if (!open || !selectedSkillName) return
    if (!filteredSkills.some((skill) => skill.name === selectedSkillName)) {
      setSelectedSkillName(null)
    }
  }, [filteredSkills, open, selectedSkillName])

  useEffect(() => {
    setSelectedDetailTab('overview')
  }, [selectedSkillName])

  const selectedSkill = useMemo(() => {
    if (!selectedSkillName) return null
    return filteredSkills.find((skill) => skill.name === selectedSkillName) || null
  }, [filteredSkills, selectedSkillName])

  const selectedDetailProjectRoot = useMemo(
    () => resolveSkillDetailProjectRoot(selectedSkill, projectRoot),
    [projectRoot, selectedSkill],
  )

  const visibleSkills = useMemo(
    () => filteredSkills.slice(visibleRange.start, visibleRange.end),
    [filteredSkills, visibleRange.end, visibleRange.start],
  )
  const topSpacerHeight = visibleRange.start * 112
  const bottomSpacerHeight = Math.max(filteredSkills.length - visibleRange.end, 0) * 112

  const hasFilters = favoritesOnly || query.trim() || workDomainFilter !== 'all' || categoryFilter !== 'all' || sourceFilter !== 'all' || creatorFilter !== 'all' || modeFilter !== 'all' || statusFilter !== 'all'
  const selectedActive = selectedSkill ? isSkillActive(selectedSkill.name) : false
  const selectedArguments = selectedSkill ? getSkillArgumentLabel(selectedSkill) : ''
  const disabledReason = !processorId ? t('skills.browser.saveBeforeBinding') : null
  const filteredSkillNames = useMemo(() => filteredSkills.map((skill) => skill.name), [filteredSkills])
  const selectedVisibleNames = useMemo(
    () => filteredSkillNames.filter((name) => selectedSkillNames.has(name)),
    [filteredSkillNames, selectedSkillNames],
  )
  const selectedCount = selectedVisibleNames.length
  const activeFilteredCount = useMemo(
    () => filteredSkillNames.filter((name) => isSkillActive(name)).length,
    [filteredSkillNames, isSkillActive],
  )
  const pendingSkillNameSet = useMemo(() => new Set(pendingSkillNames), [pendingSkillNames])
  const selectedActiveCount = useMemo(
    () => selectedVisibleNames.filter((name) => isSkillActive(name)).length,
    [isSkillActive, selectedVisibleNames],
  )
  const currentAreaSkillNames = workDomainFilter === 'all' ? [] : filteredSkillNames
  const currentAreaActiveCount = workDomainFilter === 'all' ? 0 : activeFilteredCount
  const bulkActionsDisabled = !processorId || !onBulkToggleSkills || bulkPending

  const toggleSelection = useCallback((skillName: string) => {
    setSelectedSkillNames((current) => {
      const next = new Set(current)
      if (next.has(skillName)) next.delete(skillName)
      else next.add(skillName)
      return next
    })
  }, [])

  const selectAllFiltered = useCallback(() => {
    setSelectedSkillNames(new Set(filteredSkillNames))
  }, [filteredSkillNames])

  const clearSelection = useCallback(() => setSelectedSkillNames(new Set()), [])

  const applyBulk = useCallback((names: string[], mode: 'enable' | 'disable' | 'replace') => {
    if (!processorId || !onBulkToggleSkills || names.length === 0 && mode !== 'replace') return
    onBulkToggleSkills(names, mode)
  }, [onBulkToggleSkills, processorId])

  const updateVisibleRange = useCallback(() => {
    const viewport = listViewportRef.current
    if (!viewport) return
    const rowHeight = 112
    const overscan = 8
    const start = Math.max(Math.floor(viewport.scrollTop / rowHeight) - overscan, 0)
    const end = Math.min(Math.ceil((viewport.scrollTop + viewport.clientHeight) / rowHeight) + overscan, filteredSkills.length)
    setVisibleRange({ start, end: Math.max(end, Math.min(filteredSkills.length, 40)) })
  }, [filteredSkills.length])

  useEffect(() => {
    setVisibleRange({ start: 0, end: Math.min(filteredSkills.length, 100) })
    if (listViewportRef.current) listViewportRef.current.scrollTop = 0
  }, [categoryFilter, creatorFilter, deferredQuery, filteredSkills.length, modeFilter, sourceFilter, statusFilter, workDomainFilter])

  useEffect(() => {
    setCategoryFilter('all')
  }, [workDomainFilter])

  useEffect(() => {
    if (workDomainFilter === 'all') return
    if (!workDomains?.some((domain) => domain.id === workDomainFilter)) setWorkDomainFilter('all')
  }, [workDomainFilter, workDomains])

  useEffect(() => {
    if (!open || selectedDetailTab !== 'files' || !selectedSkill?.name) return

    const controller = new AbortController()
    setSelectedSkillPackage(null)
    setSelectedSkillPackageError(null)
    setSelectedSkillPackageLoading(true)
    setSelectedPackageFilePath(null)
    setSelectedPackageFile(null)
    setSelectedPackageFileError(null)

    loadAvailableSkillPackage(selectedSkill.name, selectedDetailProjectRoot, {
      signal: controller.signal,
      processorId,
    })
      .then((skillPackage) => {
        setSelectedSkillPackage(skillPackage)
        const defaultFile = skillPackage.entries.find((entry) => entry.kind === 'file' && entry.path === 'SKILL.md')
          || skillPackage.entries.find((entry) => entry.kind === 'file')
        setSelectedPackageFilePath(defaultFile?.path || null)
      })
      .catch((error) => {
        if (controller.signal.aborted) return
        setSelectedSkillPackageError(error instanceof Error ? { message: error.message } : { translationKey: 'skills.browser.loadPackageFailed' })
      })
      .finally(() => {
        if (!controller.signal.aborted) setSelectedSkillPackageLoading(false)
      })

    return () => controller.abort()
  }, [open, processorId, selectedDetailProjectRoot, selectedDetailTab, selectedSkill?.name])

  useEffect(() => {
    if (!open || selectedDetailTab !== 'files' || !selectedSkill?.name || !selectedPackageFilePath) return

    const controller = new AbortController()
    setSelectedPackageFile(null)
    setSelectedPackageFileError(null)
    setSelectedPackageFileLoading(true)

    loadAvailableSkillPackageFile(selectedSkill.name, selectedPackageFilePath, selectedDetailProjectRoot, {
      signal: controller.signal,
      processorId,
    })
      .then(setSelectedPackageFile)
      .catch((error) => {
        if (controller.signal.aborted) return
        setSelectedPackageFileError(error instanceof Error ? { message: error.message } : { translationKey: 'skills.browser.readPackageFailed' })
      })
      .finally(() => {
        if (!controller.signal.aborted) setSelectedPackageFileLoading(false)
      })

    return () => controller.abort()
  }, [open, processorId, selectedDetailProjectRoot, selectedDetailTab, selectedPackageFilePath, selectedSkill?.name])

  const resetFilters = useCallback(() => {

    setFavoritesOnly(false)
    setQuery('')
    setWorkDomainFilter('all')
    setCategoryFilter('all')
    setSourceFilter('all')
    setCreatorFilter('all')
    setModeFilter('all')
    setStatusFilter('all')
  }, [])

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="full"
      mobileLayout="fullscreen"
      showCloseButton={false}
      className="modal-solid skill-browser-modal relative flex h-[92vh] !max-h-[92vh] !max-w-[96vw] flex-col overflow-hidden rounded-[22px] bg-ide-bg !p-0"
    >
      <header className="skill-browser-modal__header relative shrink-0 px-5 py-4 sm:px-6">
        <button
          type="button"
          onClick={onClose}
          className="absolute right-3 top-3 inline-flex h-9 w-9 items-center justify-center rounded-xl bg-transparent text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text focus:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/50 sm:right-4 sm:top-4"
          aria-label={t('skills.browser.close')}
        >
          <X size={18} />
        </button>
        <div className="flex items-center justify-between gap-2 pr-11 sm:pr-12 lg:gap-4">
          <div className="flex min-w-0 items-center gap-3">
            <div className="sk-tile h-11 w-11 rounded-2xl">
              <SkillGlyph size={23} inheritColor />
            </div>
            <div className="min-w-0">
              <h2 className="text-lg font-bold tracking-tight text-ide-text">{t('skills.browser.title')}</h2>
              <p className="mt-0.5 text-xs font-medium text-ide-muted">
                {t('skills.browser.count', { active: activeCount, total: skills.length })}
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button type="button" onClick={() => setAuthorSettingsOpen(true)} className="min-h-9 rounded-xl bg-ide-panel px-3 text-xs font-semibold text-ide-text hover:bg-ide-hover">{t('skills.author.manage')}</button>
            {/* Global recovery entry point: trash and quarantine are reachable
                without a selected Skill, so a rejected use never strands the owner. */}
            <SkillLibraryHistory onRefresh={onRefresh} />
            {onRefresh && (
              <button
                type="button"
                onClick={onRefresh}
                disabled={loading}

                aria-label={t('skills.browser.syncCatalog')}
                className="inline-flex h-9 items-center gap-2 rounded-xl bg-ide-panel px-3 text-xs font-semibold text-ide-text transition-colors hover:bg-ide-hover disabled:cursor-wait disabled:opacity-60"
              >
                {loading ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
                <span className="hidden sm:inline">{t('skills.browser.syncCatalog')}</span>
              </button>
            )}
          </div>
        </div>

        <div className="mt-4 grid gap-3 xl:grid-cols-[minmax(300px,1fr)_auto_auto] xl:items-center">
          <div className="focus-owner-shell relative rounded-2xl bg-ide-bg">
            <Search size={15} className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-ide-muted" />
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder={t('skills.browser.searchPlaceholder')}
              aria-label={t('skills.browser.searchLabel')}
              className="focus-owner-input h-11 w-full pl-10 pr-10 text-sm text-ide-text placeholder:text-ide-muted"
            />
            {query && (
              <button
                type="button"
                onClick={() => setQuery('')}
                className="absolute right-3 top-1/2 -translate-y-1/2 rounded-full p-1 text-ide-muted transition-colors hover:bg-ide-border hover:text-ide-text"
                aria-label={t('skills.browser.clearSearch')}
              >
                <X size={14} />
              </button>
            )}
          </div>

          <button type="button" aria-expanded={mobileFiltersOpen} aria-controls="skill-browser-mobile-filters" onClick={() => setMobileFiltersOpen((value) => !value)} className="inline-flex min-h-9 items-center gap-2 rounded-lg px-2 text-[13px] font-semibold text-ide-muted hover:bg-ide-hover focus-visible:outline sm:hidden">
            <SlidersHorizontal size={14} aria-hidden />{t('skills.browser.favorites.moreFilters')}
          </button>
          <div id="skill-browser-mobile-filters" className={mobileFiltersOpen ? 'contents' : 'hidden sm:contents'}>
          {workDomains !== null && (
            <div className="grid grid-cols-2 gap-2 lg:hidden">
              <select
                value={workDomainFilter}
                aria-label={t('skills.browser.workAreas')}
                onChange={(event) => setWorkDomainFilter(event.target.value)}
                className="skill-browser-filter calm-focus-field h-11 min-w-0 rounded-xl border-0 bg-ide-panel px-3 text-xs font-semibold text-ide-text outline-none"
              >
                <option value="all">{t('skills.browser.allWorkAreas')}</option>
                {workDomains.map((domain) => (
                  <option key={domain.id} value={domain.id}>{getWorkDomainLabel(domain)} ({domain.count})</option>
                ))}
              </select>
              <select
                value={categoryFilter}
                aria-label={t('skills.browser.categories')}
                onChange={(event) => setCategoryFilter(event.target.value)}
                className="skill-browser-filter calm-focus-field h-11 min-w-0 rounded-xl border-0 bg-ide-panel px-3 text-xs font-semibold text-ide-text outline-none"
              >
                <option value="all">{t('skills.browser.allCategories')} ({skillsInWorkDomain.length})</option>
                {categories.map(([category, count]) => (
                  <option key={category} value={category}>{category} ({count})</option>
                ))}
              </select>
            </div>
          )}

          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <div className="relative min-w-[160px] flex-1 sm:flex-none">
              <SlidersHorizontal size={14} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted" />
              <select
                value={sourceFilter}
                aria-label={t('skills.browser.filterSource')}
                onChange={(event) => setSourceFilter(event.target.value)}
                className="skill-browser-filter calm-focus-field h-11 w-full rounded-xl border-0 bg-ide-panel pl-9 pr-8 text-xs font-semibold text-ide-text outline-none transition-colors hover:bg-ide-hover"
              >
                <option value="all">{t('skills.browser.allSources', { count: skills.length })}</option>
                {sources.map(([source, count]) => (
                  <option key={source} value={source}>
                    {getSkillSourceVisual(source).label} ({count})
                  </option>
                ))}
              </select>
            </div>
            <div className="relative min-w-[180px] flex-1 sm:flex-none">
              <SlidersHorizontal size={14} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted" />
              <select
                aria-label={t('skills.browser.filterCreator')}
                value={creatorFilter}
                onChange={(event) => setCreatorFilter(event.target.value)}
                className="skill-browser-filter calm-focus-field h-11 w-full rounded-xl border-0 bg-ide-panel pl-9 pr-8 text-xs font-semibold text-ide-text outline-none transition-colors hover:bg-ide-hover"
              >
                <option value="all">{t('skills.browser.allCreators', { count: skills.length })}</option>
                {creators.map(([key, creator]) => (
                  <option key={key} value={key}>
                    {creator.unknown ? t('skills.browser.unknownCreator') : creator.label} ({creator.count})
                  </option>
                ))}
              </select>
            </div>
            <div className="relative min-w-[142px] flex-1 sm:flex-none">
              <SlidersHorizontal size={14} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted" />
              <select
                aria-label={t('skills.browser.filterMode')}
                value={modeFilter}
                onChange={(event) => setModeFilter(event.target.value)}
                className="skill-browser-filter calm-focus-field h-11 w-full rounded-xl border-0 bg-ide-panel pl-9 pr-8 text-xs font-semibold text-ide-text outline-none transition-colors hover:bg-ide-hover"
              >
                <option value="all">{t('skills.browser.allModes')}</option>
                {modes.map((mode) => (
                  <option key={mode} value={mode}>
                    {getSkillModeLabel(mode)}
                  </option>
                ))}
              </select>
            </div>
          </div>

          </div>
        </div>
      </header>

      <div className="skill-browser-modal__body flex min-h-0 flex-1 overflow-hidden">
        <aside className={clsx('skill-browser-modal__sidebar w-[260px] shrink-0 flex-col px-3 py-4', selectedSkill ? 'hidden xl:flex' : 'hidden lg:flex')}>
          <div className="flex items-center justify-between px-2 pb-3">
            <div className="text-[10px] font-bold uppercase tracking-[0.18em] text-ide-muted">{t('skills.browser.workAreas')}</div>
            <span className="text-[10px] tabular-nums text-ide-muted">{workDomains?.length || 0}</span>
          </div>
          {workDomains === null ? (
            <div className="rounded-xl border border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)] px-3 py-3 text-xs leading-relaxed text-[color:var(--status-warning-text)]">
              <div className="font-semibold">{t('skills.browser.taxonomyUnavailable')}</div>
              <div className="mt-1 opacity-85">{t('skills.browser.taxonomyUnavailableHint')}</div>
            </div>
          ) : (
            <div className="min-h-0 flex-1 space-y-1 overflow-y-auto pr-1 custom-scrollbar">
              <button
                type="button"
                onClick={() => setWorkDomainFilter('all')}
                aria-pressed={workDomainFilter === 'all'}
                aria-label={t('skills.browser.filterAllWorkAreas', { count: skills.length })}
                className={clsx(
                  'flex w-full items-center gap-2.5 rounded-xl px-3 py-2.5 text-left text-xs transition-colors',
                  workDomainFilter === 'all' ? 'bg-ide-active text-ide-text' : 'text-ide-muted hover:bg-ide-hover hover:text-ide-text',
                )}
              >
                <span className="h-1.5 w-1.5 rounded-full bg-ide-muted/60" />
                <span className="min-w-0 flex-1 truncate font-semibold">{t('skills.browser.allWorkAreas')}</span>
                <span className="tabular-nums opacity-75">{skills.length}</span>
              </button>
              {workDomains.map((domain) => (
                <button
                  key={domain.id}
                  type="button"
                  onClick={() => setWorkDomainFilter(domain.id)}
                  aria-pressed={workDomainFilter === domain.id}
                  aria-label={t('skills.browser.filterWorkArea', { area: getWorkDomainLabel(domain), count: domain.count })}
                  className={clsx(
                    'w-full rounded-xl px-3 py-2.5 text-left transition-colors',
                    workDomainFilter === domain.id ? 'bg-ide-active text-ide-text' : 'text-ide-muted hover:bg-ide-hover hover:text-ide-text',
                  )}
                >
                  <span className="flex items-center gap-2.5 text-xs">
                    <span className={clsx('sk-dot sk-dot--sm', getSkillCategoryHueClass(domain.id))} />
                    <span className="min-w-0 flex-1 truncate font-semibold">{getWorkDomainLabel(domain)}</span>
                    <span className="tabular-nums opacity-75">{domain.count}</span>
                  </span>
                  <span className="mt-1 block line-clamp-2 pl-4 text-[10px] leading-relaxed opacity-75">{getWorkDomainDescription(domain)}</span>
                </button>
              ))}
            </div>
          )}

          <div className="mt-4 border-t border-ide-border/60 pt-4">
            <div className="flex items-center justify-between px-2 pb-2">
              <div className="text-[10px] font-bold uppercase tracking-[0.18em] text-ide-muted">{t('skills.browser.categories')}</div>
              <span className="text-[10px] tabular-nums text-ide-muted">{categories.length}</span>
            </div>
            <div className="max-h-[32vh] space-y-1 overflow-y-auto pr-1 custom-scrollbar">
              <button
                type="button"
                onClick={() => setCategoryFilter('all')}
                aria-pressed={categoryFilter === 'all'}
                aria-label={t('skills.browser.filterAllCategory', { count: skillsInWorkDomain.length })}
                className={clsx(
                  'flex w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left text-xs transition-colors',
                  categoryFilter === 'all' ? 'bg-ide-active text-ide-text' : 'text-ide-muted hover:bg-ide-hover hover:text-ide-text',
                )}
              >
                <span className="h-1.5 w-1.5 rounded-full bg-ide-muted/60" />
                <span className="min-w-0 flex-1 truncate font-semibold">{t('skills.browser.allCategories')}</span>
                <span className="tabular-nums opacity-75">{skillsInWorkDomain.length}</span>
              </button>
              {categories.map(([category, count]) => (
                <button
                  key={category}
                  type="button"
                  onClick={() => setCategoryFilter(category)}
                  aria-pressed={categoryFilter === category}
                  aria-label={t('skills.browser.filterCategory', { category, count })}
                  className={clsx(
                    'flex w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left text-xs transition-colors',
                    categoryFilter === category ? 'bg-ide-active text-ide-text' : 'text-ide-muted hover:bg-ide-hover hover:text-ide-text',
                  )}
                >
                  <span className={clsx('sk-dot sk-dot--sm', getSkillCategoryHueClass(category))} />
                  <span className="min-w-0 flex-1 truncate font-semibold" title={category}>{category}</span>
                  <span className="tabular-nums opacity-75">{count}</span>
                </button>
              ))}
            </div>
          </div>
        </aside>

        <main className={clsx('skill-browser-modal__main min-w-0 flex-1 flex-col overflow-hidden', selectedSkill ? 'hidden xl:flex' : 'flex')}>
          {(limitations.length > 0 || !processorId || statusMessage || error) && (
            <div className="shrink-0 space-y-2 border-b border-ide-border/60 px-5 py-3">
              {limitations.length > 0 && (
                <div className="rounded-xl border border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)] px-3 py-2 text-xs leading-relaxed text-[color:var(--status-warning-text)]">
                  {limitations[0].message}
                </div>
              )}
              {!processorId && (
                <div className="rounded-xl border border-ide-border/70 px-3 py-2 text-xs leading-relaxed text-ide-muted">
                  {disabledReason}
                </div>
              )}
              {statusMessage && !error && (
                <div className="inline-flex items-center gap-2 rounded-xl border border-ide-border/70 px-3 py-2 text-xs leading-relaxed text-ide-muted">
                  {loading && <Loader2 size={13} className="shrink-0 animate-spin" />}
                  {statusMessage}
                </div>
              )}
              {error && (
                <div className="rounded-xl border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-3 py-2 text-xs leading-relaxed text-[color:var(--status-danger-text)]">
                  {error}
                </div>
              )}
            </div>
          )}

          <div className="flex shrink-0 flex-wrap items-center gap-2 px-5 pt-3" role="group" aria-label={t('skills.browser.favorites.filter')}>
            {([false, true] as const).map((only) => <button
              key={String(only)} type="button" aria-pressed={favoritesOnly === only}
              onClick={() => setFavoritesOnly(only)}
              className={clsx('min-h-9 rounded-lg px-3 py-2 text-[13px] font-semibold leading-relaxed focus-visible:outline focus-visible:outline-2 focus-visible:outline-ide-accent', favoritesOnly === only ? 'bg-ide-active text-ide-text' : 'text-ide-muted hover:bg-ide-hover')}
            >{t(only ? 'skills.browser.favorites.only' : 'skills.browser.favorites.all')} <span className="ml-1 tabular-nums">{only ? (favorites.ready ? favoriteCount : '—') : skills.length}</span></button>)}
            {favorites.loading && <span role="status" className="text-[13px] text-ide-muted">{t('skills.browser.favorites.loading')}</span>}
          </div>
          <div className="flex shrink-0 flex-wrap items-center gap-2 px-5 pt-2" role="group" aria-label={t('skills.browser.filterStatus')}>
            <span className="mr-0.5 text-[11px] font-bold uppercase tracking-[0.14em] text-ide-muted">{t('skills.browser.status.heading')}</span>
            {STATUS_FILTERS.map((filter) => {
              const count = filter.value === 'active' ? activeCount : filter.value === 'inactive' ? inactiveCount : null
              return (
                <button
                  key={filter.value}
                  type="button"
                  onClick={() => setStatusFilter(filter.value)}
                  aria-pressed={statusFilter === filter.value}
                  className={clsx('min-h-9 rounded-lg px-3 py-2 text-[13px] font-semibold leading-relaxed focus-visible:outline focus-visible:outline-2 focus-visible:outline-ide-accent', statusFilter === filter.value ? 'bg-ide-active text-ide-text' : 'text-ide-muted hover:bg-ide-hover')}
                >
                  {t(filter.label)}
                  {count !== null && <span className="ml-1 tabular-nums">{count}</span>}
                </button>
              )
            })}
          </div>
          {favorites.error && <div role="alert" className="flex shrink-0 flex-wrap items-center gap-2 px-5 pt-2 text-[13px] leading-relaxed text-[color:var(--status-danger-text)]">
            <span>{t(favorites.error === 'load' ? 'skills.browser.favorites.loadFailed' : 'skills.browser.favorites.saveFailed')}</span>
            {favorites.error === 'load' && <button type="button" onClick={() => void loadSkillFavorites()} className="rounded-lg px-2 py-2 font-semibold underline focus-visible:outline">{t('skills.browser.favorites.retry')}</button>}
          </div>}

          <div className="skill-browser-list-toolbar shrink-0 px-5 py-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="min-w-0 text-sm font-semibold text-ide-text">
                {t('skills.browser.shown', { count: filteredSkills.length, active: activeFilteredCount })}
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  onClick={selectAllFiltered}
                  disabled={filteredSkillNames.length === 0 || bulkPending}
                  className="inline-flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-xs font-semibold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-40"
                >
                  <CheckSquare2 size={14} />
                  {t('skills.browser.selectFiltered')}
                </button>
                {selectedCount > 0 && (
                  <button
                    type="button"
                    onClick={clearSelection}
                    disabled={bulkPending}
                    className="inline-flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-xs font-semibold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-40"
                  >
                    <MinusSquare size={14} />
                    {t('skills.browser.clear')}
                  </button>
                )}
                {hasFilters && (
                  <button
                    type="button"
                    onClick={resetFilters}
                    disabled={bulkPending}
                    className="h-8 rounded-lg px-2.5 text-xs font-semibold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-40"
                  >
                    {t('skills.browser.resetFilters')}
                  </button>
                )}
              </div>
            </div>

            {onBulkToggleSkills && (selectedCount > 0 || bulkPending || workDomainFilter !== 'all') && (
              <div className="mt-2 flex flex-wrap items-center gap-2 rounded-xl bg-ide-panel/70 p-2">
                <div className="mr-1 min-w-[120px] text-xs font-semibold text-ide-muted">
                  {bulkPending ? (
                    <span className="inline-flex items-center gap-1.5 text-ide-text">
                      <Loader2 size={13} className="animate-spin" />
                      {t('skills.browser.updating', { count: pendingSkillNames.length || filteredSkillNames.length })}
                    </span>
                  ) : selectedCount > 0 ? (
                    t('skills.browser.selectedSummary', { count: selectedCount, active: selectedActiveCount })
                  ) : (
                    t('skills.browser.bulkActions')
                  )}
                </div>

                <div className="flex items-center gap-1 rounded-lg bg-ide-bg/80 p-1">
                  <span className="px-1.5 text-[10px] font-bold uppercase tracking-[0.12em] text-ide-muted">{t('skills.browser.selected')}</span>
                  <button
                    type="button"
                    onClick={() => applyBulk(selectedVisibleNames, 'enable')}
                    disabled={bulkActionsDisabled || selectedCount === 0 || selectedActiveCount === selectedCount}
                    className="rounded-md px-2 py-1 text-[11px] font-bold text-[color:var(--status-success-text)] transition-colors hover:bg-ide-hover disabled:cursor-not-allowed disabled:opacity-35"
                  >
                    {t('skills.browser.enable')}
                  </button>
                  <button
                    type="button"
                    onClick={() => applyBulk(selectedVisibleNames, 'disable')}
                    disabled={bulkActionsDisabled || selectedActiveCount === 0}
                    className="rounded-md px-2 py-1 text-[11px] font-bold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:cursor-not-allowed disabled:opacity-35"
                  >
                    {t('skills.browser.disable')}
                  </button>
                </div>

                {workDomainFilter !== 'all' && (
                  <div className="flex items-center gap-1 rounded-lg bg-ide-bg/80 p-1">
                    <span className="max-w-[170px] truncate px-1.5 text-[10px] font-bold uppercase tracking-[0.12em] text-ide-muted" title={currentWorkDomain ? getWorkDomainLabel(currentWorkDomain) : workDomainFilter}>
                      {t('skills.browser.workArea')}
                    </span>
                    <button
                      type="button"
                      onClick={() => applyBulk(currentAreaSkillNames, 'enable')}
                      disabled={bulkActionsDisabled || currentAreaSkillNames.length === 0 || currentAreaActiveCount === currentAreaSkillNames.length}
                      className="rounded-md px-2 py-1 text-[11px] font-bold text-[color:var(--status-success-text)] transition-colors hover:bg-ide-hover disabled:cursor-not-allowed disabled:opacity-35"
                    >
                      {t('skills.browser.enable')}
                    </button>
                    <button
                      type="button"
                      onClick={() => applyBulk(currentAreaSkillNames, 'disable')}
                      disabled={bulkActionsDisabled || currentAreaActiveCount === 0}
                      className="rounded-md px-2 py-1 text-[11px] font-bold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:cursor-not-allowed disabled:opacity-35"
                    >
                      {t('skills.browser.disable')}
                    </button>
                  </div>
                )}

                <div className="flex items-center gap-1 rounded-lg bg-ide-bg/80 p-1">
                  <span className="px-1.5 text-[10px] font-bold uppercase tracking-[0.12em] text-ide-muted">{t('skills.browser.filtered')}</span>
                  <button
                    type="button"
                    onClick={() => applyBulk(filteredSkillNames, 'enable')}
                    disabled={bulkActionsDisabled || filteredSkillNames.length === 0 || activeFilteredCount === filteredSkillNames.length}
                    className="rounded-md px-2 py-1 text-[11px] font-bold text-[color:var(--status-success-text)] transition-colors hover:bg-ide-hover disabled:cursor-not-allowed disabled:opacity-35"
                  >
                    {t('skills.browser.enable')}
                  </button>
                  <button
                    type="button"
                    onClick={() => applyBulk(filteredSkillNames, 'disable')}
                    disabled={bulkActionsDisabled || activeFilteredCount === 0}
                    className="rounded-md px-2 py-1 text-[11px] font-bold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:cursor-not-allowed disabled:opacity-35"
                  >
                    {t('skills.browser.disable')}
                  </button>
                </div>
              </div>
            )}
          </div>

          <div
            ref={listViewportRef}
            onScroll={updateVisibleRange}
            className="min-h-0 flex-1 overflow-y-auto custom-scrollbar"
          >
            {loading && skills.length === 0 ? (
              <SkillBrowserLoadingRows />
            ) : filteredSkills.length === 0 ? (
              <div className="flex min-h-full flex-col items-center justify-center gap-3 px-6 py-12 text-center">
                <SkillGlyph size={34} quiet />
                <div className="text-base font-semibold text-ide-text">{t(favoritesOnly ? 'skills.browser.favorites.empty' : 'skills.browser.noMatches')}</div>
                <p className="max-w-[360px] text-sm leading-relaxed text-ide-muted">
                  {t(favoritesOnly ? 'skills.browser.favorites.emptyHint' : 'skills.browser.noMatchesHint')}
                </p>
                {hasFilters && (
                  <button
                    type="button"
                    onClick={resetFilters}
                    className="rounded-xl border border-ide-border bg-ide-panel px-3 py-2 text-xs font-semibold text-ide-text transition-colors hover:bg-ide-hover"
                  >
                    {t('skills.browser.showAll')}
                  </button>
                )}
              </div>
            ) : (
              <div className="space-y-1 px-2 py-2">
                {topSpacerHeight > 0 && <div aria-hidden style={{ height: topSpacerHeight }} />}
                {visibleSkills.map((skill) => {
                  const active = isSkillActive(skill.name)
                  const pending = pendingSkillName === skill.name || pendingSkillNameSet.has(skill.name)
                  const visual = getSkillSourceVisual(skill.sourceKind)
                  const detailSelected = selectedSkill?.name === skill.name
                  const bulkSelected = selectedSkillNames.has(skill.name)
                  const argumentLabel = getSkillArgumentLabel(skill)
                  const categoryHueClass = getSkillCategoryHueClass(skill.category)

                  const workDomainSummary = getSkillWorkDomainSummary(skill)

                  return (
                    <article
                      key={`${skill.sourceKind}:${skill.name}`}
                      className={clsx(
                        'skill-browser-row group flex h-[112px] items-center gap-3 overflow-hidden rounded-xl px-4 py-3 transition-colors',
                        active ? visual.rowClass : 'bg-transparent',
                        detailSelected ? 'skill-browser-row--selected bg-ide-active/70' : '',
                      )}
                    >
                      <button
                        type="button"
                        onClick={() => toggleSelection(skill.name)}
                        disabled={bulkPending}
                        aria-label={t(bulkSelected ? 'skills.browser.deselectSkill' : 'skills.browser.selectSkill', { name: skill.displayName })}
                        aria-pressed={bulkSelected}
                        className={clsx(
                          'inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg transition-colors disabled:opacity-50',
                          bulkSelected
                            ? 'bg-ide-active text-ide-accent'
                            : 'bg-ide-panel text-ide-muted hover:bg-ide-hover hover:text-ide-text',
                        )}
                      >
                        {bulkSelected ? <CheckSquare2 size={15} /> : <span className="h-3.5 w-3.5 rounded-[3px] border border-current" />}
                      </button>

                      <button
                        type="button"
                        onClick={(event) => { detailOpenerRef.current = event.currentTarget; setSelectedSkillName(skill.name) }}
                        className="skill-browser-row__open flex min-w-0 flex-1 items-start gap-3 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/55 focus-visible:ring-offset-2 focus-visible:ring-offset-ide-bg"
                      >
                        <span className={clsx(
                          'sk-tile relative mt-0.5 h-10 w-10 shrink-0 overflow-visible',
                          categoryHueClass,
                          !active && 'sk-***REDACTED***',
                        )}>
                          <SkillGlyph size={20} inheritColor iconUrl={iconUrlFor(skill)} fill />
                          {active && (
                            <span className="absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full border-2 border-ide-bg bg-[color:var(--status-success-text)]" />
                          )}
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="flex flex-wrap items-center gap-1.5">
                            <span className="skill-browser-row__title truncate text-sm font-semibold text-ide-text">{skill.displayName}</span>
                            {workDomainSummary && (
                              <span className="sk-chip max-w-[190px] truncate bg-ide-active text-ide-text" title={workDomainSummary}>
                                {workDomainSummary}
                              </span>
                            )}
                            <span className={clsx('sk-chip max-w-[180px] truncate', categoryHueClass)}>
                              {getSkillCategoryLabel(skill.category)}
                            </span>
                            <span className="sk-chip sk-***REDACTED***">{visual.label}</span>
                            <span className="sk-chip sk-***REDACTED***">{getSkillModeLabel(skill.mode)}</span>
                          </span>
                          <span className="skill-browser-row__identity mt-0.5 flex min-w-0 items-center gap-1 text-[11px] text-ide-muted">
                            <span className="truncate font-mono">{skill.name}</span>
                            <span aria-hidden>·</span>
                            <span className="truncate">{skill.creator ? t('skills.browser.byCreator', { name: getSkillCreatorLabel(skill) }) : t('skills.browser.creatorUnknown')}</span>
                          </span>
                          <span className="mt-1 block max-w-[780px] truncate text-xs leading-relaxed text-ide-muted">
                            {skill.description}
                          </span>
                          {argumentLabel && (
                            <span className="skill-browser-row__arguments mt-1 inline-flex max-w-full rounded-lg px-2 py-0.5 text-[10px] text-ide-muted ring-1">
                              <span className="mr-1 font-semibold">{t('skills.browser.argumentsShort')}</span>
                              <span className="truncate">{argumentLabel}</span>
                            </span>
                          )}
                        </span>
                      </button>

                      <SkillFavoriteButton name={skill.name} displayName={skill.displayName} projectRoot={projectRoot} processorId={processorId} />
                      <SkillRatingButtons name={skill.name} displayName={skill.displayName} />

                      <SkillStatusSwitch
                        checked={active}
                        disabled={!processorId || bulkPending}
                        loading={pending}
                        compact
                        label={t(active ? 'skills.browser.disableSkill' : 'skills.browser.enableSkill', { name: skill.displayName })}
                        onClick={() => onToggleSkill(skill.name, !active)}
                      />
                    </article>
                  )
                })}
                {bottomSpacerHeight > 0 && <div aria-hidden style={{ height: bottomSpacerHeight }} />}
              </div>
            )}
          </div>
        </main>

        <aside className={clsx('skill-browser-modal__detail min-w-0 shrink-0 flex-col', selectedSkill ? 'flex w-full xl:w-[520px]' : 'hidden w-[520px] xl:flex')}>
          {selectedSkill ? (
            <div className="flex min-h-0 flex-1 flex-col">
              <div className="skill-browser-detail-header p-5 pb-4">

                <button type="button" className="mb-3 min-h-9 rounded-lg px-2 text-[13px] font-semibold text-ide-text hover:bg-ide-hover focus-visible:outline xl:hidden" onClick={() => {
                  setSelectedSkillName(null)
                  requestAnimationFrame(() => detailOpenerRef.current?.focus())
                }}>{t('skills.browser.favorites.backToList')}</button>
                <div className="mb-4 flex items-start justify-between gap-3">
                  <div className={clsx(
                    'sk-tile h-14 w-14 rounded-3xl',
                    getSkillCategoryHueClass(selectedSkill.category),
                    !selectedActive && 'sk-tile--quiet',
                  )}>
                    <SkillGlyph size={26} inheritColor iconUrl={iconUrlFor(selectedSkill)} fill />
                  </div>
                  <SkillFavoriteButton name={selectedSkill.name} displayName={selectedSkill.displayName} projectRoot={projectRoot} processorId={processorId} />
                  <SkillRatingButtons name={selectedSkill.name} displayName={selectedSkill.displayName} />
                  <SkillStatusSwitch
                    checked={selectedActive}
                    disabled={!processorId || bulkPending}
                    loading={pendingSkillName === selectedSkill.name || pendingSkillNameSet.has(selectedSkill.name)}
                    label={t(selectedActive ? 'skills.browser.disableSkill' : 'skills.browser.enableSkill', { name: selectedSkill.displayName })}
                    onClick={() => onToggleSkill(selectedSkill.name, !selectedActive)}
                  />
                </div>
                <h3 className="break-words text-lg font-bold leading-relaxed text-ide-text">{selectedSkill.displayName}</h3>
                <p className="mt-1 break-all font-mono text-[11px] text-ide-muted">{selectedSkill.name}</p>
                <p className="mt-1 text-[11px] text-ide-muted">
                  {selectedSkill.creator ? t('skills.browser.createdBy', { name: getSkillCreatorLabel(selectedSkill), kind: getSkillCreatorKindLabel(selectedSkill) }) : t('skills.browser.creatorUnknown')}
                </p>
                {selectedSkill.provenance?.source && (
                  <p className="mt-0.5 break-all font-mono text-[11px] text-ide-muted">
                    {t('skills.browser.sourceLocator', { url: selectedSkill.provenance.source })}
                  </p>
                )}
              </div>

              <div className="skill-browser-detail-tabs flex shrink-0 gap-5 px-5" role="tablist" aria-label={t('skills.browser.detailSections')}>
                {(['overview', 'files', 'usage', 'community', 'lifecycle'] as const).map((tab) => (
                  <button
                    key={tab}
                    type="button"
                    role="tab"
                    aria-selected={selectedDetailTab === tab}
                    onClick={() => setSelectedDetailTab(tab)}
                    className={clsx(
                      'skill-browser-detail-tab h-11 text-xs font-bold capitalize transition-colors',
                      selectedDetailTab === tab ? 'is-active text-ide-text' : 'text-ide-muted hover:text-ide-text',
                    )}
                  >
                    {t(`skills.browser.tabs.${tab}`)}
                  </button>
                ))}
              </div>

              <div className="min-h-0 flex-1 overflow-hidden">
                {selectedDetailTab === 'overview' && (
                  <div className="h-full space-y-6 overflow-y-auto p-5 custom-scrollbar">
                    <section>
                      <div className="mb-2 text-[10px] font-bold uppercase tracking-[0.18em] text-ide-muted">{t('skills.browser.description')}</div>
                      <p className="text-sm leading-relaxed text-ide-text">{selectedSkill.description}</p>
                    </section>

                    <SkillIconEditor
                      key={`icon:${selectedSkill.name}`}
                      name={selectedSkill.name}
                      iconUrl={iconUrlFor(selectedSkill)}
                      onChanged={(next) => setIconOverrides((current) => ({ ...current, [selectedSkill.name]: next }))}
                    />

                    <section className="grid grid-cols-2 gap-2 text-xs">
                      <div className="rounded-xl bg-ide-panel/70 p-3">
                        <div className="text-[10px] font-bold uppercase tracking-[0.16em] text-ide-muted">{t('skills.browser.source')}</div>
                        <div className="mt-1 font-semibold text-ide-text">{getSkillSourceVisual(selectedSkill.sourceKind).label}</div>
                      </div>
                      <div className="rounded-xl bg-ide-panel/70 p-3">
                        <div className="text-[10px] font-bold uppercase tracking-[0.16em] text-ide-muted">{t('skills.browser.mode')}</div>
                        <div className="mt-1 font-semibold text-ide-text">{getSkillModeLabel(selectedSkill.mode)}</div>
                      </div>
                      {getSkillWorkDomainSummary(selectedSkill) && (
                        <div className="col-span-2 rounded-xl bg-ide-panel/70 p-3">
                          <div className="text-[10px] font-bold uppercase tracking-[0.16em] text-ide-muted">{t('skills.browser.workAreas')}</div>
                          <div className="mt-1 font-semibold text-ide-text">{getSkillWorkDomainSummary(selectedSkill)}</div>
                        </div>
                      )}
                      <div className="col-span-2 rounded-xl bg-ide-panel/70 p-3">
                        <div className="text-[10px] font-bold uppercase tracking-[0.16em] text-ide-muted">{t('skills.browser.category')}</div>
                        <div className="mt-1 font-semibold text-ide-text">{getSkillCategoryLabel(selectedSkill.category)}</div>
                      </div>
                      {selectedArguments && (
                        <div className="col-span-2 rounded-xl bg-ide-panel/70 p-3">
                          <div className="text-[10px] font-bold uppercase tracking-[0.16em] text-ide-muted">{t('skills.browser.arguments')}</div>
                          <div className="mt-1 leading-relaxed text-ide-text">{selectedArguments}</div>
                        </div>
                      )}
                    </section>

                    {selectedSkill.tags && selectedSkill.tags.length > 0 && (
                      <section>
                        <div className="mb-2 text-[10px] font-bold uppercase tracking-[0.18em] text-ide-muted">{t('skills.browser.tags')}</div>
                        <div className="flex flex-wrap gap-1.5">
                          {selectedSkill.tags.map((tag) => (
                            <span key={tag} className="rounded-full bg-ide-panel px-2.5 py-1 text-[11px] font-semibold text-ide-muted">
                              {tag}
                            </span>
                          ))}
                        </div>
                      </section>
                    )}
                  </div>
                )}

                {selectedDetailTab === 'files' && (
                  <div className="skill-browser-package-view grid h-full min-h-0 grid-cols-[190px_minmax(0,1fr)]">
                    <div className="skill-browser-file-tree min-h-0 overflow-y-auto px-3 py-4 custom-scrollbar">
                      <div className="mb-2 flex items-center justify-between gap-2 px-2 text-[10px] font-bold uppercase tracking-[0.16em] text-ide-muted">
                        <span className="flex items-center gap-2"><FolderTree size={13} /> {t('skills.browser.root')}</span>
                        {selectedSkillPackageLoading && <Loader2 size={12} className="animate-spin" />}
                      </div>
                      {selectedSkillPackageError ? (
                        <div className="rounded-lg bg-[color:var(--status-danger-surface)] px-2.5 py-2 text-[11px] leading-relaxed text-[color:var(--status-danger-text)]">
                          {'translationKey' in selectedSkillPackageError ? t(selectedSkillPackageError.translationKey) : selectedSkillPackageError.message}
                        </div>
                      ) : selectedSkillPackage?.availability === 'unsupported' ? (
                        <div className="rounded-lg bg-ide-panel px-2.5 py-2 text-[11px] leading-relaxed text-ide-muted">
                          {selectedSkillPackage.unsupported_reason || t('skills.browser.unreadablePackage')}
                        </div>
                      ) : selectedSkillPackage && selectedSkillPackage.entries.length > 0 ? (
                        <div className="space-y-0.5">
                          {selectedSkillPackage.entries.map((entry) => {
                            const EntryGlyph = packageEntryGlyph(entry.kind)
                            const selected = entry.kind === 'file' && selectedPackageFilePath === entry.path
                            return (
                              <button
                                key={entry.path}
                                type="button"
                                disabled={entry.kind !== 'file'}
                                onClick={() => entry.kind === 'file' && setSelectedPackageFilePath(entry.path)}
                                aria-pressed={entry.kind === 'file' ? selected : undefined}
                                title={entry.path}
                                className={clsx(
                                  'skill-browser-file-item flex w-full items-center gap-2 rounded-lg py-2 pr-2 text-left text-[11px] transition-colors',
                                  selected ? 'is-active font-semibold text-ide-text' : 'text-ide-muted hover:bg-ide-hover hover:text-ide-text',
                                  entry.kind === 'directory' && 'cursor-default font-semibold text-ide-text',
                                )}
                                style={{ paddingLeft: `${10 + packageEntryDepth(entry.path) * 14}px` }}
                              >
                                <EntryGlyph size={13} className="shrink-0 opacity-75" />
                                <span className="min-w-0 flex-1 truncate">{entry.name}</span>
                              </button>
                            )
                          })}
                          {selectedSkillPackage.truncated && (
                            <div className="px-2 py-2 text-[10px] text-ide-muted">{t('skills.browser.treeTruncated')}</div>
                          )}
                        </div>
                      ) : !selectedSkillPackageLoading ? (
                        <div className="px-2 py-2 text-[11px] text-ide-muted">{t('skills.browser.noFiles')}</div>
                      ) : null}
                    </div>
                    <div className="flex min-w-0 min-h-0 flex-col">
                      <div className="skill-browser-file-header flex h-11 shrink-0 items-center justify-between gap-3 px-4">
                        <span className="min-w-0 truncate font-mono text-[11px] font-semibold text-ide-text">
                          {selectedPackageFilePath || t('skills.browser.selectFile')}
                        </span>
                        {selectedPackageFileLoading && <Loader2 size={13} className="shrink-0 animate-spin text-ide-muted" />}
                      </div>
                      <div className="min-h-0 flex-1 overflow-auto p-4 custom-scrollbar">
                        {selectedPackageFileError ? (
                          <div className="rounded-xl bg-[color:var(--status-danger-surface)] px-3 py-2 text-xs text-[color:var(--status-danger-text)]">
                            {'translationKey' in selectedPackageFileError ? t(selectedPackageFileError.translationKey) : selectedPackageFileError.message}
                          </div>
                        ) : selectedPackageFile?.read_status === 'text' && selectedPackageFile.content !== null && selectedPackageFile.content !== undefined ? (
                          <pre className="whitespace-pre-wrap break-words font-mono text-[11px] leading-6 text-ide-text">{selectedPackageFile.content}</pre>
                        ) : selectedPackageFile?.read_status === 'binary' ? (
                          <div className="rounded-xl bg-ide-panel px-3 py-3 text-xs leading-relaxed text-ide-muted">
                            {t('skills.browser.binaryPreview', { type: selectedPackageFile.media_type, size: selectedPackageFile.size_bytes.toLocaleString() })}
                          </div>
                        ) : selectedPackageFile?.read_status === 'too_large' ? (
                          <div className="rounded-xl bg-ide-panel px-3 py-3 text-xs leading-relaxed text-ide-muted">
                            {selectedSkillPackage?.text_max_bytes != null ? t('skills.browser.fileTooLarge', { limit: selectedSkillPackage.text_max_bytes.toLocaleString() }) : t('skills.browser.fileTooLargeUnknown')}
                          </div>
                        ) : selectedPackageFile?.read_status === 'unsupported' ? (
                          <div className="rounded-xl bg-ide-panel px-3 py-3 text-xs leading-relaxed text-ide-muted">
                            {selectedPackageFile.unsupported_reason || t('skills.browser.previewUnavailable')}
                          </div>
                        ) : !selectedPackageFileLoading ? (
                          <div className="rounded-xl bg-ide-panel px-3 py-3 text-xs text-ide-muted">{t('skills.browser.chooseReadableFile')}</div>
                        ) : null}
                      </div>
                    </div>
                  </div>
                )}

                {selectedDetailTab === 'usage' && (
                  <div className="h-full space-y-5 overflow-y-auto p-5 custom-scrollbar">
                    <SkillUsageExamples key={`${selectedSkill.name}:${examplesRevision}`} name={selectedSkill.name} projectRoot={selectedDetailProjectRoot} processorId={processorId} />
                    <section>
                      <div className="mb-2 flex items-center gap-2 text-[10px] font-bold uppercase tracking-[0.18em] text-ide-muted">
                        <Code2 size={13} /> {t('skills.browser.invocation')}
                      </div>
                      <div className="rounded-xl bg-ide-panel px-3 py-3 font-mono text-[11px] leading-6 text-ide-muted">
                        invoke_skill<br />
                        <span className="text-ide-text">skill</span>: {selectedSkill.name}
                      </div>
                    </section>
                    <p className="text-xs leading-relaxed text-ide-muted">
                      {t('skills.browser.invocationHint')}
                    </p>
                  </div>
                )}

                {selectedDetailTab === 'community' && (
                  <SkillCommentsPanel key={`community:${selectedSkill.name}`} name={selectedSkill.name} />
                )}

                {selectedDetailTab === 'lifecycle' && (
                  <div className="flex h-full min-h-0 flex-col">
                    <SkillAdmissionPanel
                      key={`admission:${selectedSkill.name}`}
                      name={selectedSkill.name}
                      processorId={processorId}
                    />
                    <div className="min-h-0 flex-1 border-t border-ide-border/60">
                      <SkillLifecyclePanel
                        key={`lifecycle:${selectedSkill.name}`}
                        name={selectedSkill.name}
                        onRevisionTrashed={() => onRefresh?.()}
                        onRevisionRestored={() => onRefresh?.()}
                      />
                    </div>
                  </div>
                )}
              </div>

              <div className="skill-browser-detail-footer p-4 text-xs leading-relaxed text-ide-muted">
                <CheckCircle2 size={14} className="mr-1 inline text-[color:var(--status-success-text)]" />
                {t('skills.browser.enabledHint')}
              </div>
            </div>
          ) : (
            <div className="flex min-h-full flex-col items-center justify-center gap-3 p-6 text-center">
              <SkillGlyph size={34} quiet />
              <div className="text-sm font-semibold text-ide-text">{t('skills.browser.selectPrompt')}</div>
              <p className="text-xs leading-relaxed text-ide-muted">{t('skills.browser.detailEmpty')}</p>
            </div>
          )}
        </aside>
      </div>
      {open && authorSettingsOpen && <UserSkillSettingsModal onClose={() => setAuthorSettingsOpen(false)} onSaved={() => { setExamplesRevision((value) => value + 1); onRefresh?.() }} />}
    </Modal>
  )
}

export default memo(SkillBrowserModal)
