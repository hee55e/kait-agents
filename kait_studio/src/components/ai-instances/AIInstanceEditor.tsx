import { useState, useEffect, useMemo, useRef, useId, type ChangeEvent, type WheelEvent } from 'react'
import {
  resolveAIInstanceEditorLayoutMode,
  type AIInstanceEditorLayoutMode,
} from './aiInstanceEditorLayout'
import {
  X,
  Save,
  Loader2,
  Bot,
  ImagePlus,
  Trash2,
  GitBranch,
  Cpu,
  Wrench,
  Maximize2,
  Pencil,
  Tag,
  FileDown,
  LayoutTemplate,
  Download,
  Clipboard,
  Eye,
  UploadCloud,
  KeyRound,
  Star,
  Heart,
  Sparkles,
} from 'lucide-react'
import apiClient, { type TemplateCatalogEntry } from '../../api/client'
import useStore from '../../stores/useStore'
import useTranslation, { type TranslationKey } from '../../locales'
import {
  INTELLIGENCE_CATEGORY,
  normalizeIntelligenceCategoryOrUncategorized,
  normalizeIntelligenceCategoryPath,
} from '../../api/intelligenceTaxonomy.contract'
import ImageEditModal from '../gallery/ImageEditModal'
import { ConfirmModal, useConfirm } from '../ui'
import {
  dashboardApi,
  type DashboardAIInstanceToken,
} from '../dashboard/services/dashboardApi'
import {
  isAssetImageUrl,
  normalizeRawBase64ToDataUrl,
  uploadDataImageToAssetUrl,
  uploadImageFileToAssetUrl,
  validateImageFile,
} from '../../utils/imageAssetUpload'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'
import { AIIdentityAvatar } from '../ui/AIIdentityAvatar'

import { ProfileImageGalleryStrip } from './ProfileImageGallery'
import {
  addProfileImage,
  createProfileImageGalleryState,
  deletePreviewedProfileImage,
  replaceProfileImage,
  setPreviewedProfileImageAsPrimary,
  type ProfileImageGalleryState,
} from './profileImageGalleryModel'
import {
  AI_INSTANCE_FAVORITES_UPDATED_EVENT,
  readFavoriteAIInstanceIds,
  toggleFavoriteAIInstanceId,
} from '../../utils/aiInstanceFavorites'
import MarkdownStudio from '../common/MarkdownStudio'
import ExpandedEditorModal, { ExpandEditorButton } from '../common/ExpandedEditorModal'
import { STUDIO_SHORTCUTS } from '../../features/shortcuts/registry'
import { formatShortcutLabel, useKeyboardShortcut } from '../../hooks/useKeyboardShortcut'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'
import type { AiMotionAvatar } from '../../api/aiMotionAvatar.contract'

import AIConnectorProfilePanel from './AIConnectorProfilePanel'
import PortfolioPanel, { type PortfolioPanelHandle, type PortfolioPanelState } from './PortfolioPanel'
import { useModalLifecycle } from '../ui/modalLifecycle'

import { isCurrentAriaMotionAvatarAssetUrl, isLegacyAriaMotionAvatarAssetUrl } from './ariaMotionAvatarDefault'
import { hasRenderableMotion } from './motionAvatarSlots'

/**
 * AIInstanceEditor Types
 */
interface AIInstanceData {
  name: string
  description: string
  purpose: string
  profile_image_url: string | null

  profile_image_urls: string[]
  previewIndex: number
  motion_avatar: AiMotionAvatar | null
  category: string
  created_at?: string
  updated_at?: string
  dossierMetrics?: {
    synapticExchangeTokens?: number
    synchronizedSeconds?: number
  }
}

interface PipelineStats {
  nodeCount: number
  edgeCount: number
  llmNodes: number
  toolNodes: number
  processorNodes: number
}

interface AIInstanceEditorProps {
  aiInstanceId?: string
  initialCategory?: string | null
  onClose?: () => void
  onSave?: (result: unknown) => void
}

interface ApiError {
  response?: {
    data?: {
      detail?: string | ValidationError[] | { msg?: string; message?: string }
    }
  }
  message?: string
}

interface ValidationError {
  msg?: string
  message?: string
}

interface AIInstanceDossierMetrics {
  synapticExchangeTokens: number | undefined
  synchronizedSeconds: number | undefined
}

const MS_PER_HOUR = 60 * 60 * 1000
const MS_PER_DAY = 24 * MS_PER_HOUR

type TranslateFn = (key: TranslationKey, params?: Record<string, string | number>) => string

const toMotionAvatar = (value: unknown): AiMotionAvatar | null => {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const candidate = value as Partial<AiMotionAvatar>
  // Slots lane: an avatar may carry per-activity media with no spritesheet at
  // all. Accept it as long as at least one slot can actually render.
  if (candidate.format === 'motion-slots.v1') {
    return hasRenderableMotion(candidate as AiMotionAvatar) ? (candidate as AiMotionAvatar) : null
  }
  if (candidate.format !== 'petdex-atlas.v1') return null
  if (isCurrentAriaMotionAvatarAssetUrl(candidate.asset_url) || isLegacyAriaMotionAvatarAssetUrl(candidate.asset_url)) return null
  if (typeof candidate.asset_url !== 'string' || !candidate.asset_url.trim()) return null
  if (typeof candidate.frame_width !== 'number' || candidate.frame_width <= 0) return null
  if (typeof candidate.frame_height !== 'number' || candidate.frame_height <= 0) return null
  if (typeof candidate.columns !== 'number' || candidate.columns <= 0) return null
  if (typeof candidate.rows !== 'number' || candidate.rows <= 0) return null
  return candidate as AiMotionAvatar
}

const resolveInitialMotionAvatar = (data: { ai_instance_id?: unknown; motion_avatar?: unknown }): AiMotionAvatar | null => {
  const rawAvatar = data.motion_avatar as any
  if (rawAvatar && rawAvatar.enabled === false) {
    const explicitDisabledAvatar = toMotionAvatar(rawAvatar)
    if (!explicitDisabledAvatar) return null
    return {
      ...explicitDisabledAvatar,
      enabled: false,
    }
  }

  const explicit = toMotionAvatar(data.motion_avatar)
  if (explicit) return explicit
  return null
}

const toRecord = (value: unknown): Record<string, unknown> => {
  if (typeof value === 'object' && value !== null && !Array.isArray(value)) {
    return value as Record<string, unknown>
  }
  return {}
}

const toFiniteNumber = (value: unknown): number | null => {
  if (typeof value !== 'number' || Number.isNaN(value) || !Number.isFinite(value)) return null
  return value
}

const readNumberByPath = (source: unknown, path: string): number | null => {
  const parts = path.split('.')
  let current: unknown = source
  for (const part of parts) {
    const node = toRecord(current)
    current = node[part]
    if (current === undefined || current === null) return null
  }
  return toFiniteNumber(current)
}

const readNumberByPaths = (source: unknown, paths: string[]): number | null => {
  for (const path of paths) {
    const value = readNumberByPath(source, path)
    if (value !== null && value >= 0) {
      return value
    }
  }
  return null
}

const isFullStateTemplate = (template: TemplateCatalogEntry): boolean => {
  const payload = toRecord(template.payload)
  const exportData = payload.export_data
  return template.family === 'ai_blueprint'
    && payload.snapshot_kind === 'ai_full_state'
    && typeof exportData === 'object'
    && exportData !== null
}

const formatTokenDate = (value?: string | null, locale = 'ko-KR'): string => {
  if (!value) return '-'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '-'
  return date.toLocaleString(locale)
}

const extractDossierMetrics = (source: unknown): AIInstanceDossierMetrics => {
  const synapticExchangeTokens = readNumberByPaths(source, [
    'dossierMetrics.synapticExchangeTokens',
    'dossierMetrics.synaptic_exchange_tokens',
    'dossier.synapticExchangeTokens',
    'dossier.synaptic_exchange_tokens',
    'metrics.synapticExchangeTokens',
    'metrics.synaptic_exchange_tokens',
    'synapticExchangeTokens',
    'synaptic_exchange_tokens',
    'tokenMetrics.synapticExchangeTokens',
    'tokenMetrics.synaptic_exchange_tokens',
  ])

  const synchronizedSeconds = readNumberByPaths(source, [
    'dossierMetrics.synchronizedSeconds',
    'dossierMetrics.synchronized_seconds',
    'dossier.synchronizedSeconds',
    'dossier.synchronized_seconds',
    'metrics.synchronizedSeconds',
    'metrics.synchronized_seconds',
    'synchronizedSeconds',
    'synchronized_seconds',
    'dossier.synchronizedTimeSeconds',
    'dossierMetrics.synchronizedTimeSeconds',
  ])

  return {
    synapticExchangeTokens: synapticExchangeTokens ?? undefined,
    synchronizedSeconds: synchronizedSeconds ?? undefined,
  }
}

const parseDate = (value?: string): Date | null => {
  if (!value) return null
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return null
  return parsed
}

const formatCompactDate = (value?: string): string => {
  const parsed = parseDate(value)
  if (!parsed) return '-'
  const year = parsed.getFullYear()
  const month = String(parsed.getMonth() + 1).padStart(2, '0')
  const day = String(parsed.getDate()).padStart(2, '0')
  return `${year}.${month}.${day}`
}

const formatPulseAge = (t: TranslateFn, value?: string): string => {
  const parsed = parseDate(value)
  if (!parsed) return '-'
  const diff = Math.max(0, Date.now() - parsed.getTime())
  const days = Math.floor(diff / MS_PER_DAY)
  if (days === 0) {
    return t('aiInstanceEditor.time.pulse.justNow')
  }
  return t('aiInstanceEditor.time.pulse.daysAgo', { days })
}

const formatTokenCount = (value: number): string => {
  return new Intl.NumberFormat().format(Math.max(0, Math.floor(value)))
}

const formatSynchronizedDuration = (seconds: number | null, t: TranslateFn): string => {
  if (seconds === null) return t('aiInstanceEditor.blueprint.legacy.unavailable')
  const totalSeconds = Math.max(0, Math.floor(seconds))
  const days = Math.floor(totalSeconds / (24 * 60 * 60))
  const hours = Math.floor((totalSeconds % (24 * 60 * 60)) / 3600)
  const minutes = Math.floor((totalSeconds % 3600) / 60)

  if (days > 0 && hours > 0) return t('aiInstanceEditor.time.duration.dayHour', { days, hours })
  if (days > 0) return t('aiInstanceEditor.time.duration.daysOnly', { days })
  if (hours > 0 && minutes > 0) return t('aiInstanceEditor.time.duration.hourMinute', { hours, minutes })
  if (hours > 0) return t('aiInstanceEditor.time.duration.hoursOnly', { hours })
  if (minutes > 0) return t('aiInstanceEditor.time.duration.minutesOnly', { minutes })
  return totalSeconds === 0
    ? t('aiInstanceEditor.time.duration.minutesOnly', { minutes: 0 })
    : t('aiInstanceEditor.time.duration.secondsOnly', { seconds: totalSeconds })
}

/**
 * Format date to readable string
 */
const formatDate = (dateString?: string, locale = 'ko-KR'): string => {
  if (!dateString) return '-'
  const date = new Date(dateString)
  return date.toLocaleDateString(locale, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  })
}

/**
 * Format relative time (e.g., "3 days ago")
 */
const formatRelativeTime = (t: TranslateFn, dateString?: string): string => {
  if (!dateString) return ''
  const date = new Date(dateString)
  const now = new Date()
  const diffMs = now.getTime() - date.getTime()
  const diffDays = Math.floor(diffMs / (1000 * 60 * 60 * 24))

  if (diffDays === 0) return t('aiInstanceEditor.time.relative.today')
  if (diffDays === 1) return t('aiInstanceEditor.time.relative.yesterday')
  if (diffDays < 7) return t('aiInstanceEditor.time.relative.daysAgo', { count: diffDays })
  if (diffDays < 30) return t('aiInstanceEditor.time.relative.weeksAgo', { count: Math.floor(diffDays / 7) })
  if (diffDays < 365) return t('aiInstanceEditor.time.relative.monthsAgo', { count: Math.floor(diffDays / 30) })
  return t('aiInstanceEditor.time.relative.yearsAgo', { count: Math.floor(diffDays / 365) })
}

/**
 * AI Instance Editor - Neural Dossier
 *
 * Profile, portfolio, activity and management have independent tabs.
 */
function AIInstanceEditor({ aiInstanceId: requestedAIInstanceId, initialCategory, onClose, onSave }: AIInstanceEditorProps) {
  const [aiInstanceId, setBoundAIInstanceId] = useState(requestedAIInstanceId)
  const { t, locale } = useTranslation()
  const dateLocale = locale === 'en' ? 'en-US' : 'ko-KR'
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [uploadingImage, setUploadingImage] = useState(false)
  const fieldId = useId()
  const [error, setError] = useState<string | null>(null)
  const [portfolioOpened, setPortfolioOpened] = useState(false)
  const [editorTab, setEditorTab] = useState<'basic' | 'portfolio' | 'activity' | 'settings'>('basic')
  const portfolioRef = useRef<PortfolioPanelHandle>(null)
  const [portfolioState, setPortfolioState] = useState<PortfolioPanelState>({ dirty: false, saving: false, ready: false })
  const [confirmDiscard, confirmDiscardProps] = useConfirm()
  useEffect(() => {
    if (requestedAIInstanceId === aiInstanceId) return
    let current = true
    void (async () => {
      if (portfolioState.dirty && !await confirmDiscard({ title: t('portfolio.discardTitle'), message: t('portfolio.discardBody'), confirmText: t('portfolio.discard'), cancelText: t('portfolio.keepEditing') })) return
      if (current) setBoundAIInstanceId(requestedAIInstanceId)
    })()
    return () => { current = false }
  }, [requestedAIInstanceId, aiInstanceId, portfolioState.dirty, confirmDiscard, t])
  const requestEditorClose = async () => {
    if (portfolioState.saving) return
    if (portfolioState.dirty && !await confirmDiscard({ title: t('portfolio.discardTitle'), message: t('portfolio.discardBody'), confirmText: t('portfolio.discard'), cancelText: t('portfolio.keepEditing') })) return
    onClose?.()
  }

  // AI Instance 데이터
  const [aiInstance, setAiInstance] = useState<AIInstanceData>({
    name: '',
    description: '',
    purpose: '',
    profile_image_url: null,

    profile_image_urls: [],
    previewIndex: 0,
    motion_avatar: null,
    category: INTELLIGENCE_CATEGORY.UNCATEGORIZED,
    created_at: undefined,
    updated_at: undefined,
  })
  const savedIdentityRef = useRef({ name: '', description: '', profileImage: null as string | null })
  const fileInputRef = useRef<HTMLInputElement>(null)
  const shellRef = useRef<HTMLDivElement | null>(null)
  useModalLifecycle({ open: !loading, containerRef: shellRef, onEscape: () => void requestEditorClose(), trapFocus: true })
  const ownedAIs = ((useStore.getState() as { aiInstances?: { ai_instance_id: string; name: string }[] }).aiInstances || []).map(ai => ({ id: ai.ai_instance_id, name: ai.name }))
  useEffect(() => { setEditorTab('basic'); setPortfolioOpened(false); setPortfolioState({ dirty: false, saving: false, ready: false }) }, [aiInstanceId])
  const [layoutMode, setLayoutMode] = useState<AIInstanceEditorLayoutMode>('default')

  // Pipeline stats from cognitive_pipeline
  const [stats, setStats] = useState<PipelineStats>({
    nodeCount: 0,
    edgeCount: 0,
    llmNodes: 0,
    toolNodes: 0,
    processorNodes: 0,
  })

  // Image viewer/editor modals
  const [showImageViewer, setShowImageViewer] = useState(false)
  const [showImageEditor, setShowImageEditor] = useState(false)
  const [descriptionExpanded, setDescriptionExpanded] = useState(false)
  const imageViewerRef = useRef<HTMLDivElement>(null)
  useModalLifecycle({ open: showImageViewer, containerRef: imageViewerRef, onEscape: () => setShowImageViewer(false), trapFocus: true })
  const imageViewerOverlayDismiss = useOverlayDismissGuard(() => setShowImageViewer(false))
  const saveShortcutLabel = useMemo(() => formatShortcutLabel(STUDIO_SHORTCUTS.SAVE_ACTIVE_EDITOR), [])
  const profileImageGallery: ProfileImageGalleryState = useMemo(() => ({
    primaryUrl: aiInstance.profile_image_url,
    urls: aiInstance.profile_image_urls,
    previewIndex: aiInstance.previewIndex,
  }), [aiInstance.profile_image_url, aiInstance.profile_image_urls, aiInstance.previewIndex])
  const renderableProfileImageUrl = useMemo(
    () => toRenderableProfileImageUrl(profileImageGallery.urls[profileImageGallery.previewIndex] ?? profileImageGallery.primaryUrl),
    [profileImageGallery]
  )
  const applyProfileImageGallery = (gallery: ProfileImageGalleryState) => {
    setAiInstance((prev) => ({
      ...prev,
      profile_image_url: gallery.primaryUrl,
      profile_image_urls: gallery.urls,
      previewIndex: gallery.previewIndex,
    }))
  }
  const motionAvatarEnabled = Boolean(aiInstance.motion_avatar && aiInstance.motion_avatar.enabled !== false)
  const canToggleMotionAvatar = Boolean(aiInstance.motion_avatar)
  const handleToggleMotionAvatar = () => {
    if (!aiInstance.motion_avatar) {
      setError(t('aiInstanceEditor.layout.motionUnavailable'))
      return
    }
    const existing = aiInstance.motion_avatar
    const enabled = !(aiInstance.motion_avatar && aiInstance.motion_avatar.enabled !== false)
    const nextMotionAvatar: AiMotionAvatar = {
      ...existing,
      enabled,
    }

    setAiInstance((prev) => ({
      ...prev,
      motion_avatar: nextMotionAvatar,
    }))

  }

  // 기존 AI 로드 (Edit 모드)
  useEffect(() => {
    if (aiInstanceId) {
      loadAIInstance()
    }
  }, [aiInstanceId])

  useEffect(() => {
    if (aiInstanceId) return
    const normalized = normalizeIntelligenceCategoryOrUncategorized(initialCategory)
    setAiInstance((prev) => ({ ...prev, category: normalized }))
  }, [aiInstanceId, initialCategory])

  useEffect(() => {
    setIsTokenPanelOpen(false)
    setAccessTokens([])
    setIssuedToken(null)
    setError(null)
  }, [aiInstanceId])

  useEffect(() => {
    if (typeof document === 'undefined') return

    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'

    return () => {
      document.body.style.overflow = previousOverflow
    }
  }, [])

  useEffect(() => {
    if (typeof window === 'undefined') return

    let frameId = 0
    const visualViewport = window.visualViewport
    const resizeObserver = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => scheduleUpdate()) : null

    function updateLayoutMode() {
      const viewportWidth = visualViewport?.width ?? window.innerWidth
      const shellWidth = shellRef.current?.getBoundingClientRect().width ?? null
      setLayoutMode((current) => {
        const next = resolveAIInstanceEditorLayoutMode(viewportWidth, shellWidth)
        return current === next ? current : next
      })
    }

    function scheduleUpdate() {
      if (frameId) {
        window.cancelAnimationFrame(frameId)
      }
      frameId = window.requestAnimationFrame(() => {
        frameId = 0
        updateLayoutMode()
      })
    }

    if (shellRef.current && resizeObserver) {
      resizeObserver.observe(shellRef.current)
    }

    scheduleUpdate()
    window.addEventListener('resize', scheduleUpdate)
    window.addEventListener('orientationchange', scheduleUpdate)
    visualViewport?.addEventListener('resize', scheduleUpdate)
    visualViewport?.addEventListener('scroll', scheduleUpdate)

    return () => {
      if (frameId) {
        window.cancelAnimationFrame(frameId)
      }
      window.removeEventListener('resize', scheduleUpdate)
      window.removeEventListener('orientationchange', scheduleUpdate)
      visualViewport?.removeEventListener('resize', scheduleUpdate)
      visualViewport?.removeEventListener('scroll', scheduleUpdate)
      resizeObserver?.disconnect()
    }
  }, [])

  const stopWheelPropagation = (event: WheelEvent<HTMLElement>) => {
    event.stopPropagation()
  }

  const extractApiMessage = (error: unknown) => {
    const apiError = error as ApiError
    const detail = apiError.response?.data?.detail

    if (typeof detail === 'string') return detail
    if (typeof detail === 'object' && detail) {
      if (Array.isArray(detail)) {
        return detail.map((entry) => entry.msg || entry.message || JSON.stringify(entry)).join(', ')
      }
      return detail.msg || detail.message || JSON.stringify(detail)
    }

    return apiError.message || t('aiInstanceEditor.errors.unknown')
  }

  const toErrorMessage = (error: unknown, translationKey: TranslationKey): string => {
    const message = extractApiMessage(error)
    return t(translationKey, { message })
  }

  const profileLoadGeneration = useRef(0)
  const loadAIInstance = async () => {
    const generation = ++profileLoadGeneration.current
    setLoading(true)
    setError(null)

    try {
      const data = await apiClient.getAIInstance(aiInstanceId!)
      if (generation !== profileLoadGeneration.current) return
      const dossierMetrics = extractDossierMetrics(data)
      const gallery = createProfileImageGalleryState(data.profile_image_url, data.profile_image_urls)
      savedIdentityRef.current = { name: data.name || '', description: data.description || '', profileImage: gallery.primaryUrl }
      setAiInstance({
        name: data.name || '',
        description: data.description || '',
        purpose: typeof data.purpose === 'string' ? data.purpose : '',
        profile_image_url: gallery.primaryUrl,
        profile_image_urls: gallery.urls,
        previewIndex: gallery.previewIndex,
        motion_avatar: resolveInitialMotionAvatar(data),
        category: normalizeIntelligenceCategoryOrUncategorized(data.category),
        created_at: data.created_at,
        updated_at: data.updated_at,
        dossierMetrics,
      })
      setIsFavorite(data.is_favorite === true)

      // Extract stats from cognitive_pipeline
      const pipeline = data.cognitive_pipeline as {
        nodes?: Record<string, { type?: string; nodeType?: string }>
        edges?: unknown[]
      } | undefined

      if (pipeline) {
        const nodes = pipeline.nodes ? Object.values(pipeline.nodes) : []
        const nodeCount = nodes.length
        const edgeCount = pipeline.edges?.length || 0
        // Check both camelCase (React Flow) and snake_case (backend) formats
        const llmNodes = nodes.filter((n) =>
          n.type === 'llmNode' || n.type === 'llm_node' ||
          n.nodeType === 'llmNode' || n.nodeType === 'llm_node'
        ).length
        const toolNodes = nodes.filter((n) =>
          n.type === 'toolNode' || n.type === 'tool_node' ||
          n.nodeType === 'toolNode' || n.nodeType === 'tool_node'
        ).length
        const processorNodes = nodes.filter((n) =>
          n.type === 'processor' || n.type === 'processorNode' || n.type === 'processor_node' ||
          n.nodeType === 'processor' || n.nodeType === 'processorNode' || n.nodeType === 'processor_node'
        ).length

        setStats({ nodeCount, edgeCount, llmNodes, toolNodes, processorNodes })
      }
    } catch (err) {
      if (generation !== profileLoadGeneration.current) return
      console.error(t('aiInstanceEditor.errors.loadFailed'), err)
      setError(toErrorMessage(err, 'aiInstanceEditor.errors.loadFailed'))
    } finally {
      if (generation === profileLoadGeneration.current) setLoading(false)
    }
  }

  // Select image 핸들러
  const handleImageSelect = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file || uploadingImage || saving) return

    const validationError = validateImageFile(file)
    if (validationError) {
      setError(validationError)
      if (fileInputRef.current) fileInputRef.current.value = ''
      return
    }

    const generation = profileLoadGeneration.current
    setUploadingImage(true)
    try {
      const assetUrl = await uploadImageFileToAssetUrl(file)
      if (generation !== profileLoadGeneration.current) return
      setAiInstance(prev => {
        const next = addProfileImage({ primaryUrl: prev.profile_image_url, urls: prev.profile_image_urls, previewIndex: prev.previewIndex }, assetUrl)
        return { ...prev, profile_image_url: next.primaryUrl, profile_image_urls: next.urls, previewIndex: next.previewIndex }
      })
      setError(null)
    } catch (err) {
      console.error(t('aiInstanceEditor.errors.uploadImageFailed'), err)
      setError(toErrorMessage(err, 'aiInstanceEditor.errors.uploadImageFailed'))
    } finally {
      setUploadingImage(false)
      if (fileInputRef.current) fileInputRef.current.value = ''
    }
  }

  // 필드 업데이트
 const handleChange = (field: keyof AIInstanceData, value: string) => {
    setAiInstance((prev) => ({ ...prev, [field]: value }))
  }

  const [isFavorite, setIsFavorite] = useState(false)
  const [isExporting, setIsExporting] = useState(false)
  const [isCapturingTemplate, setIsCapturingTemplate] = useState(false)
  const [templateNotice, setTemplateNotice] = useState<string | null>(null)
  const [templateWarnings, setTemplateWarnings] = useState<string[]>([])
  const [fullStateTemplates, setFullStateTemplates] = useState<TemplateCatalogEntry[]>([])
  const [isLoadingTemplates, setIsLoadingTemplates] = useState(false)
  const [materializingTemplateId, setMaterializingTemplateId] = useState<string | null>(null)
  const [promotingTemplateId, setPromotingTemplateId] = useState<string | null>(null)
  const [templateJsonViewer, setTemplateJsonViewer] = useState<{ title: string; json: string } | null>(null)
  const [isDeleting, setIsDeleting] = useState(false)
  const [isTokenPanelOpen, setIsTokenPanelOpen] = useState(false)
  const [accessTokens, setAccessTokens] = useState<DashboardAIInstanceToken[]>([])
  const [isLoadingTokens, setIsLoadingTokens] = useState(false)
  const [isIssuingToken, setIsIssuingToken] = useState(false)
  const [issuedToken, setIssuedToken] = useState<string | null>(null)
  const [confirmDelete, confirmDeleteModalProps, setDeleteConfirmLoading] = useConfirm('ai-instance-delete')

  useEffect(() => {
    if (aiInstanceId) {
      setFullStateTemplates([])
      setIsLoadingTemplates(false)
      return
    }

    let cancelled = false
    setIsLoadingTemplates(true)
    apiClient.listTemplateFamily('ai_blueprint', { scope: 'all', status: 'active' })
      .then((templates) => {
        if (!cancelled) setFullStateTemplates(templates.filter(isFullStateTemplate))
      })
      .catch((err) => {
        console.warn('[AIInstanceEditor] Failed to load AI full-state templates', err)
        if (!cancelled) setFullStateTemplates([])
      })
      .finally(() => {
        if (!cancelled) setIsLoadingTemplates(false)
      })

    return () => {
      cancelled = true
    }
  }, [aiInstanceId])

  useEffect(() => {
    if (!aiInstanceId) {
      setIsFavorite(false)
      return
    }

    const syncFavoriteState = () => {
      const favorites = readFavoriteAIInstanceIds({ allowLegacyFallback: true })
      setIsFavorite(favorites.has(aiInstanceId))
    }

    syncFavoriteState()
    const handleFavoritesUpdated = () => syncFavoriteState()
    window.addEventListener(AI_INSTANCE_FAVORITES_UPDATED_EVENT, handleFavoritesUpdated)
    return () => window.removeEventListener(AI_INSTANCE_FAVORITES_UPDATED_EVENT, handleFavoritesUpdated)
  }, [aiInstanceId])

  const handleToggleFavorite = async () => {
    if (!aiInstanceId) return
    const nextIsFavorite = await toggleFavoriteAIInstanceId(aiInstanceId)
    setIsFavorite(nextIsFavorite)
  }

  const handleExportAI = async () => {
    if (!aiInstanceId) return
    setIsExporting(true)
    setError(null)
    setTemplateNotice(null)

    try {
      const exportData = await apiClient.exportAIInstance(aiInstanceId, false, true)
      const blob = new Blob([JSON.stringify(exportData, null, 2)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `${(aiInstance.name || 'neural-identity').replace(/[^a-zA-Z0-9가-힣]/g, '_')}_dossier_export.json`
      document.body.appendChild(anchor)
      anchor.click()
      document.body.removeChild(anchor)
      URL.revokeObjectURL(url)
    } catch (err) {
      console.error(t('aiInstanceEditor.errors.exportFailed'), err)
      setError(toErrorMessage(err, 'aiInstanceEditor.errors.exportFailed'))
    } finally {
      setIsExporting(false)
    }
  }

  const serializeTemplate = (template: TemplateCatalogEntry): string => {
    return JSON.stringify(template, null, 2)
  }

  const handleViewTemplateJson = (template: TemplateCatalogEntry) => {
    setTemplateJsonViewer({ title: template.name, json: serializeTemplate(template) })
  }

  const handleCopyTemplateJson = async (template: TemplateCatalogEntry) => {
    try {
      await navigator.clipboard.writeText(serializeTemplate(template))
      setTemplateNotice(`Template JSON copied: ${template.name}`)
      setError(null)
    } catch (err) {
      console.error('Template JSON copy failed', err)
      setError(toErrorMessage(err, 'aiInstanceEditor.errors.copyTokenFailed'))
    }
  }

  const handleDownloadTemplateJson = (template: TemplateCatalogEntry) => {
    const blob = new Blob([serializeTemplate(template)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `${template.slug || template.name || 'template'}.json`
    document.body.appendChild(anchor)
    anchor.click()
    document.body.removeChild(anchor)
    URL.revokeObjectURL(url)
  }

  const handlePromoteTemplateToSystem = async (template: TemplateCatalogEntry) => {
    setPromotingTemplateId(template.template_id)
    setError(null)
    setTemplateNotice(null)

    try {
      const promoted = await apiClient.promoteTemplateToSystem(template.template_id, {
        slug: template.slug,
        overwrite: false,
      })
      setTemplateNotice(`Promoted to system template: ${promoted.path}`)
    } catch (err) {
      console.error('Template system promotion failed', err)
      setError(toErrorMessage(err, 'aiInstanceEditor.errors.saveFailed'))
    } finally {
      setPromotingTemplateId(null)
    }
  }

  const handleMaterializeTemplate = async (template: TemplateCatalogEntry) => {
    setMaterializingTemplateId(template.template_id)
    setError(null)
    setTemplateNotice(null)
    setTemplateWarnings([])

    try {
      const result = await apiClient.materializeTemplate({
        template_id: template.template_id,
        target_type: 'ai_instance',
        new_name: template.name,
        skip_existing: true,
      })
      const aiInstanceId = String(result.target_id || '').trim()
      const createdAI = aiInstanceId ? await apiClient.getAIInstance(aiInstanceId) : result
      const storeState = useStore.getState() as {
        updateAIInstance?: (aiInstanceId: string, updates: Record<string, unknown>) => void
        refreshAIInstances?: () => void
        setCurrentAI?: (ai: unknown) => void
      }
      if (aiInstanceId) {
        storeState.updateAIInstance?.(aiInstanceId, {
          ...(createdAI as Record<string, unknown> || {}),
          ai_instance_id: aiInstanceId,
        })
      }
      storeState.refreshAIInstances?.()
      storeState.setCurrentAI?.(createdAI)
      onSave?.(createdAI)
      const warnings = Array.isArray(result.warnings) ? result.warnings.filter(Boolean) : []
      setTemplateWarnings(warnings)
      if (warnings.length === 0) onClose?.()
    } catch (err) {
      console.error('AI full-state template materialize failed', err)
      setError(toErrorMessage(err, 'aiInstanceEditor.errors.createFailed'))
    } finally {
      setMaterializingTemplateId(null)
    }
  }

  const handleCaptureTemplate = async () => {
    if (!aiInstanceId) return
    setIsCapturingTemplate(true)
    setError(null)
    setTemplateNotice(null)

    try {
      const created = await apiClient.captureAIStateTemplate(aiInstanceId, {
        name: `${aiInstance.name || 'AI'} Full State`,
        description: aiInstance.description || null,
        category: aiInstance.category || 'ai/full-state',
        tags: ['ai-state', 'full-state'],
        include_profile_image: true,
      })
      setTemplateNotice(`Full-state template saved: ${created.name}`)
    } catch (err) {
      console.error('AI full-state template capture failed', err)
      setError(toErrorMessage(err, 'aiInstanceEditor.errors.saveFailed'))
    } finally {
      setIsCapturingTemplate(false)
    }
  }

  const sortAccessTokens = useMemo(() => {
    return [...accessTokens].sort((a, b) => {
      const aTime = new Date(a.created_at || 0).getTime()
      const bTime = new Date(b.created_at || 0).getTime()
      return bTime - aTime
    })
  }, [accessTokens])

  const loadAccessTokens = async () => {
    if (!aiInstanceId) return
    setIsLoadingTokens(true)
    try {
      const tokens = await dashboardApi.listAiInstanceTokens(aiInstanceId)
      setAccessTokens(tokens || [])
      setError(null)
    } catch (err) {
      setError(toErrorMessage(err, 'aiInstanceEditor.errors.loadTokensFailed'))
      setAccessTokens([])
    } finally {
      setIsLoadingTokens(false)
    }
  }

  const handleToggleTokenPanel = async () => {
    if (typeof window === 'undefined' || !aiInstanceId) return
    const nextOpen = !isTokenPanelOpen
    setIsTokenPanelOpen(nextOpen)
    if (!nextOpen) return
    await loadAccessTokens()
  }

  const handleCreateAccessToken = async () => {
    if (!aiInstanceId) return
    setIsIssuingToken(true)
    setIssuedToken(null)
    setError(null)

    try {
      const defaultName = `${aiInstance.name || t('aiInstanceEditor.tokens.defaultName')} ${t('aiInstanceEditor.tokens.nameSuffix')}`
      const created = await dashboardApi.createAiInstanceToken(aiInstanceId, { name: defaultName })
      setIssuedToken(created.token)
      await loadAccessTokens()
    } catch (err) {
      setError(toErrorMessage(err, 'aiInstanceEditor.errors.createFailed'))
    } finally {
      setIsIssuingToken(false)
    }
  }

  const handleCopyIssuedToken = async () => {
    if (!issuedToken) return
    try {
      await navigator.clipboard.writeText(issuedToken)
    } catch {
      setError(t('aiInstanceEditor.errors.copyTokenFailed'))
    }
  }

  const handleDeleteAI = async () => {
    if (!aiInstanceId) return
    const confirmed = await confirmDelete({
      title: t('aiInstanceEditor.actions.releaseIdentityConfirmTitle'),
      message: t('aiInstanceEditor.actions.releaseIdentityConfirmMessage'),
      confirmText: t('aiInstanceEditor.actions.releaseIdentity'),
      cancelText: t('common.cancel'),
      variant: 'warning',
    })
    if (!confirmed) return

    setIsDeleting(true)
    setError(null)
    setDeleteConfirmLoading(true)

    try {
      await apiClient.deleteAIInstance(aiInstanceId)
      onClose?.()
    } catch (err) {
      console.error(t('aiInstanceEditor.errors.deleteFailed'), err)
      setError(toErrorMessage(err, 'aiInstanceEditor.errors.deleteFailed'))
      setDeleteConfirmLoading(false)
    } finally {
      setDeleteConfirmLoading(false)
      setIsDeleting(false)
    }
  }

  const timelineMetrics = useMemo(() => {
    const synapticExchangeTokens = aiInstance.dossierMetrics?.synapticExchangeTokens ?? null
    const synchronizedSeconds = aiInstance.dossierMetrics?.synchronizedSeconds ?? null

    return {
      firstPulseDate: formatCompactDate(aiInstance.created_at),
      firstPulseAge: formatPulseAge(t, aiInstance.created_at),
      synapticExchange: synapticExchangeTokens,
      synchronizedTime: formatSynchronizedDuration(synchronizedSeconds, t),
      updatedAt: formatDate(aiInstance.updated_at, dateLocale),
      updatedRelative: formatRelativeTime(t, aiInstance.updated_at),
    }
  }, [aiInstance, dateLocale, t])

  // Save
  const handleSave = async () => {
    if (editorTab === 'portfolio') { await portfolioRef.current?.save(); return }
    if (saving || uploadingImage || editorTab === 'activity' || showImageViewer || showImageEditor || descriptionExpanded) return
    if (portfolioState.dirty && !await confirmDiscard({ title: t('portfolio.discardTitle'), message: t('portfolio.discardBody'), confirmText: t('portfolio.discard'), cancelText: t('portfolio.keepEditing') })) return
    if (!aiInstance.name.trim()) {
      setError(t('aiInstanceEditor.errors.nameRequired'))
      return
    }

    let normalizedCategory: string
    try {
      normalizedCategory = normalizeIntelligenceCategoryPath(aiInstance.category)
    } catch (categoryError) {
      setError(t('aiInstanceEditor.errors.invalidCategory'))
      return
    }

    setSaving(true)
    setError(null)

    try {
      let result
      const payload = {
        name: aiInstance.name,
        description: aiInstance.description,
        purpose: aiInstance.purpose,
        profile_image_url: aiInstance.profile_image_url,

        profile_image_urls: aiInstance.profile_image_urls,
        motion_avatar: aiInstance.motion_avatar,
        category: normalizedCategory,
      }
      if (aiInstanceId) {
        result = await apiClient.updateAIInstance(aiInstanceId, payload)
      } else {
        result = await apiClient.createAIInstance(payload)
      }

      const resolvedAIInstanceId = String((result as { ai_instance_id?: string | null })?.ai_instance_id || aiInstanceId || '').trim()
      if (resolvedAIInstanceId) {
        const storeState = useStore.getState() as {
          updateAIInstance?: (aiInstanceId: string, updates: Record<string, unknown>) => void
          refreshAIInstances?: () => void
        }
        storeState.updateAIInstance?.(resolvedAIInstanceId, {
          ...(result as Record<string, unknown> || {}),
          ...payload,
          ai_instance_id: resolvedAIInstanceId,
        })
        storeState.refreshAIInstances?.()
      }

      onSave?.(result)
      onClose?.()
    } catch (err) {
      console.error(t('aiInstanceEditor.errors.saveFailed'), err)
      setError(toErrorMessage(err, 'aiInstanceEditor.errors.saveFailed'))
    } finally {
      setSaving(false)
    }
  }

  useKeyboardShortcut({
    shortcut: STUDIO_SHORTCUTS.SAVE_ACTIVE_EDITOR,
    onTrigger: () => handleSave(),
    enabled: !loading && !saving && !uploadingImage && !portfolioState.saving && editorTab !== 'activity',
    target: typeof document !== 'undefined' ? document : null,
    preventDefault: true,
    stopPropagation: false,
    capture: true,
  })

  if (loading) {
    return (
      <div
        data-layout={layoutMode}
        className="modal-overlay-heavy modal-overlay-dialog modal-overlay-responsive z-modal ai-instance-editor-overlay"
      >
        <div
          ref={shellRef}
          data-layout={layoutMode}
          className="modal-surface-solid neural-dossier ai-instance-editor-shell"
        data-editor-tab={editorTab}
        role="dialog" aria-modal="true" aria-label={t('aiInstanceEditor.header.editTitle')} tabIndex={-1}
          onWheel={stopWheelPropagation}
        >
          <div className="flex items-center justify-center h-64">
            <Loader2 className="loading-spinner text-ide-accent" size={32} />
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="modal-overlay-heavy modal-overlay-dialog modal-overlay-responsive z-modal ai-instance-editor-overlay">
      <div
        ref={shellRef}
        data-layout={layoutMode}
        className="modal-surface-solid neural-dossier ai-instance-editor-shell"
        data-editor-tab={editorTab}
        role="dialog" aria-modal="true" aria-label={t('aiInstanceEditor.header.editTitle')} tabIndex={-1}
        onWheel={stopWheelPropagation}
      >
        {/* Header */}
        <div className="dossier-header">
          <div className="flex items-center gap-3">
            <div className="w-8 h-8 rounded-lg bg-purple-500/20 flex items-center justify-center">
              <Bot size={18} className="text-purple-400" />
            </div>
            <div>
              <h2 className="text-base font-semibold text-ide-text">
                {aiInstanceId ? t('aiInstanceEditor.header.editTitle') : t('aiInstanceEditor.header.createTitle')}
              </h2>
              <p className="text-xs text-ide-muted">
                {aiInstanceId ? t('aiInstanceEditor.header.editDescription') : t('aiInstanceEditor.header.createDescription')}
              </p>
            </div>
          </div>
          <button onClick={() => void requestEditorClose()} aria-label={t('portfolio.cancel')} className="p-2 rounded-lg text-ide-muted transition-colors">
            <X size={18} />
          </button>
        </div>

        <div className="ai-editor-tabs" onKeyDown={event => {
          if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
          const tabs = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
          const current = tabs.indexOf(document.activeElement as HTMLButtonElement)
          const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : (current + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length
          event.preventDefault(); tabs[next]?.focus(); tabs[next]?.click()
        }} role="tablist" aria-label={t('aiInstanceEditor.header.editTitle')}>
          <button type="button" role="tab" id={`${fieldId}-tab-basic`} aria-controls={`${fieldId}-panel-basic`} tabIndex={editorTab === 'basic' ? 0 : -1} aria-selected={editorTab === 'basic'} onClick={() => setEditorTab('basic')}>{t('portfolio.basic')}</button>
          <button type="button" role="tab" id={`${fieldId}-tab-portfolio`} aria-controls={`${fieldId}-panel-portfolio`} tabIndex={editorTab === 'portfolio' ? 0 : -1} aria-selected={editorTab === 'portfolio'} onClick={() => { setPortfolioOpened(true); setEditorTab('portfolio') }}>{t('portfolio.tab')}</button>
          {aiInstanceId && <button type="button" role="tab" id={`${fieldId}-tab-activity`} aria-controls={`${fieldId}-panel-activity`} tabIndex={editorTab === 'activity' ? 0 : -1} aria-selected={editorTab === 'activity'} onClick={() => setEditorTab('activity')}>{t('portfolio.activity')}</button>}
          <button type="button" role="tab" id={`${fieldId}-tab-settings`} aria-controls={`${fieldId}-panel-settings`} tabIndex={editorTab === 'settings' ? 0 : -1} aria-selected={editorTab === 'settings'} onClick={() => setEditorTab('settings')}>{t(aiInstanceId ? 'portfolio.settings' : 'aiInstanceEditor.layout.templates')}</button>
        </div>
        {/* Error Message */}
        {error && (
          <div className="px-6 pt-4">
            <div className="error-box">{error}</div>
          </div>
        )}
        {templateNotice && !error && (
          <div className="px-6 pt-4">
            <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200">
              {templateNotice}
            </div>
          </div>
        )}
        {templateWarnings.length > 0 && !error && (
          <div className="px-6 pt-4">
            <div role="status" className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
              <p className="mb-1 font-medium">{t('aiInstanceEditor.templateWarnings.title')}</p>
              <ul className="list-disc space-y-1 pl-4">
                {templateWarnings.map((warning, index) => (
                  <li key={index}>{warning}</li>
                ))}
              </ul>
            </div>
          </div>
        )}

        <div className="ai-editor-profile-content ai-editor-supplement" role="tabpanel" id={`${fieldId}-panel-basic`} aria-labelledby={`${fieldId}-tab-basic`} hidden={editorTab !== 'basic'}>
          <div className="ai-editor-profile-section">
            <div className="flex min-w-0 items-center gap-4">
              <AIIdentityAvatar aiInstanceId={aiInstanceId} profileImageUrl={toRenderableProfileImageUrl(aiInstance.profile_image_url)} alt={t('aiInstanceEditor.image.profileAlt')} size={64} />
              <div className="min-w-0 [overflow-wrap:anywhere]">
                <h3 className="text-xl font-semibold leading-tight text-ide-text">{aiInstance.name || t('aiInstanceEditor.fields.namePlaceholder')}</h3>
                <p className="mt-1 font-mono text-xs text-ide-muted">{aiInstance.category}</p>
              </div>
            </div>
            <input ref={fileInputRef} type="file" accept=".png,.jpg,.jpeg,.svg,.gif,.webp" onChange={handleImageSelect} disabled={saving || uploadingImage} className="hidden" />
            <ProfileImageGalleryStrip
              state={profileImageGallery}
              disabled={saving || uploadingImage}
              uploading={uploadingImage}
              onSelect={previewIndex => setAiInstance(prev => ({ ...prev, previewIndex }))}
              onAdd={() => fileInputRef.current?.click()}
              onEdit={() => setShowImageEditor(true)}
              onDelete={() => {
                const result = deletePreviewedProfileImage(profileImageGallery)
                if (result.ok) applyProfileImageGallery(result.state)
              }}
              onExpand={() => setShowImageViewer(true)}
              onSetPrimary={() => applyProfileImageGallery(setPreviewedProfileImageAsPrimary(profileImageGallery))}
            />
            <section className="ai-editor-profile-fields" aria-labelledby={`${fieldId}-profile`}>
              <h3 id={`${fieldId}-profile`} className="mb-3 text-base font-semibold text-ide-text">{t('aiInstanceEditor.layout.profileInfo')}</h3>
              <div className="ai-editor-form-grid">
                {/* Name Input - Quantum Focus */}
                <div className="field min-w-0">
                  <label className="field-label" htmlFor={`${fieldId}-name`}>
                    {t('aiInstanceEditor.fields.name')} <span className="text-ide-error">*</span>
                  </label>
                  <input
                    type="text"
                    id={`${fieldId}-name`}
                    required
                    value={aiInstance.name}
                    onChange={(e: ChangeEvent<HTMLInputElement>) => handleChange('name', e.target.value)}
                    placeholder={t('aiInstanceEditor.fields.namePlaceholder')}
                    className="ai-editor-profile-input"
                  />
                </div>

                <div className="field min-w-0">
                  <label className="field-label" htmlFor={`${fieldId}-category`}>{t('aiInstanceEditor.fields.category')}</label>
                  <div className="relative">
                    <Tag size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted pointer-events-none" />
                    <input
                      type="text"
                      id={`${fieldId}-category`}
                      value={aiInstance.category || ''}
                      onChange={(e: ChangeEvent<HTMLInputElement>) => handleChange('category', e.target.value)}
                      placeholder={t('aiInstanceEditor.fields.categoryPlaceholder')}
                      className="ai-editor-profile-input pl-9"
                    />
                  </div>
                  <p className="text-[11px] text-ide-muted mt-1.5 px-1 break-words">
                    {t('aiInstanceEditor.fields.categoryHint')} <code className="break-all">assistant.research</code> {t('aiInstanceEditor.fields.categoryHintOr')} <code className="break-all">executive.scan_network</code>
                  </p>
                </div>

                <div className="field min-w-0">
                  <label className="field-label" htmlFor={`${fieldId}-purpose`}>{t('aiInstanceEditor.fields.purpose')}</label>
                  <textarea
                    id={`${fieldId}-purpose`}
                    value={aiInstance.purpose || ''}
                    onChange={(event: ChangeEvent<HTMLTextAreaElement>) => handleChange('purpose', event.target.value)}
                    onWheel={(event: WheelEvent<HTMLTextAreaElement>) => event.stopPropagation()}
                    placeholder={t('aiInstanceEditor.fields.purposePlaceholder')}
                    rows={3}
                    className="ai-editor-profile-input resize-y"
                  />
                  <p className="text-[11px] text-ide-muted mt-1.5 px-1 break-words">
                    {t('aiInstanceEditor.fields.purposeHint')}
                  </p>
                </div>

                {/* Description - Inline Plain Editor */}
                <div className="field min-w-0">
                  <div className="flex items-center justify-between">
                    <label className="field-label" htmlFor={`${fieldId}-description`}>{t('aiInstanceEditor.fields.description')}</label>
                    <ExpandEditorButton
                      onClick={() => setDescriptionExpanded(true)}
                      title={t('aiInstanceEditor.fields.expandDescriptionEditor')}
                    />
                  </div>
                  <textarea
                    id={`${fieldId}-description`}
                    value={aiInstance.description || ''}
                    onChange={(event: ChangeEvent<HTMLTextAreaElement>) => handleChange('description', event.target.value)}
                    onWheel={(event: WheelEvent<HTMLTextAreaElement>) => event.stopPropagation()}
                    placeholder={t('aiInstanceEditor.fields.descriptionPlaceholder')}
                    rows={5}
                    className="ai-editor-profile-input resize-y"
                  />
                </div>
              </div>
            </section>
          </div>
        </div>
        <div className="ai-editor-supplement ai-editor-profile-content" role="tabpanel" id={`${fieldId}-panel-activity`} aria-labelledby={`${fieldId}-tab-activity`} hidden={editorTab !== 'activity'}>
          <div className="ai-editor-profile-section space-y-5">
            <div>
              <div className="blueprint-card-header">
                <GitBranch size={14} className="text-ide-accent" />
                <span className="blueprint-card-title">{t('aiInstanceEditor.blueprint.title')}</span>
              </div>

              <div className="neural-stats">
                <div className="neural-stat">
                  <div className="neural-stat-label flex items-center gap-2 text-ide-muted">
                    <Cpu size={14} strokeWidth={1.4} className="text-purple-300" />
                    {t('aiInstanceEditor.blueprint.nodeFabric')}
                  </div>
                  <div className="neural-stat-value text-2xl">{stats.nodeCount}</div>
                </div>
                <div className="neural-stat">
                  <div className="neural-stat-label flex items-center gap-2 text-ide-muted">
                    <Wrench size={14} strokeWidth={1.4} className="text-emerald-300" />
                    {t('aiInstanceEditor.blueprint.synapticLinks')}
                  </div>
                  <div className="neural-stat-value text-2xl">{stats.edgeCount}</div>
                </div>
              </div>

              {/* Node Type Breakdown */}
              <div className="mt-3 neural-stat-compact-grid">
                <div
                  className="neural-stat-compact-item"
                  title={t('aiInstanceEditor.blueprint.llmProcessors')}
                  aria-label={t('aiInstanceEditor.blueprint.llmProcessors')}
                >
                  <Bot size={16} strokeWidth={1.5} className="text-violet-300" />
                  <span className="neural-stat-compact-value">{stats.llmNodes}</span>
                  <span className="sr-only">{t('aiInstanceEditor.blueprint.llmProcessors')}</span>
                </div>
                <div
                  className="neural-stat-compact-item"
                  title={t('aiInstanceEditor.blueprint.toolNodes')}
                  aria-label={t('aiInstanceEditor.blueprint.toolNodes')}
                >
                  <Wrench size={16} strokeWidth={1.5} className="text-emerald-300" />
                  <span className="neural-stat-compact-value">{stats.toolNodes}</span>
                  <span className="sr-only">{t('aiInstanceEditor.blueprint.toolNodes')}</span>
                </div>
                <div
                  className="neural-stat-compact-item"
                  title={t('aiInstanceEditor.blueprint.processorUnits')}
                  aria-label={t('aiInstanceEditor.blueprint.processorUnits')}
                >
                  <GitBranch size={16} strokeWidth={1.5} className="text-cyan-300" />
                  <span className="neural-stat-compact-value">{stats.processorNodes}</span>
                  <span className="sr-only">{t('aiInstanceEditor.blueprint.processorUnits')}</span>
                </div>
              </div>
            </div>

            {aiInstanceId && (
              <div className="mt-5 pt-3 border-t border-ide-border/40">
                <div className="blueprint-card-header">
                  <Heart size={14} className="text-ide-accent" />
                  <span className="blueprint-card-title">{t('aiInstanceEditor.blueprint.legacy.title')}</span>
                </div>

                <div className="mt-3 rounded-lg border px-4 py-3">
                  <div className="text-[10px] text-ide-muted">{t('aiInstanceEditor.blueprint.legacy.totalLabel')}</div>
                  <div className="mt-1 text-2xl font-semibold text-ide-text leading-none">
                    {timelineMetrics.synchronizedTime}
                  </div>
                  <p className="mt-1 text-[11px] text-ide-muted">
                    {t('aiInstanceEditor.blueprint.legacy.totalHint')}
                  </p>
                  <div className="mt-2">
                    <div className="flex items-center justify-between text-[10px] text-ide-muted">
                      <span>{t('aiInstanceEditor.blueprint.legacy.bondingLabel')}</span>
                      <span className="text-ide-text">{t('aiInstanceEditor.blueprint.legacy.unavailable')}</span>
                    </div>
                  </div>
                </div>

                <div className="relative mt-3 pl-6">
                  <div className="absolute left-2 top-0 bottom-2 w-px" />
                  <div className="space-y-3">
                    <div className="relative">
                    <span className="absolute -left-6 top-1 h-2.5 w-2.5 rounded-full bg-ide-accent border" />
                      <p className="text-[11px] text-ide-muted">{t('aiInstanceEditor.blueprint.legacy.createdLabel')}</p>
                      <p className="text-xs text-ide-text">
                        {timelineMetrics.firstPulseDate} · {timelineMetrics.firstPulseAge}
                      </p>
                    </div>

                    <div className="relative">
                      <span className="absolute -left-6 top-1 h-2.5 w-2.5 rounded-full bg-emerald-300 border border-emerald-200/70" />
                      <p className="text-[11px] text-ide-muted">{t('aiInstanceEditor.blueprint.legacy.synapticExchangeLabel')}</p>
                      <p className="text-xs text-ide-text">
                        {timelineMetrics.synapticExchange === null
                          ? t('aiInstanceEditor.blueprint.legacy.unavailable')
                          : `${formatTokenCount(timelineMetrics.synapticExchange)} ${t('aiInstanceEditor.blueprint.legacy.tokensUnit')}`}
                        {timelineMetrics.synapticExchange !== null && (
                          <span className="ml-2 text-[10px] text-ide-muted">
                            {t('aiInstanceEditor.blueprint.legacy.exchangeMeasured')}
                          </span>
                        )}
                      </p>

                    </div>

                    <div className="relative">
                      <span className="absolute -left-6 top-1 h-2.5 w-2.5 rounded-full bg-violet-300 border border-violet-200/70" />
                      <p className="text-[11px] text-ide-muted">{t('aiInstanceEditor.blueprint.legacy.lastSyncLabel')}</p>
                      <p className="text-xs text-ide-text">
                        {timelineMetrics.updatedAt} {timelineMetrics.updatedRelative && `(${timelineMetrics.updatedRelative})`}
                      </p>
                    </div>
                  </div>
                </div>

              </div>
            )}




            {aiInstanceId && <AIConnectorProfilePanel aiInstanceId={aiInstanceId} />}
          </div>
        </div>
        {!aiInstanceId && <div className="ai-editor-supplement ai-editor-profile-content" role="tabpanel" id={`${fieldId}-panel-settings`} aria-labelledby={`${fieldId}-tab-settings`} hidden={editorTab !== 'settings'}>
          <div className="ai-editor-profile-section">
            {!aiInstanceId && (
              <div className="mt-5 pt-3 border-t border-ide-border/40">
                <div className="blueprint-card-header">
                  <LayoutTemplate size={14} className="text-ide-accent" />
                  <span className="blueprint-card-title">Template Catalog</span>
                  {isLoadingTemplates && (
                    <Loader2 size={12} className="ml-auto loading-spinner text-ide-muted" />
                  )}
                </div>
                <p className="mt-2 text-[11px] text-ide-muted leading-relaxed">
                  Select a saved full-state AI template to clone it into a new AI instance.
                </p>

                {isLoadingTemplates ? (
                  <div className="mt-3 rounded-lg border px-3 py-3 text-xs text-ide-muted">
                    Loading templates...
                  </div>
                ) : fullStateTemplates.length > 0 ? (
                  <div className="mt-3 space-y-2">
                    {fullStateTemplates.map((template) => {
                      const isMaterializing = materializingTemplateId === template.template_id
                      const isPromoting = promotingTemplateId === template.template_id
                      return (
                        <div
                          key={template.template_id}
                          className="rounded-lg border border-ide-border/40 px-3 py-2 transition-colors"
                          title={template.description || template.name}
                        >
                          <button
                            type="button"
                            onClick={() => void handleMaterializeTemplate(template)}
                            disabled={Boolean(materializingTemplateId || promotingTemplateId)}
                            className="w-full text-left disabled:opacity-60"
                          >
                            <div className="flex items-center gap-2">
                              {isMaterializing ? (
                                <Loader2 size={13} className="loading-spinner text-ide-accent" />
                              ) : (
                                <LayoutTemplate size={13} className="text-ide-accent" />
                              )}
                              <span className="min-w-0 flex-1 truncate text-xs font-medium text-ide-text">
                                {template.name}
                              </span>
                              <span className="rounded-full border border-ide-border/40 px-2 py-0.5 text-[10px] text-ide-muted">
                                full-state
                              </span>
                            </div>
                            {template.description && (
                              <p className="mt-1 line-clamp-2 text-[10px] leading-relaxed text-ide-muted">
                                {template.description}
                              </p>
                            )}
                          </button>
                          <div className="mt-2 flex flex-wrap gap-1.5">
                            <button
                              type="button"
                              onClick={() => handleViewTemplateJson(template)}
                              className="inline-flex items-center gap-1 rounded-md border border-ide-border/40 px-2 py-1 text-[10px] text-ide-muted hover:text-ide-text hover:border-ide-accent/40"
                            >
                              <Eye size={11} /> JSON
                            </button>
                            <button
                              type="button"
                              onClick={() => void handleCopyTemplateJson(template)}
                              className="inline-flex items-center gap-1 rounded-md border border-ide-border/40 px-2 py-1 text-[10px] text-ide-muted hover:text-ide-text hover:border-ide-accent/40"
                            >
                              <Clipboard size={11} /> Copy
                            </button>
                            <button
                              type="button"
                              onClick={() => handleDownloadTemplateJson(template)}
                              className="inline-flex items-center gap-1 rounded-md border border-ide-border/40 px-2 py-1 text-[10px] text-ide-muted hover:text-ide-text hover:border-ide-accent/40"
                            >
                              <Download size={11} /> Download
                            </button>
                            <button
                              type="button"
                              onClick={() => void handlePromoteTemplateToSystem(template)}
                              disabled={Boolean(materializingTemplateId || promotingTemplateId)}
                              className="inline-flex items-center gap-1 rounded-md border border-ide-border/40 px-2 py-1 text-[10px] text-ide-muted hover:text-ide-text hover:border-ide-accent/40 disabled:opacity-60"
                            >
                              {isPromoting ? <Loader2 size={11} className="loading-spinner" /> : <UploadCloud size={11} />}
                              Promote
                            </button>
                          </div>
                        </div>
                      )
                    })}
                  </div>
                ) : (
                  <div className="mt-3 rounded-lg border border-dashed border-ide-border/40 px-3 py-3 text-xs text-ide-muted">
                    No saved full-state AI templates yet. Open an existing AI and use the template button to save one first.
                  </div>
                )}
              </div>
            )}

            {/* Hint for new AI */}
            {!aiInstanceId && (
              <div className="blueprint-card">
                <p className="text-xs text-ide-muted leading-relaxed">
                  {t('aiInstanceEditor.blueprint.newAiHint')}
                </p>
              </div>
            )}
          </div>
        </div>}

        {portfolioOpened && aiInstanceId && <div className="portfolio-tab-content" role="tabpanel" id={`${fieldId}-panel-portfolio`} aria-labelledby={`${fieldId}-tab-portfolio`} hidden={editorTab !== 'portfolio'}><PortfolioPanel
          ref={portfolioRef} key={aiInstanceId} aiInstanceId={aiInstanceId} name={aiInstance.name}
          description={aiInstance.description} profileImage={toRenderableProfileImageUrl(aiInstance.profile_image_url)} savedIdentity={savedIdentityRef.current} ownedAIs={ownedAIs}
          onStateChange={setPortfolioState}
        /></div>}
        {editorTab === 'portfolio' && !aiInstanceId && <div className="portfolio-empty" role="tabpanel" id={`${fieldId}-panel-portfolio`} aria-labelledby={`${fieldId}-tab-portfolio`}>{t('portfolio.newAi')}</div>}
        {aiInstanceId && <div role="tabpanel" id={`${fieldId}-panel-settings`} aria-labelledby={`${fieldId}-tab-settings`} hidden={editorTab !== 'settings'} className="ai-editor-supplement ai-editor-profile-content">
          <div className="ai-editor-profile-section space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div><h3 className="text-base font-semibold text-ide-text">{t('aiInstanceEditor.layout.motionAvatar')}</h3><p className="mt-1 text-sm text-ide-muted">{t(canToggleMotionAvatar ? 'aiInstanceEditor.layout.motionHint' : 'aiInstanceEditor.layout.motionUnavailable')}</p></div>
              <button type="button" role="switch" aria-label={t('aiInstanceEditor.layout.motionAvatar')} aria-checked={motionAvatarEnabled} disabled={!canToggleMotionAvatar || saving} onClick={handleToggleMotionAvatar} className="btn-tactile min-h-11">
                <Sparkles size={14} aria-hidden="true" />{t(motionAvatarEnabled ? 'aiInstanceEditor.layout.enabled' : 'aiInstanceEditor.layout.disabled')}
              </button>
            </div>
              <div className="mt-5 pt-3 border-t border-ide-border/40">
                <div className="blueprint-card-header">
                  <KeyRound size={14} className="text-ide-accent" />
                  <span className="blueprint-card-title">{t('aiInstanceEditor.blueprint.accessTokens.title')}</span>
                  <button
                    type="button"
                    onClick={handleToggleTokenPanel}
                    className="ml-auto text-[11px] px-2 py-1 rounded-md border border-ide-border/60 text-ide-text hover:border-ide-accent/40 hover:text-ide-accent"
                  >
                    {isTokenPanelOpen ? t('aiInstanceEditor.blueprint.accessTokens.collapse') : t('aiInstanceEditor.blueprint.accessTokens.open')}
                  </button>
                </div>

                {isTokenPanelOpen ? (
                  <div className="mt-3 space-y-3">
                    <p className="text-[11px] text-ide-muted">
                      {t('aiInstanceEditor.blueprint.accessTokens.description')}
                    </p>

                    {isLoadingTokens ? (
                      <p className="text-xs text-ide-muted">{t('aiInstanceEditor.blueprint.accessTokens.loading')}</p>
                    ) : sortAccessTokens.length === 0 ? (
                      <p className="text-xs text-ide-muted">{t('aiInstanceEditor.blueprint.accessTokens.empty')}</p>
                    ) : (
                      <div className="space-y-2">
                        {sortAccessTokens.map((token) => (
                          <div
                            key={token.token_id}
                            className="rounded-md border border-ide-border/40 px-3 py-2"
                          >
                            <div className="flex items-start justify-between gap-2">
                              <div className="min-w-0">
                                <p className="truncate text-xs font-medium text-ide-text">{token.name}</p>
                                <p className="text-[10px] text-ide-muted">{token.token_prefix}</p>
                              </div>
                              <p className={`text-[10px] mt-0.5 ${token.is_active ? 'text-emerald-300' : 'text-ide-muted'}`}>
                                {token.is_active ? t('aiInstanceEditor.blueprint.accessTokens.active') : t('aiInstanceEditor.blueprint.accessTokens.inactive')}
                              </p>
                            </div>
                            <div className="mt-1 text-[10px] text-ide-muted">
                              {t('aiInstanceEditor.blueprint.accessTokens.created')} {formatTokenDate(token.created_at, locale)} · {t('aiInstanceEditor.blueprint.accessTokens.usage')} {token.usage_count}
                            </div>
                          </div>
                        ))}
                      </div>
                    )}

                    <button
                      type="button"
                      onClick={handleCreateAccessToken}
                      disabled={isIssuingToken}
                      className="btn-tactile text-xs"
                    >
                      {isIssuingToken ? (
                        <Loader2 size={12} className="loading-spinner" />
                      ) : (
                        <span>{t('aiInstanceEditor.blueprint.accessTokens.create')}</span>
                      )}
                    </button>

                    {issuedToken && (
                      <div className="space-y-2">
                        <p className="text-[11px] text-ide-muted">{t('aiInstanceEditor.blueprint.accessTokens.issuedHint')}</p>
                        <div className="rounded-md border border-ide-border/50 px-3 py-2">
                          <p className="break-all text-xs font-mono text-ide-text">{issuedToken}</p>
                        </div>
                        <div>
                          <button
                            type="button"
                            onClick={handleCopyIssuedToken}
                            className="btn-tactile text-xs"
                          >
                            {t('aiInstanceEditor.blueprint.accessTokens.copy')}
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                ) : null}
              </div>
            <section className="space-y-3 border-t border-ide-border/70 pt-4">
              <h3 className="text-base font-semibold text-ide-text">{t('aiInstanceEditor.layout.management')}</h3>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={handleDeleteAI}
                  disabled={isDeleting}
                  className="group overlay-anchor overlay-anchor--interactive btn-tactile text-rose-300 hover:text-rose-200 bg-transparent border border-rose-500/30"
                  title={t('aiInstanceEditor.actions.releaseIdentity')}
                >
                  {isDeleting ? <Loader2 size={14} className="loading-spinner" /> : <Trash2 size={14} />}
                  <span className="text-xs">{t('aiInstanceEditor.actions.releaseIdentity')}</span>
                </button>
                <button
                  type="button"
                  onClick={handleToggleFavorite}
                  className="btn-tactile bg-transparent border border-ide-border/35 hover:border-ide-accent/35"
                  title={isFavorite ? t('aiInstanceEditor.actions.favoriteRemove') : t('aiInstanceEditor.actions.favoriteAdd')}
                >
                  <Star
                    size={13}
                    fill={isFavorite ? 'currentColor' : 'none'}
                    className={isFavorite ? 'text-amber-300' : 'text-ide-muted'}
                  />
                  <span className="text-xs">
                    {isFavorite ? t('aiInstanceEditor.actions.favoriteRemove') : t('aiInstanceEditor.actions.favoriteAdd')}
                  </span>
                </button>
                <button
                  type="button"
                  onClick={handleCaptureTemplate}
                  disabled={isCapturingTemplate}
                  className="btn-tactile bg-transparent border border-ide-border/35 hover:border-ide-accent/35"
                  title={t('aiInstanceEditor.layout.captureTemplate')}
                >
                  {isCapturingTemplate ? <Loader2 size={14} className="loading-spinner" /> : <LayoutTemplate size={14} />}
                  <span className="text-xs">{t('aiInstanceEditor.layout.captureTemplate')}</span>
                </button>
                <button
                  type="button"
                  onClick={handleExportAI}
                  disabled={isExporting}
                  className="btn-tactile bg-transparent border border-ide-border/35 hover:border-ide-accent/35"
                  title={t('aiInstanceEditor.actions.export')}
                >
                  {isExporting ? <Loader2 size={14} className="loading-spinner" /> : <FileDown size={14} />}
                  <span className="text-xs">{t('aiInstanceEditor.actions.export')}</span>
                </button>
              </div>
            </section>
          </div>
        </div>}
        {/* Footer */}
        <div className="dossier-footer dossier-footer--split">
          <div className="dossier-actions">
            {editorTab === 'portfolio' && <div><p role="status">{t(portfolioState.dirty ? 'portfolio.dirty' : 'portfolio.clean')}</p><p className="portfolio-hint">{t('portfolio.saveScope')}</p></div>}
          </div>

          <div className="dossier-actions">
            <button onClick={() => void requestEditorClose()} className="btn-tactile">
              {t('aiInstanceEditor.actions.cancel')}
            </button>
            {editorTab !== 'activity' && <button
              onClick={handleSave}
              disabled={saving || uploadingImage || portfolioState.saving || (editorTab === 'portfolio' && (!portfolioState.ready || !portfolioState.dirty))}
              className="btn-tactile btn-tactile--primary"
              title={`${t('aiInstanceEditor.actions.saveChanges')} (${saveShortcutLabel})`}
            >
              {(saving || portfolioState.saving) ? (
                <>
                  <Loader2 size={14} className="loading-spinner" />
                  {t('aiInstanceEditor.actions.saving')}
                </>
              ) : (
                <>
                  <Save size={14} />
                  {t('aiInstanceEditor.actions.saveChanges')}
                </>
              )}
            </button>}
          </div>
        </div>
      </div>
      <ConfirmModal {...confirmDeleteModalProps} />
      <ConfirmModal {...confirmDiscardProps} />

      {templateJsonViewer && (
        <div className="modal-overlay-heavy z-modal">
          <div className="modal-surface-solid relative w-[min(860px,92vw)] max-h-[82vh] overflow-hidden rounded-2xl border border-ide-border bg-ide-bg shadow-none">
            <div className="flex items-center justify-between border-b border-ide-border px-4 py-3">
              <div>
                <h3 className="text-sm font-semibold text-ide-text">Template JSON</h3>
                <p className="text-xs text-ide-muted">{templateJsonViewer.title}</p>
              </div>
              <button
                type="button"
                onClick={() => setTemplateJsonViewer(null)}
                className="p-2 rounded-lg text-ide-muted transition-colors"
              >
                <X size={16} />
              </button>
            </div>
            <pre className="m-0 max-h-[64vh] overflow-auto whitespace-pre-wrap break-words p-4 text-[11px] leading-relaxed text-ide-text">
              {templateJsonViewer.json}
            </pre>
          </div>
        </div>
      )}

      {/* Profile Image Viewer Modal */}
      {showImageViewer && renderableProfileImageUrl && (
        <div
          className="modal-overlay-heavy z-modal"
          onPointerDownCapture={imageViewerOverlayDismiss.onRootPointerDownCapture}
          onPointerDown={imageViewerOverlayDismiss.onOverlayPointerDown}
          onClick={imageViewerOverlayDismiss.onOverlayClick}
        >
          <div ref={imageViewerRef} role="dialog" aria-modal="true" aria-label={t('aiInstanceEditor.image.profileViewerAlt')} tabIndex={-1}
            className="modal-surface-solid relative max-w-[80vw] max-h-[80vh] overflow-hidden rounded-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            {/* Close button */}
            <button
              type="button"
              aria-label={t('common.close')}
              onClick={() => setShowImageViewer(false)}
              className="btn-tactile absolute right-2 top-2 z-10 min-h-11 bg-ide-bg text-ide-text"
            >
              <X size={24} />
            </button>

            {/* Image */}
            <img
              src={renderableProfileImageUrl}
              alt={t('aiInstanceEditor.image.profileViewerAlt')}
              className="max-w-full max-h-[80vh] object-contain"
              decoding="async"
            />

            {/* Edit button */}
            <button
              onClick={() => {
                setShowImageViewer(false)
                setShowImageEditor(true)
              }}
              className="absolute bottom-4 right-4 flex items-center gap-2 px-4 py-2 bg-[color:color-mix(in_oklab,var(--on-scrim)_10%,transparent)] hover:bg-[color:color-mix(in_oklab,var(--on-scrim)_20%,transparent)] text-[color:var(--on-scrim)] rounded-lg transition-colors"
            >
              <Pencil size={16} />
              <span className="text-sm font-medium">{t('aiInstanceEditor.image.editorTitle')}</span>
            </button>
          </div>
        </div>
      )}

      {/* Profile Image Editor (Generative Studio) */}
      {showImageEditor && renderableProfileImageUrl && (
        <ImageEditModal
          imageUrl={renderableProfileImageUrl}
          uploadMode="identity"
          onClose={() => setShowImageEditor(false)}
          onSave={async (editedImageRef) => {
            try {
              let nextImageUrl = editedImageRef
              if (!isAssetImageUrl(nextImageUrl)) {
                const normalizedDataUrl = normalizeRawBase64ToDataUrl(editedImageRef)
                if (normalizedDataUrl) {
                  nextImageUrl = await uploadDataImageToAssetUrl(normalizedDataUrl)
                }
              }

              applyProfileImageGallery(replaceProfileImage(profileImageGallery, nextImageUrl))
              setError(null)
            } catch (err) {
              console.error(t('aiInstanceEditor.errors.applyEditedImageFailed'), err)
              setError(toErrorMessage(err, 'aiInstanceEditor.errors.applyEditedImageFailed'))
            } finally {
              setShowImageEditor(false)
            }
          }}
        />
      )}

      <ExpandedEditorModal
        open={descriptionExpanded}
        onClose={() => setDescriptionExpanded(false)}
        title={t('aiInstanceEditor.descriptionEditor.title')}
        subtitle={t('aiInstanceEditor.descriptionEditor.subtitle')}
        closeLabel={t('aiInstanceEditor.descriptionEditor.closeLabel')}
      >
        <MarkdownStudio
          value={aiInstance.description || ''}
          onChange={(value) => handleChange('description', value)}
          placeholder={t('aiInstanceEditor.descriptionEditor.placeholder')}
          initialMode="live"
          allowPreviewQuickEdit
          minHeight={520}
          className="h-full min-h-0 markdown-studio-editor markdown-studio-editor--expanded"
        />
      </ExpandedEditorModal>
    </div>
  )
}

export default AIInstanceEditor
