import {
  AlertCircle,
  AudioLines,
  Bot,
  Calendar,
  Check,
  CheckCircle2,
  CheckSquare,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  ExternalLink,
  Grid2x2,
  Image as ImageIcon,
  List,
  Loader2,
  Maximize2,
  MessageCircle,
  Minimize2,
  Orbit,
  Paperclip,
  PanelsTopLeft,
  Pause,
  Pencil,
  Play,
  Search,
  Send,
  SlidersHorizontal,
  Sparkles,
  Square,
  Tag,
  Trash2,
  Upload,
  Video,
  X,
  type LucideIcon,
} from 'lucide-react'
import clsx from 'clsx'
import React, { Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { shallow } from 'zustand/shallow'
import apiClient from '../../api/client'
import type { GallerySource } from '../../api/uiRuntime.contract'
import useGalleryAI from '../../hooks/useGalleryAI'
import { SyncTarget, useSyncFocus, useSyncSubscription } from '../../hooks/useSyncFocus'
import useStore from '../../stores/useStore'
import {
  buildRealtimeGalleryItemFromEvent,
  hasHiddenInternalGalleryTag,
  isFinalRealtimeGalleryAssetEvent,
  isRealtimeGalleryAssetEvent,
  isSameRealtimeGalleryItem,
  normalizeGalleryId,
} from '../../utils/galleryRealtime'
import { resolveMediaUrlForRender } from '../../utils/mediaUrl'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'

import { requestMiniNativeDownload } from '../../services/miniNativeActivityBridge'
import { useTranslation, type TranslationKey } from '../../locales'
import { ConfirmModal, useConfirm } from '../ui'
import { AIIdentityAvatar } from '../ui/AIIdentityAvatar'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'
import { AIBindingSelector, AIResponseNotification } from '.'
import { fetchGalleryAssetBlob } from './services/galleryApi'
import GalleryMediaThumb from './GalleryMediaThumb'
import { GALLERY_CARD_PREVIEW_SIZES, buildGalleryPreviewSrcSet } from './galleryPreview'
import {
  clearTransientFilePickerIntent,
  markTransientFilePickerIntent,
} from '../chat/core/helpers/filePickerLifecycle'
import {
  mapSequential,
  mapSequentialSettled,
} from '../../utils/asyncBatch'
import { normalizeSpiralMediaType, type SpiralGalleryItem } from './spiral/spiralItemModel'

// Spiral 모드는 무거운 3D 인터랙션 코드라 lazy chunk로만 로드한다.
// 모드를 켜기 전에는 코드/CSS 어느 것도 다운로드·실행되지 않는다.
const GallerySpiralView = React.lazy(() => import('./spiral/GallerySpiralView'))

const ChatMini = React.lazy(() => import('../chat/modes/ChatMini'))
const ImageEditModal = React.lazy(() => import('./ImageEditModal'))

function GallerySecondaryFallback() {
  return (
    <div className="fixed inset-0 z-portal flex items-center justify-center bg-black/20" role="status">
      <Loader2 size={24} className="animate-spin text-ide-accent" />
    </div>
  )
}

const FLUX_SOURCE_PREFIX = 'bfl_flux2_'
const KLING_SOURCE_PREFIX = 'kling_'
const MOBILE_MASONRY_INITIAL_COUNT = 10
const DESKTOP_MASONRY_INITIAL_COUNT = 24
const MOBILE_MASONRY_BATCH_COUNT = 8
const DESKTOP_MASONRY_BATCH_COUNT = 18
const MOBILE_INITIAL_EAGER_THUMB_COUNT = 10
const DESKTOP_INITIAL_EAGER_THUMB_COUNT = 10
const GALLERY_INITIAL_PAGE_LIMIT = 40
const GALLERY_PAGE_LIMIT = 40
const GALLERY_UPLOAD_ACCEPT = [
  'image/*',
  'video/*',
  'audio/*',
  '.png',
  '.jpg',
  '.jpeg',
  '.gif',
  '.webp',
  '.bmp',
  '.avif',
  '.mp4',
  '.mov',
  '.webm',
  '.m4v',
  '.avi',
  '.mkv',
  '.mp3',
  '.wav',
  '.ogg',
  '.m4a',
  '.aac',
  '.flac',
  '.opus',
].join(',')

type GalleryLayoutMode = 'mixed' | 'grid' | 'list' | 'spiral'
type GalleryScopeMode = 'current_ai' | 'my_all'

const GALLERY_LAYOUT_MODE_STORAGE_KEY = 'kait_gallery_layout_mode'
const EMPTY_SPIRAL_ITEMS: SpiralGalleryItem[] = []
const GALLERY_VIDEO_PREVIEW_AUTOPLAY_STORAGE_KEY = 'kait_gallery_video_preview_autoplay_enabled'
const GALLERY_LAYOUT_OPTIONS: Array<{ mode: GalleryLayoutMode; label: string; icon: LucideIcon }> = [
  { mode: 'mixed', label: 'Mixed', icon: PanelsTopLeft },
  { mode: 'grid', label: 'Square', icon: Grid2x2 },
  { mode: 'list', label: 'List', icon: List },
  { mode: 'spiral', label: 'Spiral', icon: Orbit },
]
const GALLERY_LIST_PREVIEW_WIDTHS = [256, 480, 640] as const
const GALLERY_SOURCE_INFO_BY_ID: Record<string, { label: string; colorClass: string }> = {
  // 이미지 소스
  dalle_generate_image: { label: 'DALL-E', colorClass: 'gallery-badge-dalle' },
  gemini_imagen: { label: 'Gemini', colorClass: 'gallery-badge-gemini' },
  openai_native: { label: 'GPT', colorClass: 'gallery-badge-gpt' },
  gpt_image: { label: 'GPT', colorClass: 'gallery-badge-gpt' },
  'Local Upload': { label: 'Upload', colorClass: 'gallery-badge-upload' },
  manual: { label: 'Manual', colorClass: 'gallery-badge-manual' },
  // 비디오 소스
  veo_generate_video: { label: 'Veo', colorClass: 'gallery-badge-veo' },
  sora_generate_video: { label: 'Sora', colorClass: 'gallery-badge-sora' },
  video_upload: { label: 'Video Upload', colorClass: 'gallery-badge-upload' },
  // 오디오 소스
  kling_text_to_audio: { label: 'Kling Audio', colorClass: 'gallery-badge-gemini' },
  audio_upload: { label: 'Audio Upload', colorClass: 'gallery-badge-upload' },
}
const GALLERY_SQUARE_PREVIEW_SIZES = '(max-width: 767px) calc(50vw - 18px), (max-width: 1279px) calc(34vw - 18px), (max-width: 1599px) calc(20vw - 18px), calc(17vw - 18px)'
const GALLERY_LIST_PREVIEW_SIZES = '(max-width: 640px) 84px, 112px'

function isSupportedGalleryLayoutMode(value: string | null): value is GalleryLayoutMode {
  return value === 'mixed' || value === 'grid' || value === 'list' || value === 'spiral'
}

function resolveInitialGalleryLayoutMode(): GalleryLayoutMode {
  try {
    const raw = localStorage.getItem(GALLERY_LAYOUT_MODE_STORAGE_KEY)
    if (isSupportedGalleryLayoutMode(raw)) return raw
  } catch {
    // ignore persistence failures
  }
  return 'mixed'
}

function resolveInitialGalleryVideoPreviewAutoplay(): boolean {
  try {
    const raw = localStorage.getItem(GALLERY_VIDEO_PREVIEW_AUTOPLAY_STORAGE_KEY)
    if (raw === '0') return false
    if (raw === '1') return true
  } catch {
    // ignore persistence failures
  }
  return true
}

function inferGalleryUploadMediaType(file: File): 'image' | 'video' | 'audio' | null {
  const mime = (file.type || '').toLowerCase()
  const filename = (file.name || '').toLowerCase()

  if (mime.startsWith('image/')) return 'image'
  if (mime.startsWith('video/')) return 'video'
  if (mime.startsWith('audio/')) return 'audio'

  if (/\.(png|jpe?g|gif|webp|bmp|avif)$/i.test(filename)) return 'image'
  if (/\.(mp4|mov|webm|m4v|avi|mkv)$/i.test(filename)) return 'video'
  if (/\.(mp3|wav|ogg|m4a|aac|flac|opus)$/i.test(filename)) return 'audio'

  return null
}

function hasDraggedFiles(event: Pick<React.DragEvent<HTMLElement>, 'dataTransfer'> | DragEvent): boolean {
  const types = event.dataTransfer?.types
  if (!types) return false
  return Array.from(types).includes('Files')
}

function getFeaturedCardAspectRatio(item: { width?: number; height?: number; media_type?: string }): string {
  const width = typeof item.width === 'number' ? item.width : Number.NaN
  const height = typeof item.height === 'number' ? item.height : Number.NaN

  if (Number.isFinite(width) && Number.isFinite(height) && width > 0 && height > 0) {
    const ratio = width / height
    if (ratio < 0.8) return '4 / 5'
    if (ratio > 1.8) return '16 / 10'
    return `${width} / ${height}`
  }

  return item.media_type === 'video' ? '16 / 10' : '4 / 3'
}

function getGalleryLayoutCardAspectRatio(mode: GalleryLayoutMode): string {
  switch (mode) {
    case 'grid':
      return '1 / 1'
    case 'mixed':
    case 'list':
    default:
      return 'auto'
  }
}

function isMobileGalleryViewport(): boolean {
  return typeof window !== 'undefined' && window.matchMedia('(max-width: 767px)').matches
}

function getInitialMasonryRenderCount(): number {
  if (isMobileGalleryViewport()) {
    return MOBILE_MASONRY_INITIAL_COUNT
  }
  return DESKTOP_MASONRY_INITIAL_COUNT
}

function getGalleryMasonryColumnCountFromWidth(width: number, itemCount = Number.POSITIVE_INFINITY): number {
  if (width <= 0) return 1

  let preferredColumnCount = 1
  if (width < 520) preferredColumnCount = 2
  else if (width < 960) preferredColumnCount = 3
  else if (width < 1440) preferredColumnCount = 4
  else preferredColumnCount = 5

  if (!Number.isFinite(itemCount)) return preferredColumnCount

  const safeItemCount = Math.max(1, Math.floor(itemCount))
  const maxUsefulColumnCount = safeItemCount <= 2
    ? safeItemCount
    : Math.ceil(safeItemCount / 2)

  return Math.max(1, Math.min(preferredColumnCount, safeItemCount, maxUsefulColumnCount))
}


function getGalleryColumnPreviewSizes(columnCount: number): string {
  const safeColumnCount = Math.max(1, Math.min(6, Math.round(columnCount)))

  switch (safeColumnCount) {
    case 1:
      return '(max-width: 767px) calc(100vw - 24px), calc(100vw - 32px)'
    case 2:
      return '(max-width: 767px) calc(50vw - 18px), calc(50vw - 24px)'
    case 3:
      return '(max-width: 767px) calc(50vw - 18px), calc(34vw - 18px)'
    case 4:
      return '(max-width: 767px) calc(50vw - 18px), calc(25vw - 18px)'
    case 5:
      return GALLERY_CARD_PREVIEW_SIZES
    case 6:
    default:
      return GALLERY_SQUARE_PREVIEW_SIZES
  }
}

function getGalleryFeaturedPreviewSizes(itemCount: number): string {
  if (itemCount <= 1) {
    return '(max-width: 767px) calc(100vw - 24px), calc(50vw - 24px)'
  }
  if (itemCount === 2) {
    return '(max-width: 767px) calc(50vw - 18px), calc(50vw - 24px)'
  }
  if (itemCount === 3) {
    return '(max-width: 767px) calc(34vw - 18px), calc(34vw - 18px)'
  }
  return '(max-width: 767px) calc(50vw - 18px), calc(25vw - 18px)'
}

function getGalleryMasonryItemAspectRatio(item: { width?: number; height?: number; media_type?: string }): number {
  const width = typeof item.width === 'number' ? item.width : Number.NaN
  const height = typeof item.height === 'number' ? item.height : Number.NaN

  if (Number.isFinite(width) && Number.isFinite(height) && width > 0 && height > 0) {
    return width / height
  }

  if (item.media_type === 'video') return 16 / 10
  if (item.media_type === 'audio') return 16 / 9
  return 4 / 3
}

function getGalleryMasonryItemHeightEstimate(item: { width?: number; height?: number; media_type?: string }): number {
  const aspectRatio = getGalleryMasonryItemAspectRatio(item)
  const clampedAspectRatio = Math.min(Math.max(aspectRatio, 0.5), 2.4)
  return 1 / clampedAspectRatio
}

function buildGalleryMasonryColumns<T extends { width?: number; height?: number; media_type?: string }>(
  items: T[],
  columnCount: number,
): T[][] {
  const safeColumnCount = Math.max(1, Math.min(columnCount, items.length || 1))
  const columns = Array.from({ length: safeColumnCount }, () => [] as T[])
  const columnHeights = Array.from({ length: safeColumnCount }, () => 0)

  items.forEach((item) => {
    let targetColumnIndex = 0
    for (let columnIndex = 1; columnIndex < safeColumnCount; columnIndex += 1) {
      if (columnHeights[columnIndex] < columnHeights[targetColumnIndex]) {
        targetColumnIndex = columnIndex
      }
    }

    columns[targetColumnIndex].push(item)
    columnHeights[targetColumnIndex] += getGalleryMasonryItemHeightEstimate(item)
  })

  return columns
}

function getInitialGalleryThumbPriorityCount(): number {
  if (isMobileGalleryViewport()) {
    return MOBILE_INITIAL_EAGER_THUMB_COUNT
  }
  return DESKTOP_INITIAL_EAGER_THUMB_COUNT
}

function getGalleryMasonryBatchCount(): number {
  if (isMobileGalleryViewport()) {
    return MOBILE_MASONRY_BATCH_COUNT
  }
  return DESKTOP_MASONRY_BATCH_COUNT
}

function isPlainGalleryRecord(value: unknown): value is Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const prototype = Object.getPrototypeOf(value)
  return prototype === Object.prototype || prototype === null
}

function areGalleryValuesEqual(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true

  if (Array.isArray(a) && Array.isArray(b)) {
    if (a.length !== b.length) return false
    for (let index = 0; index < a.length; index += 1) {
      if (!areGalleryValuesEqual(a[index], b[index])) return false
    }
    return true
  }

  if (isPlainGalleryRecord(a) && isPlainGalleryRecord(b)) {
    const aKeys = Object.keys(a)
    const bKeys = Object.keys(b)
    if (aKeys.length !== bKeys.length) return false
    for (const key of aKeys) {
      if (!Object.prototype.hasOwnProperty.call(b, key)) return false
      if (!areGalleryValuesEqual(a[key], b[key])) return false
    }
    return true
  }

  return false
}

function getGalleryItemIdentityKey(item: { id?: unknown; url?: unknown; thumbnail_url?: unknown }): string {
  const normalizedId = normalizeGalleryId(item.id)
  if (normalizedId) return `id:${normalizedId}`

  const url = typeof item.url === 'string' ? item.url : ''
  if (url) return `url:${url}`

  const thumbnailUrl = typeof item.thumbnail_url === 'string' ? item.thumbnail_url : ''
  if (thumbnailUrl) return `thumb:${thumbnailUrl}`

  return ''
}

function preserveGalleryItemIdentity<
  T extends { id?: unknown; url?: unknown; thumbnail_url?: unknown }
>(prevItems: T[], nextItems: T[]): T[] {
  if (prevItems.length === 0 || nextItems.length === 0) return nextItems

  const prevByKey = new Map<string, T>()
  for (const item of prevItems) {
    const identityKey = getGalleryItemIdentityKey(item)
    if (identityKey) {
      prevByKey.set(identityKey, item)
    }
  }

  const stabilizedItems = nextItems.map((item) => {
    const identityKey = getGalleryItemIdentityKey(item)
    if (!identityKey) return item

    const prevItem = prevByKey.get(identityKey)
    return prevItem && areGalleryValuesEqual(prevItem, item) ? prevItem : item
  })

  if (
    prevItems.length === stabilizedItems.length
    && stabilizedItems.every((item, index) => item === prevItems[index])
  ) {
    return prevItems
  }

  return stabilizedItems
}

function mergeGalleryItemPatch<T extends Record<string, unknown>>(prevItem: T, patch: Partial<T>): T {
  const nextItem = { ...prevItem, ...patch } as T
  return areGalleryValuesEqual(prevItem, nextItem) ? prevItem : nextItem
}

function sanitizeGalleryDownloadName(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const cleaned = value
    .trim()
    .replace(/[^a-zA-Z0-9._ -]+/g, '-')
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-')
    .replace(/^[-.]+|[-.]+$/g, '')
  return cleaned.length > 0 ? cleaned.slice(0, 96) : null
}

function inferGalleryAssetExtension(url: unknown, mimeType?: string | null): string {
  const normalizedMime = typeof mimeType === 'string' ? mimeType.toLowerCase() : ''
  if (normalizedMime.includes('png')) return 'png'
  if (normalizedMime.includes('webp')) return 'webp'
  if (normalizedMime.includes('gif')) return 'gif'
  if (normalizedMime.includes('avif')) return 'avif'
  if (normalizedMime.includes('mp4')) return 'mp4'
  if (normalizedMime.includes('webm')) return 'webm'
  if (normalizedMime.includes('mpeg')) return 'mp3'
  if (normalizedMime.includes('wav')) return 'wav'
  if (normalizedMime.includes('ogg')) return 'ogg'
  if (normalizedMime.includes('jpeg') || normalizedMime.includes('jpg')) return 'jpg'

  if (typeof url === 'string') {
    const match = url.split('?')[0]?.match(/\.([a-zA-Z0-9]{2,5})$/)
    if (match?.[1]) return match[1].toLowerCase()
  }

  return 'asset'
}

function buildGalleryDownloadName(item: any, mimeType?: string | null): string {
  const baseName = sanitizeGalleryDownloadName(item?.title)
    || sanitizeGalleryDownloadName(item?.prompt)
    || sanitizeGalleryDownloadName(item?.id)
    || 'kait-gallery-asset'
  const extension = inferGalleryAssetExtension(item?.url, mimeType || item?.mime_type)
  if (extension === 'asset' || baseName.toLowerCase().endsWith(`.${extension}`)) return baseName
  return `${baseName}.${extension}`
}

function formatGalleryDetailTitle(item: any, fallback: string): string {
  return item?.title || item?.prompt || fallback
}

function normalizeGalleryScopeId(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  return normalized || null
}

const GALLERY_HIDDEN_INTERNAL_ROLES = new Set(['profile_image', 'connector_icon', 'internal_cache', 'derivative'])
const GALLERY_LEGACY_PROFILE_DESCRIPTIONS = new Set(['user profile image', 'ai profile image', 'mcp connector icon'])

function isGalleryProfileAsset(item: any): boolean {
  const role = typeof item?.asset_role === 'string' ? item.asset_role.trim() : ''
  if (GALLERY_HIDDEN_INTERNAL_ROLES.has(role)) return true
  const tags = Array.isArray(item?.tags) ? item.tags : []
  const hasLegacyTag = tags.some((tag: unknown) => {
    const normalized = String(tag || '').trim().toLowerCase()
    return normalized === '__profile_image__'
      || normalized === '__ai_profile_image__'
      || normalized === '__connector_icon__'
      || normalized === 'profile'
  })
  if (hasLegacyTag) return true

  const title = String(item?.title || '').trim().toLowerCase()
  const description = String(item?.description || '').trim().toLowerCase()
  if (title === 'profile_image' && description === 'user profile image') return true
  return GALLERY_LEGACY_PROFILE_DESCRIPTIONS.has(description)
}

function isGalleryLegacyUnscopedAsset(item: any): boolean {
  if (item?.visibility === 'legacy_unscoped' || item?.scope_kind === 'legacy_unscoped') return true
  return !normalizeGalleryScopeId(item?.owner_user_id)
}

function isGalleryItemInAIScope(item: any, aiInstanceId: string | null): boolean {
  if (!aiInstanceId) return false
  const candidates = [
    item?.owner_ai_instance_id,
    item?.created_by_ai_instance_id,
  ]
    .map((value) => normalizeGalleryScopeId(value))
    .filter((value): value is string => Boolean(value))
  if (candidates.length === 0) {
    return Boolean(normalizeGalleryScopeId(item?.owner_user_id))
  }
  return candidates.includes(aiInstanceId)
}

interface StoreState {
  closeGallery: () => void
  currentAI: Record<string, unknown> | null
  createViewportInstance: (
    type: string,
    initialState?: Record<string, unknown>,
    title?: string | null,
    options?: { activate?: boolean }
  ) => string | null
  activateViewport: (instanceId: string) => void
}

/**
 * GalleryModal - Immersive Media Gallery
 * Civitai/Grok 스타일의 몰입형 갤러리
 *
 * 🎨 Theme-aware: CSS 변수 사용으로 다크/라이트 테마 지원
 * 🔄 Real-time Sync: AI Create 이미지 자동 반영
 */
function GalleryModal() {
  const { t, locale } = useTranslation()
  const { closeGallery, createViewportInstance, activateViewport, currentAI } = useStore((state) => ({
    closeGallery: (state as any).closeGallery as () => void,
    currentAI: ((state as any).currentAI || null) as Record<string, unknown> | null,
    createViewportInstance: (state as any).createViewportInstance as StoreState['createViewportInstance'],
    activateViewport: (state as any).activateViewport as StoreState['activateViewport'],
  }), shallow) as StoreState

  // Focus-aware sync: 갤러리가 열려있는 동안 이벤트 우선 처리
  useSyncFocus(SyncTarget.GALLERY, { trackState: false })

  const [loading, setLoading] = useState(true)
  const [items, setItems] = useState<any[]>([])
  const [availableSources, setAvailableSources] = useState<GallerySource[]>([])
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)
  const [loadedServerItemCount, setLoadedServerItemCount] = useState(0)
  const [hasMoreServerItems, setHasMoreServerItems] = useState(false)
  const [isFetchingNextPage, setIsFetchingNextPage] = useState(false)
  const [totalItems, setTotalItems] = useState(0)

  // 필터 상태
  const [searchQuery, setSearchQuery] = useState('')
  const [selectedSource, setSelectedSource] = useState('all')
  const [selectedMediaType, setSelectedMediaType] = useState('all')  // all, image, video, audio
  const [galleryScopeMode, setGalleryScopeMode] = useState<GalleryScopeMode>('my_all')
  const [includeLegacyUnscoped, setIncludeLegacyUnscoped] = useState(false)
  const [includeProfileAssets, setIncludeProfileAssets] = useState(false)
  const [showFilters, setShowFilters] = useState(false)

  // UI 상태
  const [selectedItem, setSelectedItem] = useState<any | null>(null)
  const [fullscreenMode, setFullscreenMode] = useState(false)
  const [editMode, setEditMode] = useState(false)  // 이미지 Edit 모드
  const [deleting, setDeleting] = useState<string | null>(null)
  const [uploading, setUploading] = useState(false)
  const [isDragOver, setIsDragOver] = useState(false)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const searchInputRef = useRef<HTMLInputElement | null>(null)
  const containerRef = useRef<HTMLDivElement>(null)
  const scrollViewportRef = useRef<HTMLDivElement | null>(null)
  const masonryLoadMoreRef = useRef<HTMLDivElement | null>(null)
  const dragDepthRef = useRef(0)
  const refreshTimerRef = useRef<number | null>(null)
  const nextPageRequestInFlightRef = useRef(false)

  const [masonryViewportWidth, setMasonryViewportWidth] = useState<number>(() => (typeof window !== 'undefined' ? window.innerWidth : 0))
  const [visibleMasonryCount, setVisibleMasonryCount] = useState(() => getInitialMasonryRenderCount())
  const initialThumbPriorityCount = useMemo(() => getInitialGalleryThumbPriorityCount(), [])
  const masonryBatchCount = useMemo(() => getGalleryMasonryBatchCount(), [])
  const [layoutMode, setLayoutMode] = useState<GalleryLayoutMode>(() => resolveInitialGalleryLayoutMode())
  const [autoPlayVideoPreview, setAutoPlayVideoPreview] = useState<boolean>(() => resolveInitialGalleryVideoPreviewAutoplay())
  const [showToolbarTray, setShowToolbarTray] = useState(false)

  const hasToolbarSecondaryState = showFilters
    || selectedSource !== 'all'
    || galleryScopeMode !== 'my_all'
    || includeLegacyUnscoped
    || includeProfileAssets
    || !autoPlayVideoPreview
  const isToolbarTrayOpen = showToolbarTray || showFilters
  const toggleToolbarTray = useCallback(() => {
    if (showFilters) {
      setShowFilters(false)
      setShowToolbarTray(false)
      return
    }
    setShowToolbarTray((prev) => !prev)
  }, [showFilters])

  // 일괄 Select 상태
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [lastSelectedId, setLastSelectedId] = useState<string | null>(null)
  const [bulkDeleting, setBulkDeleting] = useState(false)

  // AI 바인딩 상태
  const [showAISelector, setShowAISelector] = useState(false)
  const {
    boundAI,
    queryMode,
    bindAI,
    unbindAI,
    queryLoading,
    runQuery,
    aiResponse,
    aiResponseExpanded,
    toggleResponseExpanded,
    closeResponse,
  } = useGalleryAI()

  // ChatMini 통합 상태
  const [showChatMini, setShowChatMini] = useState(false)
  const [chatAttachments, setChatAttachments] = useState<any[]>([])

  // Delete confirmation modal (avoid native confirm in Electron)
  const [confirmDelete, confirmModalProps] = useConfirm('gallery-delete')

  // 실제 Search에 사용되는 쿼리 (Query Mode에서는 업데이트 안함)
  const [activeSearchQuery, setActiveSearchQuery] = useState('')

  const currentAIId = useMemo(() => normalizeGalleryScopeId(currentAI?.['ai_instance_id']), [currentAI])
  const currentAINameValue = currentAI?.['name']
  const currentAIName = typeof currentAINameValue === 'string' && currentAINameValue.trim()
    ? currentAINameValue.trim()
    : t('gallery.modal.currentAI')
  const scopedAIInstanceId = galleryScopeMode === 'current_ai' ? currentAIId : null
  const galleryItemAlt = t('gallery.modal.itemAlt')
  const formatDetailTitle = useCallback(
    (item: any) => formatGalleryDetailTitle(item, t('gallery.modal.untitledAsset')),
    [t]
  )

  const loadSources = useCallback(async () => {
    try {
      const response = await apiClient.getGallerySources({
        aiInstanceId: scopedAIInstanceId,
        includeLegacyUnscoped,
        includeProfileAssets,
      })
      const responseWithStats = response as typeof response & { stats?: { by_source?: Record<string, unknown> } }
      const uniqueSources = responseWithStats.stats?.by_source ? Object.keys(responseWithStats.stats.by_source) : []
      void uniqueSources
      setAvailableSources(Array.isArray(response.sources) ? response.sources : [])
    } catch (err) {
      console.error('Failed to load gallery sources:', err)
      setAvailableSources([])
    }
  }, [currentAIId, galleryScopeMode, includeLegacyUnscoped, includeProfileAssets, scopedAIInstanceId])

  // 갤러리 아이템 로드 - activeSearchQuery 사용 (searchQuery 아님!)
  const loadItems = useCallback(async ({
    suppressSpinner = false,
    limit = GALLERY_INITIAL_PAGE_LIMIT,
  }: { suppressSpinner?: boolean; limit?: number } = {}) => {
    try {
      if (!suppressSpinner) {
        setLoading(true)
      }
      setError(null)

      const effectiveLimit = Math.max(1, limit)
      const itemsData = await apiClient.getGalleryItems({
        mediaType: selectedMediaType,
        source: selectedSource === 'all' ? null : selectedSource,
        search: activeSearchQuery || null,
        aiInstanceId: scopedAIInstanceId,
        includeLegacyUnscoped,
        includeProfileAssets,
        limit: effectiveLimit,
        offset: 0,
      })

      const normalizedItems = (itemsData.items || []).map((item) => ({
        ...item,
        id: normalizeGalleryId(item.id) || item.id,
      }))
      setItems((prev) => preserveGalleryItemIdentity(prev, normalizedItems))
      setLoadedServerItemCount(normalizedItems.length)
      setTotalItems(typeof itemsData.total === 'number' ? itemsData.total : normalizedItems.length)
      setHasMoreServerItems((typeof itemsData.total === 'number' ? itemsData.total : normalizedItems.length) > normalizedItems.length)
    } catch (err) {
      console.error('Failed to load gallery:', err)
      setError(t('gallery.modal.errors.loadFailed'))
    }
    // try/finally 대신 후행 정리: catch가 rethrow하지 않고 try에 early return이 없어 동등.
    // finally 구문은 React Compiler가 컴포넌트 전체를 bailout시킨다.
    if (!suppressSpinner) {
      setLoading(false)
    }
  }, [selectedSource, selectedMediaType, activeSearchQuery, currentAIId, galleryScopeMode, includeLegacyUnscoped, includeProfileAssets, scopedAIInstanceId, normalizeGalleryId, t])

  const scheduleGalleryRefresh = useCallback(() => {
    if (refreshTimerRef.current !== null) return
    refreshTimerRef.current = window.setTimeout(async () => {
      refreshTimerRef.current = null
      await Promise.all([loadItems({ suppressSpinner: true, limit: Math.max(loadedServerItemCount, GALLERY_INITIAL_PAGE_LIMIT) }), loadSources()])
    }, 120)
  }, [loadItems, loadSources, loadedServerItemCount])

  const loadNextPage = useCallback(async () => {
    if (nextPageRequestInFlightRef.current || isFetchingNextPage || !hasMoreServerItems) return
    nextPageRequestInFlightRef.current = true
    setIsFetchingNextPage(true)
    try {
      const itemsData = await apiClient.getGalleryItems({
        mediaType: selectedMediaType,
        source: selectedSource === 'all' ? null : selectedSource,
        search: activeSearchQuery || null,
        aiInstanceId: scopedAIInstanceId,
        includeLegacyUnscoped,
        includeProfileAssets,
        limit: GALLERY_PAGE_LIMIT,
        offset: loadedServerItemCount,
      })
      const normalizedItems = (itemsData.items || []).map((item) => ({
        ...item,
        id: normalizeGalleryId(item.id) || item.id,
      }))
      setItems((prev) => {
        const next = [...prev]
        let changed = false

        for (const incoming of normalizedItems) {
          const existingIndex = next.findIndex((item) => isSameRealtimeGalleryItem(item, incoming))
          if (existingIndex === -1) {
            next.push(incoming)
            changed = true
            continue
          }

          const existingItem = next[existingIndex]
          const stabilizedItem = areGalleryValuesEqual(existingItem, incoming)
            ? existingItem
            : incoming

          if (stabilizedItem !== existingItem) {
            next[existingIndex] = stabilizedItem
            changed = true
          }
        }

        return changed ? next : prev
      })
      setLoadedServerItemCount((prev) => prev + normalizedItems.length)
      const nextTotal = typeof itemsData.total === 'number' ? itemsData.total : loadedServerItemCount + normalizedItems.length
      setTotalItems(nextTotal)
      setHasMoreServerItems((loadedServerItemCount + normalizedItems.length) < nextTotal)
    } catch (err) {
      console.error('Failed to load next gallery page:', err)
      setError(t('gallery.modal.errors.loadMoreFailed'))
    }
    nextPageRequestInFlightRef.current = false
    setIsFetchingNextPage(false)
  }, [activeSearchQuery, hasMoreServerItems, includeLegacyUnscoped, includeProfileAssets, isFetchingNextPage, loadedServerItemCount, normalizeGalleryId, scopedAIInstanceId, selectedMediaType, selectedSource, t])

  const matchesGalleryFilters = useCallback((item: any) => {
    if (!includeProfileAssets && hasHiddenInternalGalleryTag(item?.tags)) return false
    if (!includeProfileAssets && isGalleryProfileAsset(item)) return false
    if (!includeLegacyUnscoped && isGalleryLegacyUnscopedAsset(item)) return false
    if (galleryScopeMode === 'current_ai' && currentAIId && !isGalleryItemInAIScope(item, currentAIId)) return false
    if (selectedMediaType !== 'all' && item.media_type !== selectedMediaType) return false
    if (selectedSource !== 'all' && item.source !== selectedSource) return false
    if (activeSearchQuery) {
      const query = activeSearchQuery.toLowerCase()
      const haystack = `${item.title || ''} ${item.description || ''} ${item.prompt || ''}`.toLowerCase()
      if (!haystack.includes(query)) return false
    }
    return true
  }, [selectedMediaType, selectedSource, activeSearchQuery, currentAIId, galleryScopeMode, includeLegacyUnscoped, includeProfileAssets])

  useEffect(() => {
    loadItems({ limit: GALLERY_INITIAL_PAGE_LIMIT })
  }, [loadItems])

  useEffect(() => {
    loadSources()
  }, [loadSources])

  // 필터 변경 시 Select Reset (Search어 제외 - 쿼리 모드에서 타이핑해도 Select 유지)
  useEffect(() => {
    setSelectedIds((prev) => (prev.size === 0 ? prev : new Set()))
    setLastSelectedId((prev) => (prev === null ? prev : null))
  }, [selectedSource, selectedMediaType, galleryScopeMode, currentAIId, includeLegacyUnscoped, includeProfileAssets])

  // Real-time sync: 갤러리 이벤트 구독 (새 이미지 Create 시 자동 Refresh)
  useSyncSubscription(SyncTarget.GALLERY, (event) => {
    const eventType = typeof event?.eventType === 'string' ? event.eventType : ''
    const action = typeof event?.action === 'string' ? event.action : ''

    if (isRealtimeGalleryAssetEvent(eventType)) {
      const newItem = buildRealtimeGalleryItemFromEvent(event)
      if (newItem && !hasHiddenInternalGalleryTag(newItem.tags) && matchesGalleryFilters(newItem)) {
        setItems((prev) => {
          const existingIndex = prev.findIndex((item) => isSameRealtimeGalleryItem(item, newItem))
          if (existingIndex === -1) return [newItem, ...prev]

          const existing = prev[existingIndex]
          const existingId = normalizeGalleryId(existing.id)
          const mergedId = (isFinalRealtimeGalleryAssetEvent(eventType) && newItem.id)
            ? newItem.id
            : (existingId || newItem.id)
          const merged = mergeGalleryItemPatch(existing, {
            ...newItem,
            id: mergedId,
            isNew: existing.isNew || newItem.isNew,
          })
          if (merged === existing) return prev

          const next = [...prev]
          next[existingIndex] = merged

          if (existingId && mergedId && existingId !== mergedId) {
            setSelectedIds((prevIds) => {
              if (!prevIds.has(existingId)) return prevIds
              const updated = new Set(prevIds)
              updated.delete(existingId)
              updated.add(mergedId)
              return updated
            })
            setLastSelectedId((prevId) => (prevId === existingId ? mergedId : prevId))
            setSelectedItem((prevItem: any) => {
              if (!prevItem || prevItem.id !== existingId) return prevItem
              return { ...prevItem, ...merged, id: mergedId }
            })
          }

          return next
        })
        return
      }

      if (isFinalRealtimeGalleryAssetEvent(eventType)) {
        scheduleGalleryRefresh()
        void loadSources()
      }
      return
    }

    // 새 아이템이 Create되면 목록 Refresh (fallback)
    if (action === 'created' || action === 'refresh') {
      scheduleGalleryRefresh()
    }
    // Delete된 아이템은 로컬 상태에서 제거 + Select 상태에서도 제거
    if (action === 'deleted') {
      const removedId = normalizeGalleryId(event.resource_id || (event.data as any)?.asset_id)
      if (!removedId) return
      setItems(prev => prev.filter(item => item.id !== removedId))
      setTotalItems((prev) => Math.max(0, prev - 1))
      scheduleGalleryRefresh()
      void loadSources()
      setSelectedIds(prev => {
        if (prev.has(removedId)) {
          const next = new Set(prev)
          next.delete(removedId)
          return next
        }
        return prev
      })
    }
  }, [loadItems, loadSources, matchesGalleryFilters, scheduleGalleryRefresh])

  // Search 디바운스 → activeSearchQuery 업데이트 (Query Mode에서는 Disable)
  // searchQuery: Input창에 보이는 값 (Search/AI 쿼리 공용)
  // activeSearchQuery: 실제 갤러리 Search에 사용되는 값
  useEffect(() => {
    // Query Mode에서는 activeSearchQuery 업데이트 안함
    if (queryMode) return
    const timer = setTimeout(() => {
      setActiveSearchQuery(searchQuery)
    }, 300)
    return () => clearTimeout(timer)
  }, [searchQuery, queryMode])

  // 이미지 네비게이션 (이미지만 필터링)
  // Avoid rebuilding the image-only list during normal gallery interactions such as
  // search typing or opening the filter tray. React Scan showed GalleryModal itself
  // as the expensive render owner, so keep fullscreen-only derived data out of the
  // hot path when no detail/fullscreen navigation is active.
  const imageItems = useMemo(() => (
    fullscreenMode
      ? items.filter((item) => item.media_type !== 'video')
      : []
  ), [fullscreenMode, items])
  const currentImageIndex = useMemo(() => (
    fullscreenMode && selectedItem ? imageItems.findIndex((item) => item.id === selectedItem.id) : -1
  ), [fullscreenMode, imageItems, selectedItem])

  const goToPrevious = useCallback(() => {
    if (currentImageIndex > 0) {
      setSelectedItem(imageItems[currentImageIndex - 1])
    }
  }, [currentImageIndex, imageItems])

  const goToNext = useCallback(() => {
    if (currentImageIndex < imageItems.length - 1) {
      setSelectedItem(imageItems[currentImageIndex + 1])
    }
  }, [currentImageIndex, imageItems])

  // === 일괄 Select 핸들러 (키보드 핸들러보다 먼저 정의) ===
  const isSelected = useCallback((id: string) => selectedIds.has(id), [selectedIds])

  const toggleSelection = useCallback((id: string, e?: MouseEvent | React.MouseEvent) => {
    e?.stopPropagation()
    const shiftKey = e?.shiftKey

    setSelectedIds((prev) => {
      const next = new Set(prev)

      // Shift+클릭: 범위 Select
      if (shiftKey && lastSelectedId) {
        const currentIndex = items.findIndex((item) => item.id === id)
        const lastIndex = items.findIndex((item) => item.id === lastSelectedId)
        if (currentIndex !== -1 && lastIndex !== -1) {
          const [start, end] = currentIndex < lastIndex
            ? [currentIndex, lastIndex]
            : [lastIndex, currentIndex]
          for (let i = start; i <= end; i++) {
            next.add(items[i].id)
          }
          return next
        }
      }

      // 일반 토글
      if (next.has(id)) {
        next.delete(id)
      } else {
        next.add(id)
      }
      return next
    })

    setLastSelectedId(id)
  }, [items, lastSelectedId])

  const selectAll = useCallback(() => {
    setSelectedIds(new Set(items.map((item) => item.id)))
  }, [items])

  const clearSelection = useCallback(() => {
    setSelectedIds(new Set())
    setLastSelectedId(null)
  }, [])

  // 일괄 Delete
  const handleBulkDelete = useCallback(async () => {
    if (selectedIds.size === 0) return
    const confirmed = await confirmDelete({
      title: t('gallery.modal.confirm.deleteItemsTitle'),
      message: t('gallery.modal.confirm.deleteItemsMessage', { count: selectedIds.size }),
      confirmText: t('common.delete'),
      cancelText: t('common.cancel'),
      variant: 'danger',
    })
    if (!confirmed) return

    try {
      setBulkDeleting(true)
      const idsToDelete = Array.from(selectedIds)

      // 병렬 Delete (최대 5개씩)
      const chunkSize = 5
      for (let i = 0; i < idsToDelete.length; i += chunkSize) {
        const chunk = idsToDelete.slice(i, i + chunkSize)
        await Promise.all(
          chunk.map((id) => {
            const item = items.find((it) => it.id === id)
            return apiClient.deleteGalleryItem(id as string, item?.media_type || 'image')
          })
        )
      }

      setItems((prev) => prev.filter((item) => !selectedIds.has(item.id)))
      setTotalItems((prev) => Math.max(0, prev - selectedIds.size))
      scheduleGalleryRefresh()
      void loadSources()
      setSuccess(t('gallery.modal.messages.deletedItems', { count: selectedIds.size }))
      clearSelection()
      setTimeout(() => setSuccess(null), 2000)
    } catch (err) {
      console.error('Bulk delete failed:', err)
      setError(t('gallery.modal.errors.bulkDeleteFailed'))
    }
    setBulkDeleting(false)
    // Restore focus to container to prevent focus trap
    requestAnimationFrame(() => containerRef.current?.focus())
  }, [selectedIds, items, clearSelection, confirmDelete, loadSources, scheduleGalleryRefresh, t])

  // Select 항목 가져오기 (향후 첨부 등 확장용)
  const getSelectedItems = useCallback(() => {
    return items.filter((item) => selectedIds.has(item.id))
  }, [items, selectedIds])

  // 갤러리 아이템을 ChatMini Attachment 형식으로 변환 (base64)
  const convertItemToBase64 = useCallback(async (item: any) => {
    try {
      const blob = await fetchGalleryAssetBlob(item.url)
      const mime = blob.type || 'image/jpeg'

      return new Promise((resolve, reject) => {
        const reader = new FileReader()
        reader.onloadend = () => {
          const result = reader.result as string
          // Extract raw base64 (remove data URI prefix)
          const base64Data = result.split(',')[1] || result
          resolve({
            filename: item.title || `gallery_${item.id}`,
            content_base64: base64Data,
            mime,
          })
        }
        reader.onerror = reject
        reader.readAsDataURL(blob)
      })
    } catch (err) {
      console.error('[Gallery] Failed to convert item to base64:', err)
      return null
    }
  }, [])

  // ChatMini 열기 (Select된 이미지를 Attachment로 전달)
  const openChatMini = useCallback(async () => {
    const selectedItems = getSelectedItems().filter(item => item.media_type !== 'video')

    // 이미지가 있으면 base64로 변환
    if (selectedItems.length > 0) {
      const attachments = (await mapSequential(
        selectedItems,
        (item) => convertItemToBase64(item)
      )).filter(Boolean)
      setChatAttachments(attachments)
    } else {
      setChatAttachments([])
    }

    setShowChatMini(true)
  }, [getSelectedItems, convertItemToBase64])

  // ChatMini에서 AI 변경 시 갤러리 바인딩도 동기화
  const handleChatMiniAIChange = useCallback((newAI: any) => {
    if (newAI) {
      bindAI(newAI)
    }
  }, [bindAI])

  // ChatMini가 열려있을 때 Select 변경 시 Attachment 실시간 동기화
  useEffect(() => {
    if (!showChatMini) return

    const syncAttachments = async () => {
      const selectedItems = getSelectedItems().filter(item => item.media_type !== 'video')
      if (selectedItems.length > 0) {
        const attachments = (await mapSequential(
          selectedItems,
          (item) => convertItemToBase64(item)
        )).filter(Boolean)
        setChatAttachments(attachments)
      } else {
        setChatAttachments([])
      }
    }

    syncAttachments()
  }, [showChatMini, selectedIds, getSelectedItems, convertItemToBase64])

  // 키보드 단축키
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      // Escape 처리 (우선순위: 전체화면 > 상세보기 > SelectClear > 갤러리Close)
      if (e.key === 'Escape') {
        if (e.defaultPrevented) return
        if (fullscreenMode) {
          setFullscreenMode(false)
        } else if (selectedItem) {
          setSelectedItem(null)
        } else if (selectedIds.size > 0) {
          clearSelection()
        } else {
          closeGallery()
        }
        return
      }

      // Ctrl/Cmd + A: Select All
      if ((e.ctrlKey || e.metaKey) && e.key === 'a' && !selectedItem && !fullscreenMode) {
        e.preventDefault()
        selectAll()
        return
      }

      // Delete/Backspace: Select 항목 Delete (Input 필드에 포커스 없을 때만)
      const isInputFocused = ['INPUT', 'TEXTAREA'].includes(document.activeElement?.tagName || '') ||
        (document.activeElement as HTMLElement)?.isContentEditable
      if ((e.key === 'Delete' || e.key === 'Backspace') && selectedIds.size > 0 && !selectedItem && !isInputFocused) {
        e.preventDefault()
        handleBulkDelete()
        return
      }

      if (e.key === '/' && !selectedItem && !fullscreenMode) {
        e.preventDefault()
        searchInputRef.current?.focus()
      }

      // Fullscreen에서 좌우 화살표로 이동
      if (fullscreenMode && selectedItem?.media_type !== 'video') {
        if (e.key === 'ArrowLeft') {
          e.preventDefault()
          goToPrevious()
        } else if (e.key === 'ArrowRight') {
          e.preventDefault()
          goToNext()
        }
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [selectedItem, fullscreenMode, closeGallery, goToPrevious, goToNext, selectedIds, clearSelection, selectAll, handleBulkDelete])

  const uploadMediaFiles = useCallback(async (files: File[]) => {
    if (!files.length) return

    const supportedFiles: File[] = []
    const unsupportedFiles: string[] = []

    for (const file of files) {
      if (inferGalleryUploadMediaType(file)) {
        supportedFiles.push(file)
      } else {
        unsupportedFiles.push(file.name || 'unknown file')
      }
    }

    if (!supportedFiles.length) {
      setError(t('gallery.modal.errors.unsupportedUploadFormats'))
      setTimeout(() => setError(null), 3000)
      return
    }

    try {
      setUploading(true)
      setError(null)
      setSuccess(null)

      const results = await mapSequentialSettled(
        supportedFiles,
        (file) => apiClient.uploadGalleryMedia(file, file.name, '', '')
      )

      const uploadedCount = results.filter((result) => result.status === 'fulfilled').length
      const failedCount = results.length - uploadedCount

      if (uploadedCount > 0) {
        scheduleGalleryRefresh()
      }

      if (uploadedCount > 0) {
        const parts = [t('gallery.modal.messages.uploadedFiles', { count: uploadedCount })]
        if (failedCount > 0) parts.push(t('gallery.modal.messages.failedCount', { count: failedCount }))
        if (unsupportedFiles.length > 0) parts.push(t('gallery.modal.messages.unsupportedCount', { count: unsupportedFiles.length }))
        setSuccess(parts.join(' · '))
        setTimeout(() => setSuccess(null), 3000)
      } else {
        const parts = [t('gallery.modal.errors.uploadFailed')]
        if (unsupportedFiles.length > 0) parts.push(t('gallery.modal.messages.unsupportedCount', { count: unsupportedFiles.length }))
        setError(parts.join(' · '))
        setTimeout(() => setError(null), 3000)
      }

      results.forEach((result, index) => {
        if (result.status === 'rejected') {
          console.error('[Gallery] Failed to upload file:', supportedFiles[index]?.name, result.reason)
        }
      })
    } catch (err) {
      console.error('Failed to upload media:', err)
      setError(t('gallery.modal.errors.uploadFailed'))
      setTimeout(() => setError(null), 3000)
    }
    clearTransientFilePickerIntent()
    setUploading(false)
    if (fileInputRef.current) fileInputRef.current.value = ''
  }, [scheduleGalleryRefresh, t])

  // 파일 Upload
  const handleFileUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || [])
    if (!files.length) {
      clearTransientFilePickerIntent()
      return
    }
    await uploadMediaFiles(files)
  }

  const handleGalleryDragEnter = useCallback((e: React.DragEvent<HTMLDivElement>) => {
    if (!hasDraggedFiles(e)) return
    e.preventDefault()
    e.stopPropagation()
    dragDepthRef.current += 1
    setIsDragOver(true)
  }, [])

  const handleGalleryDragOver = useCallback((e: React.DragEvent<HTMLDivElement>) => {
    if (!hasDraggedFiles(e)) return
    e.preventDefault()
    e.stopPropagation()
    e.dataTransfer.dropEffect = 'copy'
    if (!isDragOver) setIsDragOver(true)
  }, [isDragOver])

  const handleGalleryDragLeave = useCallback((e: React.DragEvent<HTMLDivElement>) => {
    if (!hasDraggedFiles(e)) return
    e.preventDefault()
    e.stopPropagation()
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1)
    if (dragDepthRef.current === 0) {
      setIsDragOver(false)
    }
  }, [])

  const handleGalleryDrop = useCallback((e: React.DragEvent<HTMLDivElement>) => {
    if (!hasDraggedFiles(e)) return
    e.preventDefault()
    e.stopPropagation()
    dragDepthRef.current = 0
    setIsDragOver(false)
    const files = Array.from(e.dataTransfer.files || [])
    void uploadMediaFiles(files)
  }, [uploadMediaFiles])

  // 아이템 Delete
  const handleDelete = useCallback(async (itemId: string, mediaType = 'image') => {
    const confirmed = await confirmDelete({
      title: t('gallery.modal.confirm.deleteItemTitle'),
      message: t('gallery.modal.confirm.deleteItemMessage'),
      confirmText: t('common.delete'),
      cancelText: t('common.cancel'),
      variant: 'danger',
    })
    if (!confirmed) return

    try {
      setDeleting(itemId)
      await apiClient.deleteGalleryItem(itemId, mediaType)
      setItems((prev) => prev.filter((i) => i.id !== itemId))
      setTotalItems((prev) => Math.max(0, prev - 1))
      scheduleGalleryRefresh()
      void loadSources()
      setSuccess(t('gallery.modal.messages.deleted'))
      if (selectedItem?.id === itemId) setSelectedItem(null)
      setTimeout(() => setSuccess(null), 2000)
    } catch (err) {
      console.error('Failed to delete:', err)
      setError(t('gallery.modal.errors.deleteFailed'))
    }
    setDeleting(null)
    // Restore focus to container to prevent focus trap
    requestAnimationFrame(() => containerRef.current?.focus())
  }, [selectedItem, confirmDelete, loadSources, scheduleGalleryRefresh, t])

  // URL Copy
  const handleCopyUrl = useCallback((itemId: string, mediaType = 'image') => {
    const apiPath = mediaType === 'video'
      ? 'video-search'
      : mediaType === 'audio'
        ? 'audio-search'
        : 'image-search'
    const url = `${window.location.origin}/api/v1/${apiPath}/assets/${itemId}`
    navigator.clipboard.writeText(url)
    setSuccess(t('gallery.modal.messages.urlCopied'))
    setTimeout(() => setSuccess(null), 2000)
  }, [t])

  const handleDownloadItem = useCallback(async (item: any) => {
    const sourceUrl = resolveMediaUrlForRender(item?.url) || item?.url
    if (!sourceUrl) {
      setError(t('gallery.modal.errors.downloadUnavailable'))
      setTimeout(() => setError(null), 2500)
      return
    }

    const downloadName = buildGalleryDownloadName(item)
    const nativeDownloadResult = await requestMiniNativeDownload({
      url: sourceUrl,
      filename: downloadName,
      mimeType: item?.mime_type,
      mediaType: item?.media_type,
    })
    if (nativeDownloadResult === 'saved') {
      setSuccess(t('gallery.modal.messages.downloadSaved'))
      setTimeout(() => setSuccess(null), 2500)
      return
    }
    if (nativeDownloadResult === 'rejected' || nativeDownloadResult === 'timeout') {
      setError(t('gallery.modal.errors.downloadUnavailable'))
      setTimeout(() => setError(null), 3000)
      return
    }

    try {
      const blob = await fetchGalleryAssetBlob(sourceUrl)
      const objectUrl = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = objectUrl
      link.download = buildGalleryDownloadName(item, blob.type)
      link.rel = 'noopener noreferrer'
      document.body.appendChild(link)
      link.click()
      document.body.removeChild(link)
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
      setSuccess(t('gallery.modal.messages.downloadStarted'))
      setTimeout(() => setSuccess(null), 2000)
    } catch (err) {
      console.error('[Gallery] Download failed:', err)
      const link = document.createElement('a')
      link.href = sourceUrl
      link.download = downloadName
      link.rel = 'noopener noreferrer'
      document.body.appendChild(link)
      link.click()
      document.body.removeChild(link)
      setSuccess(t('gallery.modal.messages.openingDownload'))
      setTimeout(() => setSuccess(null), 2000)
    }
  }, [t])

  const handleOpenInViewportPreview = useCallback((item: any) => {
    const sourceUrl = resolveMediaUrlForRender(item?.url) || item?.url
    if (!sourceUrl) {
      setError(t('gallery.modal.errors.previewUnavailable'))
      setTimeout(() => setError(null), 2500)
      return
    }

    const title = formatDetailTitle(item)
    const previewInstanceId = createViewportInstance('preview', {
      url: sourceUrl,
      source_url: sourceUrl,
      filePath: sourceUrl,
      file_path: sourceUrl,
      title,
      media_type: item?.media_type || 'image',
      mime_type: item?.mime_type,
      width: item?.width,
      height: item?.height,
      thumbnail_url: item?.thumbnail_url,
    }, t('gallery.modal.viewportPreviewTitle', { title }), { activate: true })

    if (!previewInstanceId) {
      setError(t('gallery.modal.errors.openPreviewFailed'))
      setTimeout(() => setError(null), 2500)
      return
    }

    activateViewport(previewInstanceId)
    setSelectedItem(null)
    closeGallery()
  }, [activateViewport, closeGallery, createViewportInstance, formatDetailTitle, t])

  // 소스 Info - CSS 변수 기반 색상
  const getSourceInfo = useCallback((source: string) => {
    if (typeof source === 'string' && source.startsWith(FLUX_SOURCE_PREFIX)) {
      return { label: 'FLUX', colorClass: 'gallery-badge-gemini' }
    }
    if (typeof source === 'string' && source.startsWith(KLING_SOURCE_PREFIX)) {
      return { label: 'Kling', colorClass: 'gallery-badge-gemini' }
    }

    return GALLERY_SOURCE_INFO_BY_ID[source] || { label: source || t('gallery.modal.unknownSource'), colorClass: 'gallery-badge-manual' }
  }, [t])

  // 날짜 포맷
  const formatDate = useCallback((dateStr: string) => {
    if (!dateStr) return ''
    const date = new Date(dateStr)
    const now = new Date()
    const diffMs = now.getTime() - date.getTime()
    const diffMins = Math.floor(diffMs / (1000 * 60))
    const diffHours = Math.floor(diffMs / (1000 * 60 * 60))
    const diffDays = Math.floor(diffMs / (1000 * 60 * 60 * 24))

    if (diffMins < 1) return t('gallery.modal.date.justNow')
    if (diffMins < 60) return t('gallery.modal.date.minutesAgo', { count: diffMins })
    if (diffHours < 24) return t('gallery.modal.date.hoursAgo', { count: diffHours })
    if (diffDays < 7) return t('gallery.modal.date.daysAgo', { count: diffDays })
    return date.toLocaleDateString(locale === 'ko' ? 'ko-KR' : 'en-US', { month: 'short', day: 'numeric' })
  }, [locale, t])

  const sourceCatalog = useMemo(() => {
    const map = new Map<string, GallerySource>()
    for (const source of availableSources) {
      if (source?.id) map.set(source.id, source)
    }
    return map
  }, [availableSources])

  const visibleSources = useMemo(() => {
    return availableSources.filter((source) => {
      if (!source?.id) return false
      if (selectedMediaType === 'all') return true
      return source.type === selectedMediaType || source.type === 'mixed'
    })
  }, [availableSources, selectedMediaType])

  useEffect(() => {
    if (selectedSource === 'all') return
    if (visibleSources.some((source) => source.id === selectedSource)) return
    setSelectedSource('all')
  }, [selectedSource, visibleSources])

  useLayoutEffect(() => {
    const measureMasonryViewportWidth = () => {
      const measuredWidth = scrollViewportRef.current?.clientWidth
      setMasonryViewportWidth(
        measuredWidth && measuredWidth > 0
          ? measuredWidth
          : (typeof window !== 'undefined' ? window.innerWidth : 0),
      )
    }

    measureMasonryViewportWidth()

    if (typeof ResizeObserver !== 'undefined' && scrollViewportRef.current) {
      const observer = new ResizeObserver(() => {
        measureMasonryViewportWidth()
      })
      observer.observe(scrollViewportRef.current)
      return () => observer.disconnect()
    }

    if (typeof window === 'undefined') return

    window.addEventListener('resize', measureMasonryViewportWidth)
    return () => window.removeEventListener('resize', measureMasonryViewportWidth)
  }, [])

  // Split items: featured section (top) + masonry (rest)
  // Rule: do not turn a single fresh image into a giant hero.
  // Recent videos can be featured, and new still images are only featured when they form a small set.
  const { featuredItems, masonryItems } = useMemo(() => {
    const thirtyMinAgo = Date.now() - 30 * 60 * 1000
    const featured: typeof items = []
    const masonry: typeof items = []
    const newStillCandidateCount = items.filter((item) => item.isNew && item.media_type !== 'video').length
    const allowNewStillFeaturing = newStillCandidateCount >= 2

    items.forEach((item) => {
      const isRecent = new Date(item.created_at).getTime() > thirtyMinAgo
      const shouldFeature =
        (item.media_type === 'video' && isRecent) ||
        (allowNewStillFeaturing && item.isNew)

      if (shouldFeature && featured.length < 4) {
        featured.push(item)
      } else {
        masonry.push(item)
      }
    })

    return { featuredItems: featured, masonryItems: masonry }
  }, [items])

  useEffect(() => {
    try {
      localStorage.setItem(GALLERY_LAYOUT_MODE_STORAGE_KEY, layoutMode)
    } catch {
      // ignore persistence failures
    }
  }, [layoutMode])

  useEffect(() => {
    try {
      localStorage.setItem(GALLERY_VIDEO_PREVIEW_AUTOPLAY_STORAGE_KEY, autoPlayVideoPreview ? '1' : '0')
    } catch {
      // ignore persistence failures
    }
  }, [autoPlayVideoPreview])

  useEffect(() => {
    if (showFilters) {
      setShowToolbarTray(true)
    }
  }, [showFilters])

  useEffect(() => {
    setVisibleMasonryCount(getInitialMasonryRenderCount())
  }, [selectedSource, selectedMediaType, activeSearchQuery, layoutMode, galleryScopeMode, currentAIId, includeLegacyUnscoped, includeProfileAssets])

  const displayItems = useMemo(
    () => (layoutMode === 'mixed' ? masonryItems : items),
    [layoutMode, masonryItems, items]
  )

  // Spiral 모드 전용 경량 카드 모델. 모드가 꺼져 있으면 매핑 자체를 하지 않는다.
  const spiralItems = useMemo<SpiralGalleryItem[]>(() => {
    if (layoutMode !== 'spiral') return EMPTY_SPIRAL_ITEMS
    return items.map((item) => {
      const thumbnailUrl = resolveMediaUrlForRender(item.thumbnail_url || item.url) || null
      const mediaType = normalizeSpiralMediaType(item.media_type)
      return {
        id: String(item.id),
        title: String(item.title || item.prompt || t('gallery.modal.untitledAsset')),
        mediaType,
        thumbnailUrl,
        thumbnailSrcSet: buildGalleryPreviewSrcSet(thumbnailUrl, GALLERY_LIST_PREVIEW_WIDTHS),
        mediaUrl: mediaType === 'video' ? (resolveMediaUrlForRender(item.url) || null) : null,
        isNew: Boolean(item.isNew),
      }
    })
  }, [items, layoutMode, t])

  const handleSpiralOpenItem = useCallback((itemId: string) => {
    const match = items.find((item) => String(item.id) === itemId)
    // 상세 라이트박스는 모달 전체 리렌더를 유발하므로 transition으로 연다.
    // 클릭 프레임이 즉시 커밋되어 스파이럴 드래그/회전이 얼지 않는다.
    if (match) React.startTransition(() => setSelectedItem(match))
  }, [items])

  const visibleMasonryItems = useMemo(
    () => displayItems.slice(0, visibleMasonryCount),
    [displayItems, visibleMasonryCount]
  )
  const priorityVisibleMasonryItemIds = useMemo(() => {
    return new Set(
      visibleMasonryItems
        .slice(0, initialThumbPriorityCount)
        .map((item) => String(item.id))
    )
  }, [initialThumbPriorityCount, visibleMasonryItems])
  const hasMoreMasonryItems = visibleMasonryItems.length < displayItems.length

  useEffect(() => {
    if (!hasMoreMasonryItems && !hasMoreServerItems) return
    const target = masonryLoadMoreRef.current
    const root = scrollViewportRef.current
    if (!target) return

    const observer = new IntersectionObserver(
      (entries) => {
        const firstEntry = entries[0]
        if (!firstEntry?.isIntersecting) return
        setVisibleMasonryCount((prev) => Math.min(prev + masonryBatchCount, displayItems.length))
        if (visibleMasonryItems.length + masonryBatchCount >= displayItems.length && hasMoreServerItems) {
          void loadNextPage()
        }
      },
      {
        root,
        rootMargin: '320px 0px',
        threshold: 0.01,
      }
    )

    observer.observe(target)
    return () => observer.disconnect()
  }, [displayItems.length, hasMoreMasonryItems, hasMoreServerItems, loadNextPage, masonryBatchCount, visibleMasonryItems.length])

  // Render a single gallery card (shared between featured and masonry)
  const renderGalleryCard = useCallback((
    item: any,
    isFeatured = false,
    priority = false,
    forceCover = false,
    eagerLoad = false,
    previewSizes?: string,
  ) => {
    const sourceInfo = getSourceInfo(item.source)
    const isVideo = item.media_type === 'video'
    const isAudio = item.media_type === 'audio'
    const itemSelected = isSelected(item.id)
    const shouldFillFrame = isFeatured || forceCover

    return (
      <div
        key={item.id}
        onClick={() => setSelectedItem(item)}
        className={clsx('gallery-card-frame', shouldFillFrame && 'gallery-card-frame--fill w-full h-full')}
      >
        {/* 미디어 카드 */}
        <div className={`relative overflow-hidden rounded-[10px] md:rounded-[14px] gallery-card transition-all duration-200 cursor-pointer group ${shouldFillFrame ? 'w-full h-full' : ''
          } ${itemSelected ? 'gallery-card--selected' : ''
          } ${item.isNew ? 'gallery-card-new' : ''}`}>
          <GalleryMediaThumb
            item={item}
            isFeatured={isFeatured}
            priority={priority}
            forceCover={forceCover}
            autoPlayVideoPreview={autoPlayVideoPreview}
            eagerLoad={eagerLoad}
            previewSizes={previewSizes}
            fallbackAlt={galleryItemAlt}
            waveformLabel={t('gallery.modal.audio.waveform')}
          />

          {isVideo && !autoPlayVideoPreview && (
            <div className="absolute inset-0 flex items-center justify-center pointer-events-none group-hover:opacity-0 transition-opacity">
              <div className="w-11 h-11 rounded-[16px] bg-black/50 flex items-center justify-center">
                <Play size={24} className="text-white ml-1" fill="currentColor" />
              </div>
            </div>
          )}

          {isAudio && (
            <div className="absolute inset-0 flex items-center justify-center pointer-events-none group-hover:opacity-0 transition-opacity">
              <div className="w-11 h-11 rounded-[16px] bg-black/45 flex items-center justify-center">
                <AudioLines size={22} className="text-white" />
              </div>
            </div>
          )}

          {/* Featured 배지 */}
          {isFeatured && item.isNew && (
            <div className="absolute top-3 right-3 px-2.5 py-1 rounded-[12px] bg-gradient-to-r from-amber-500 to-orange-500 text-white text-[10px] font-medium z-10">
              {t('gallery.modal.newBadgeWithSparkle')}
            </div>
          )}

          {/* Select 체크박스 */}
          <button
            onClick={(e) => toggleSelection(item.id, e)}
            className={`absolute top-3 left-3 w-7 h-7 flex items-center justify-center rounded-lg transition-all duration-200 z-10 ${itemSelected
              ? 'bg-ide-accent text-white opacity-100'
              : 'bg-black/50 text-white opacity-0 group-hover:opacity-100 hover:bg-black/70'
              }`}
            title={itemSelected ? t('gallery.modal.actions.deselect') : t('gallery.modal.actions.selectRangeHint')}
          >
            {itemSelected ? <CheckSquare size={16} /> : <Square size={16} />}
          </button>

          {/* 호버 오버레이 */}
          <div className={`absolute inset-0 gallery-card-overlay transition-all duration-300 ${itemSelected ? 'opacity-50' : 'opacity-0 group-hover:opacity-100'
            }`}>
            {/* 상단 - 소스 배지 */}
            <div className="absolute top-3 left-12 flex gap-2">
              <span className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[12px] text-[11px] font-medium text-white ${sourceInfo.colorClass}`}>
                {isVideo ? <Video size={10} /> : isAudio ? <AudioLines size={10} /> : <Sparkles size={10} />}
                {sourceInfo.label}
              </span>
            </div>

            {/* 상단 우측 - 액션 */}
            {!(isFeatured && item.isNew) && (
              <div className="absolute top-3 right-3 flex gap-2 opacity-0 group-hover:opacity-100 transition-opacity duration-300 delay-100">
                <button
                  onClick={(e) => { e.stopPropagation(); handleCopyUrl(item.id, item.media_type) }}
                  className="gallery-action-button"
                >
                  <Copy size={14} />
                </button>
                <button
                  onClick={(e) => { e.stopPropagation(); handleDelete(item.id, item.media_type) }}
                  disabled={deleting === item.id}
                  className="gallery-action-button gallery-action-delete"
                >
                  {deleting === item.id ? (
                    <Loader2 size={14} className="animate-spin" />
                  ) : (
                    <Trash2 size={14} />
                  )}
                </button>
              </div>
            )}

            {/* Featured + NEW용 액션 버튼 (우측 하단) */}
            {isFeatured && item.isNew && (
              <div className="absolute bottom-16 right-3 flex gap-2 opacity-0 group-hover:opacity-100 transition-opacity duration-300 delay-100">
                <button
                  onClick={(e) => { e.stopPropagation(); handleCopyUrl(item.id, item.media_type) }}
                  className="gallery-action-button"
                >
                  <Copy size={14} />
                </button>
                <button
                  onClick={(e) => { e.stopPropagation(); handleDelete(item.id, item.media_type) }}
                  disabled={deleting === item.id}
                  className="gallery-action-button gallery-action-delete"
                >
                  {deleting === item.id ? (
                    <Loader2 size={14} className="animate-spin" />
                  ) : (
                    <Trash2 size={14} />
                  )}
                </button>
              </div>
            )}

            {/* 하단 - Info */}
            <div className="absolute bottom-0 left-0 right-0 p-2.5 md:p-3">
              {item.prompt && (
                <p className={`gallery-card-prompt mb-2 ${isFeatured ? 'line-clamp-3' : 'line-clamp-2'}`}>
                  {item.prompt}
                </p>
              )}
              <p className="gallery-card-date">
                {formatDate(item.created_at)}
              </p>
            </div>
          </div>
        </div>
      </div>
    )
  }, [
    isSelected,
    toggleSelection,
    handleCopyUrl,
    handleDelete,
    deleting,
    formatDate,
    getSourceInfo,
    setSelectedItem,
    autoPlayVideoPreview,
    galleryItemAlt,
    t,
  ])

  const regularGridClassName = useMemo(() => {
    switch (layoutMode) {
      case 'grid':
        return 'gallery-layout-grid gallery-layout-grid--square'
      case 'list':
        return 'gallery-list'
      case 'mixed':
      default:
        return 'gallery-masonry'
    }
  }, [layoutMode])

  const mixedMasonryLayout = useMemo<{
    columnCount: number
    columns: Array<typeof visibleMasonryItems>
  }>(() => {
    const columnCount = getGalleryMasonryColumnCountFromWidth(
      masonryViewportWidth,
      visibleMasonryItems.length,
    )
    const columns = buildGalleryMasonryColumns(visibleMasonryItems, columnCount)
    return { columnCount: columns.length, columns }
  }, [masonryViewportWidth, visibleMasonryItems])

  const mixedMasonryPreviewSizes = useMemo(
    () => getGalleryColumnPreviewSizes(mixedMasonryLayout.columnCount),
    [mixedMasonryLayout.columnCount]
  )
  const featuredPreviewSizes = useMemo(
    () => getGalleryFeaturedPreviewSizes(featuredItems.length),
    [featuredItems.length]
  )

  const galleryGrid = useMemo(() => (
    <div className="px-1 py-1 md:px-3 md:py-3 space-y-1.5 md:space-y-3">
      {/* Featured Section - Bento Grid for new/special items */}
      {layoutMode === 'mixed' && featuredItems.length > 0 && (
        <div className="mb-1.5 md:mb-2.5">
          <div className="hidden md:flex items-center gap-2 mb-1.5 text-[11px] text-ide-muted uppercase tracking-[0.2em]">
            <Sparkles size={12} className="text-amber-400" />
            <span>{t('gallery.modal.sections.recent')}</span>
          </div>
          <div className={`grid gap-1 md:gap-1.5 ${featuredItems.length === 1
            ? 'grid-cols-1 md:grid-cols-2'
            : featuredItems.length === 2
              ? 'grid-cols-2'
              : featuredItems.length === 3
                ? 'grid-cols-3'
                : 'grid-cols-2 md:grid-cols-4'
            }`}>
            {featuredItems.map((item) => (
              <div
                key={item.id}
                className="overflow-hidden rounded-[10px] md:rounded-[14px]"
                style={{ aspectRatio: getFeaturedCardAspectRatio(item) }}
              >
                {renderGalleryCard(item, true, true, false, true, featuredPreviewSizes)}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Body Section */}
      {displayItems.length > 0 && (
        <>
          <div
            className={regularGridClassName}
            style={layoutMode === 'mixed'
              ? { gridTemplateColumns: `repeat(${Math.max(1, mixedMasonryLayout.columnCount)}, minmax(0, 1fr))` }
              : undefined}
          >
            {layoutMode === 'mixed'
              ? mixedMasonryLayout.columns.map((columnItems, columnIndex) => (
                <div key={`gallery-masonry-column-${columnIndex}`} className="gallery-masonry-column">
                  {columnItems.map((item) => renderGalleryCard(item, false, priorityVisibleMasonryItemIds.has(String(item.id)), false, false, mixedMasonryPreviewSizes))}
                </div>
              ))
              : visibleMasonryItems.map((item, index) => {
              if (layoutMode === 'list') {
                const sourceInfo = getSourceInfo(item.source)
                const thumbnailUrl = resolveMediaUrlForRender(item.thumbnail_url || item.url)
                const thumbnailSrcSet = buildGalleryPreviewSrcSet(thumbnailUrl, GALLERY_LIST_PREVIEW_WIDTHS)
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setSelectedItem(item)}
                    className="gallery-list-item"
                  >
                    <div className="gallery-list-thumb-wrap">
                      {thumbnailUrl ? (
                        <img
                          src={thumbnailUrl}
                          srcSet={thumbnailSrcSet}
                          sizes={thumbnailSrcSet ? GALLERY_LIST_PREVIEW_SIZES : undefined}
                          alt={item.title || galleryItemAlt}
                          className="gallery-list-thumb"
                          loading="eager"
                          fetchPriority={index < initialThumbPriorityCount ? 'high' : 'auto'}
                          decoding="async"
                        />
                      ) : (
                        <div className="gallery-list-thumb-placeholder">
                          {item.media_type === 'video' ? <Video size={18} /> : item.media_type === 'audio' ? <AudioLines size={18} /> : <ImageIcon size={18} />}
                        </div>
                      )}
                    </div>
                    <div className="gallery-list-content">
                      <div className="gallery-list-topline">
                        <span className={`gallery-list-source-badge ${sourceInfo.colorClass}`}>
                          {item.media_type === 'video' ? <Video size={10} /> : item.media_type === 'audio' ? <AudioLines size={10} /> : <Sparkles size={10} />}
                          {sourceInfo.label}
                        </span>
                        <span className="gallery-card-date">{formatDate(item.created_at)}</span>
                      </div>
                      <div className="gallery-list-title-row">
                        <span className="gallery-list-title">{item.title || item.prompt || t('gallery.modal.untitledAsset')}</span>
                        {item.isNew && <span className="gallery-list-new-badge">{t('gallery.modal.newBadge')}</span>}
                      </div>
                      {item.prompt && <p className="gallery-list-prompt">{item.prompt}</p>}
                    </div>
                  </button>
                )
              }

              return (
                <div
                  key={item.id}
                  className={layoutMode === 'grid'
                    ? 'gallery-layout-grid-item gallery-layout-grid-item--square'
                    : 'gallery-layout-grid-item'}
                  style={layoutMode === 'grid'
                    ? undefined
                    : { aspectRatio: getGalleryLayoutCardAspectRatio(layoutMode) }}
                >
                  {renderGalleryCard(item, false, index < initialThumbPriorityCount, layoutMode === 'grid', false, layoutMode === 'grid' ? GALLERY_SQUARE_PREVIEW_SIZES : GALLERY_CARD_PREVIEW_SIZES)}
                </div>
              )
            })}
          </div>
          {(hasMoreMasonryItems || hasMoreServerItems) && (
            <div ref={masonryLoadMoreRef} className="h-10 w-full flex items-center justify-center" aria-hidden="true">
              {isFetchingNextPage ? <Loader2 size={16} className="animate-spin opacity-60" /> : null}
            </div>
          )}
        </>
      )}
    </div>
  ), [
    featuredItems,
    visibleMasonryItems,
    hasMoreMasonryItems,
    renderGalleryCard,
    layoutMode,
    regularGridClassName,
    mixedMasonryLayout,
    mixedMasonryPreviewSizes,
    featuredPreviewSizes,
    formatDate,
    getSourceInfo,
    initialThumbPriorityCount,
    priorityVisibleMasonryItemIds,
    masonryBatchCount,
    galleryItemAlt,
    t,
  ])

  useEffect(() => {
    const preventExternalFileDrop = (event: DragEvent) => {
      if (!hasDraggedFiles(event)) return
      event.preventDefault()
    }

    window.addEventListener('dragover', preventExternalFileDrop)
    window.addEventListener('drop', preventExternalFileDrop)
    return () => {
      window.removeEventListener('dragover', preventExternalFileDrop)
      window.removeEventListener('drop', preventExternalFileDrop)
    }
  }, [])

  useEffect(() => {
    return () => {
      if (refreshTimerRef.current !== null) {
        window.clearTimeout(refreshTimerRef.current)
      }
    }
  }, [])

  const galleryOverlayDismiss = useOverlayDismissGuard(closeGallery)
  const detailOverlayDismiss = useOverlayDismissGuard(() => setSelectedItem(null))
  const fullscreenOverlayDismiss = useOverlayDismissGuard(() => setFullscreenMode(false))

  return (
    <div
      ref={containerRef}
      tabIndex={-1}
      className="fixed inset-0 z-50 outline-none"
      onPointerDownCapture={galleryOverlayDismiss.onRootPointerDownCapture}
      onDragEnter={handleGalleryDragEnter}
      onDragOver={handleGalleryDragOver}
      onDragLeave={handleGalleryDragLeave}
      onDrop={handleGalleryDrop}
    >
      {/* 풀스크린 배경 - Glassmorphism with theme variable */}
      <div
        className="absolute inset-0 gallery-backdrop"
        onPointerDown={galleryOverlayDismiss.onOverlayPointerDown}
        onClick={galleryOverlayDismiss.onOverlayClick}
      />

      {isDragOver && (
        <div className="gallery-drop-overlay pointer-events-none">
          <div className="gallery-drop-overlay-card">
            <Upload size={22} />
            <div className="gallery-drop-overlay-title">{t('gallery.modal.dropOverlay.title')}</div>
            <div className="gallery-drop-overlay-subtitle">{t('gallery.modal.dropOverlay.subtitle')}</div>
          </div>
        </div>
      )}

      {/* Close 버튼 */}
      <button
        onClick={closeGallery}
        className="fixed top-4 right-4 md:top-6 md:right-6 z-50 gallery-icon-button"
      >
        <X size={20} />
      </button>

      {/* 카운터 */}
      <div className="fixed top-4 left-4 md:top-6 md:left-6 z-50 gallery-counter">
        {items.length} / {Math.max(totalItems, items.length)} {t(`gallery.modal.countUnits.${selectedMediaType}` as TranslationKey)}
        {loading && items.length > 0 && <span className="ml-2 opacity-70">{t('gallery.modal.messages.refreshing')}</span>}
      </div>

      {/* 알림 토스트 */}
      {(error || success) && (
        <div className={`fixed top-4 md:top-6 left-1/2 -translate-x-1/2 z-50 px-4 py-2 rounded-[16px] backdrop-blur-xl flex items-center gap-2 text-sm ${error ? 'gallery-toast-error' : 'gallery-toast-success'
          }`}>
          {error ? <AlertCircle size={14} /> : <Check size={14} />}
          <span>{error || success}</span>
        </div>
      )}

      {/* AI 응답 알림 (우상단) */}
      {queryMode && (
        <AIResponseNotification
          response={aiResponse}
          expanded={aiResponseExpanded}
          onToggle={toggleResponseExpanded}
          onClose={closeResponse}
        />
      )}

      {/* 메인 컨텐츠 영역 */}
      <div
        ref={scrollViewportRef}
        className="absolute inset-0 overflow-y-auto pt-14 md:pt-16 pb-28 md:pb-32"
        style={{ scrollbarGutter: 'stable' }}
      >
        {loading && items.length === 0 ? (
          <div className="flex flex-col items-center justify-center h-full gallery-empty-state">
            <Loader2 size={40} className="animate-spin mb-4 opacity-50" />
            <span className="text-sm font-light tracking-wide">{t('gallery.modal.loading')}</span>
          </div>
        ) : items.length === 0 ? (
          <div className="flex flex-col items-center justify-center h-full gallery-empty-state">
            <ImageIcon size={64} className="mb-6 opacity-20" />
            <span className="text-xl font-light tracking-wide mb-2">{t('gallery.modal.empty.title')}</span>
            <p className="text-sm opacity-60">
              {searchQuery || selectedSource !== 'all'
                ? t('gallery.modal.empty.filtered')
                : t('gallery.modal.empty.default')}
            </p>
          </div>
        ) : layoutMode === 'spiral' ? (
          <React.Suspense
            fallback={(
              <div className="flex items-center justify-center h-full gallery-empty-state">
                <Loader2 size={32} className="animate-spin opacity-50" />
              </div>
            )}
          >
            <GallerySpiralView items={spiralItems} onOpenItem={handleSpiralOpenItem} autoPlayVideos={autoPlayVideoPreview} />
          </React.Suspense>
        ) : (
          /* Masonry 그리드 */
          galleryGrid
        )}
      </div>

      {/* 플로팅 Search바 - 통합 컨트롤 (Search/쿼리/Select 모드) */}
      <div className="fixed bottom-5 md:bottom-8 left-1/2 -translate-x-1/2 w-full max-w-2xl px-3 md:px-4 z-50">
        {selectedIds.size > 0 && (
          <div className="mb-2 flex justify-center">
            <div className="gallery-bulk-toolbar flex items-center gap-2 px-2.5 py-1.5 rounded-[18px]">
              <button
                onClick={selectAll}
                className="gallery-action-button"
                title={t('gallery.modal.actions.selectAll')}
              >
                <CheckSquare size={14} />
              </button>
              <button
                onClick={handleBulkDelete}
                disabled={bulkDeleting}
                className="gallery-action-button text-red-400 hover:bg-red-500/20"
                title={t('gallery.modal.actions.deleteSelected')}
              >
                {bulkDeleting ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}
              </button>
            </div>
          </div>
        )}
        <div className="gallery-search-bar">
          <div className="gallery-search-field">
            {/* 왼쪽: 모드 표시 또는 Select 카운트 */}
            <div className="pl-3 flex shrink-0 items-center gap-2">
              {selectedIds.size > 0 && !queryMode ? (
                /* Select 모드: 카운트 배지 */
                <button
                  onClick={clearSelection}
                  className="flex items-center gap-1.5 px-2 py-1 rounded-[12px] text-ide-accent text-xs transition-colors"
                  title={t('gallery.modal.actions.clearSelection')}
                >
                  <CheckCircle2 size={12} />
                  <span>{selectedIds.size}</span>
                  <X size={10} className="opacity-60" />
                </button>
              ) : (
                /* Search/쿼리 모드: 아이콘 */
                <div className="gallery-search-icon">
                  {queryMode ? <Bot size={18} className="text-ide-accent" /> : <Search size={18} />}
                </div>
              )}
            </div>

            {/* 중앙: Search/쿼리 Input */}
            <input
              ref={searchInputRef}
              type="text"
              placeholder={
                queryMode
                  ? t('gallery.modal.search.askAiPlaceholder', { name: boundAI?.name || t('gallery.modal.ai') })
                  : selectedIds.size > 0
                    ? t('gallery.modal.search.manageSelectionPlaceholder')
                    : t('gallery.modal.search.mediaPlaceholder')
              }
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey && queryMode && boundAI && searchQuery.trim()) {
                  e.preventDefault()
                  const attachments = getSelectedItems()
                  runQuery(searchQuery, attachments)
                  setSearchQuery('')
                  // Select 상태 유지 (사용자가 수동으로 Clear할 때까지)
                }
              }}
              className="flex-1 bg-transparent border-none gallery-search-input"
            />
          </div>

          {/* 오른쪽: 컨텍스트 기반 액션 */}
          <div className="gallery-search-toolbar">
            {queryMode ? (
              <div className="gallery-search-toolbar-group">
                {selectedIds.size > 0 && (
                  <div className="flex items-center gap-1 px-2 py-1 rounded-[12px] text-ide-accent text-xs">
                    <Paperclip size={12} />
                    <span>{selectedIds.size}</span>
                  </div>
                )}
                <button
                  onClick={() => {
                    if (boundAI && searchQuery.trim()) {
                      const attachments = getSelectedItems()
                      runQuery(searchQuery, attachments)
                      setSearchQuery('')
                      // Select 상태 유지 (사용자가 수동으로 Clear할 때까지)
                    }
                  }}
                  disabled={queryLoading || !searchQuery.trim()}
                  className="gallery-send-button"
                >
                  {queryLoading ? <Loader2 size={14} className="animate-spin" /> : <Send size={14} />}
                </button>
              </div>
            ) : (
              <>
                <div className="gallery-search-toolbar-group">
                  <div className="gallery-layout-switcher" role="group" aria-label={t('gallery.modal.layout.aria')}>
                    {GALLERY_LAYOUT_OPTIONS.map((option) => {
                      const Icon = option.icon
                      const label = t(`gallery.modal.layout.${option.mode}` as TranslationKey)
                      return (
                        <button
                          key={option.mode}
                          type="button"
                          onClick={() => setLayoutMode(option.mode)}
                          className={`gallery-layout-button ${layoutMode === option.mode ? 'active' : ''}`}
                          title={label}
                          aria-label={label}
                          aria-pressed={layoutMode === option.mode}
                        >
                          <Icon size={14} />
                        </button>
                      )
                    })}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={toggleToolbarTray}
                  className={clsx('gallery-toolbar-toggle', (isToolbarTrayOpen || hasToolbarSecondaryState) && 'active')}
                  title={isToolbarTrayOpen ? t('gallery.modal.actions.hideExtraControls') : t('gallery.modal.actions.showExtraControls')}
                  aria-label={isToolbarTrayOpen ? t('gallery.modal.actions.hideExtraControls') : t('gallery.modal.actions.showExtraControls')}
                  aria-expanded={isToolbarTrayOpen}
                >
                  <ChevronDown
                    size={14}
                    className={clsx('gallery-toolbar-toggle-icon', isToolbarTrayOpen && 'rotate-180')}
                  />
                  {hasToolbarSecondaryState && (
                    <span className="gallery-toolbar-toggle-indicator" aria-hidden="true" />
                  )}
                </button>
              </>
            )}

            {/* Upload 버튼 */}
            <input
              ref={fileInputRef}
              type="file"
              accept={GALLERY_UPLOAD_ACCEPT}
              multiple
              onChange={handleFileUpload}
              className="hidden"
            />
            <button
              type="button"
              onClick={() => {
                markTransientFilePickerIntent()
                fileInputRef.current?.click()
              }}
              disabled={uploading}
              className="gallery-upload-button"
              title={t('gallery.modal.actions.uploadMedia')}
              aria-label={t('gallery.modal.actions.uploadMedia')}
            >
              {uploading ? <Loader2 size={14} className="animate-spin" /> : <Upload size={14} />}
              <span className="hidden xl:inline">{t('gallery.modal.actions.upload')}</span>
            </button>
          </div>

          {!queryMode && isToolbarTrayOpen && (
            <div className="gallery-toolbar-tray" role="group" aria-label={t('gallery.modal.toolbar.secondaryControls')}>
              <button
                type="button"
                onClick={() => setAutoPlayVideoPreview((prev) => !prev)}
                className={`gallery-filter-button ${autoPlayVideoPreview ? 'active' : ''}`}
                title={autoPlayVideoPreview ? t('gallery.modal.toolbar.autoPlayOn') : t('gallery.modal.toolbar.autoPlayOff')}
                aria-label={autoPlayVideoPreview ? t('gallery.modal.toolbar.turnOffAutoPlay') : t('gallery.modal.toolbar.turnOnAutoPlay')}
                aria-pressed={autoPlayVideoPreview}
              >
                {autoPlayVideoPreview ? <Pause size={14} /> : <Play size={14} />}
                <span className="hidden md:inline">{t('gallery.modal.toolbar.preview')}</span>
              </button>
              <button
                type="button"
                onClick={() => setShowFilters(!showFilters)}
                className={`gallery-filter-button ${hasToolbarSecondaryState ? 'active' : ''}`}
                aria-expanded={showFilters}
                title={t('gallery.modal.toolbar.filterGallery')}
                aria-label={t('gallery.modal.toolbar.filterGallery')}
              >
                <SlidersHorizontal size={14} />
                <span className="hidden md:inline">{t('gallery.modal.toolbar.filters')}</span>
                {selectedSource !== 'all' && (
                  <span className="hidden xl:inline">{sourceCatalog.get(selectedSource)?.name || getSourceInfo(selectedSource).label}</span>
                )}
              </button>
            </div>
          )}
        </div>

        {/* AI 바인딩 버튼 + Chat 버튼 */}
        <div className="flex justify-center mt-1.5 md:mt-2 gap-1.5 md:gap-2">
          <button
            onClick={() => setShowAISelector(!showAISelector)}
            className={`gallery-ai-bind-button ${boundAI ? 'active' : ''}`}
          >
            {boundAI ? (
              <>
                <AIIdentityAvatar
                  aiInstanceId={(boundAI as any).ai_instance_id}
                  profileImageUrl={(boundAI as any).profile_image_url}
                  alt={(boundAI as any).name || 'AI'}
                  size={20}
                  imageShape="rounded"
                  className="gallery-ai-bind-avatar"
                />
                <span>{(boundAI as any).name}</span>
                <ChevronDown size={12} className={showAISelector ? 'rotate-180' : ''} />
              </>
            ) : (
              <>
                <Bot size={14} />
                <span>{t('gallery.modal.actions.bindAI')}</span>
              </>
            )}
          </button>

          {/* Chat 열기 버튼 */}
          <button
            onClick={openChatMini}
            className={`gallery-ai-bind-button ${showChatMini ? 'active' : ''}`}
            title={selectedIds.size > 0 ? t('gallery.modal.actions.chatWithImages', { count: selectedIds.size }) : t('gallery.modal.actions.openChat')}
          >
            <MessageCircle size={14} />
            <span>{t('gallery.modal.actions.chat')}</span>
            {selectedIds.size > 0 && (
              <span className="ml-1 px-1.5 py-0.5 text-xs rounded-[10px] text-ide-accent">
                {selectedIds.size}
              </span>
            )}
          </button>
        </div>

        {/* AI Select기 모달 (Portal처럼 동작 - fixed positioning) */}
        <AIBindingSelector
          isOpen={showAISelector}
          selectedAI={boundAI}
          onSelect={(ai: any) => bindAI(ai)}
          onUnbind={unbindAI as () => void}
          onClose={() => setShowAISelector(false)}
        />

        {/* 필터 드롭다운 */}
        {showFilters && (
          <div className="mt-3 gallery-filter-dropdown animate-in fade-in slide-in-from-bottom-2 duration-200 space-y-3">
            {/* 스코프 필터 */}
            <div className="flex items-center gap-2 flex-wrap">
              <span className="gallery-filter-label">{t('gallery.modal.filters.scope')}</span>
              <button
                type="button"
                onClick={() => setGalleryScopeMode('my_all')}
                className={`gallery-filter-chip ${galleryScopeMode === 'my_all' ? 'active' : ''}`}
                title={t('gallery.modal.filters.myAllTitle')}
              >
                {t('gallery.modal.filters.myAll')}
              </button>
              <button
                type="button"
                onClick={() => setGalleryScopeMode('current_ai')}
                disabled={!currentAIId}
                className={`gallery-filter-chip ${galleryScopeMode === 'current_ai' ? 'active' : ''}`}
                title={currentAIId ? t('gallery.modal.filters.currentAITitle', { name: currentAIName }) : t('gallery.modal.filters.noCurrentAI')}
              >
                <Bot size={12} />
                {t('gallery.modal.filters.currentAI')}
              </button>
              <button
                type="button"
                onClick={() => setIncludeLegacyUnscoped((prev) => !prev)}
                className={`gallery-filter-chip ${includeLegacyUnscoped ? 'active' : ''}`}
                aria-pressed={includeLegacyUnscoped}
              >
                {t('gallery.modal.filters.legacyOptIn')}
              </button>
              <button
                type="button"
                onClick={() => setIncludeProfileAssets((prev) => !prev)}
                className={`gallery-filter-chip ${includeProfileAssets ? 'active' : ''}`}
                aria-pressed={includeProfileAssets}
              >
                {t('gallery.modal.filters.includeProfile')}
              </button>
            </div>

            {/* 미디어 타입 필터 */}
            <div className="flex items-center gap-2 flex-wrap">
              <span className="gallery-filter-label">{t('gallery.modal.filters.type')}</span>
              <button
                onClick={() => setSelectedMediaType('all')}
                className={`gallery-filter-chip ${selectedMediaType === 'all' ? 'active' : ''}`}
              >
                {t('gallery.modal.filters.all')}
              </button>
              <button
                onClick={() => setSelectedMediaType('image')}
                className={`gallery-filter-chip ${selectedMediaType === 'image' ? 'active' : ''}`}
              >
                <ImageIcon size={12} />
                {t('gallery.modal.filters.images')}
              </button>
              <button
                onClick={() => setSelectedMediaType('video')}
                className={`gallery-filter-chip ${selectedMediaType === 'video' ? 'active' : ''}`}
              >
                <Video size={12} />
                {t('gallery.modal.filters.videos')}
              </button>
              <button
                onClick={() => setSelectedMediaType('audio')}
                className={`gallery-filter-chip ${selectedMediaType === 'audio' ? 'active' : ''}`}
              >
                <AudioLines size={12} />
                {t('gallery.modal.filters.audio')}
              </button>
            </div>

            {/* 소스 필터 */}
            <div className="flex items-center gap-2 flex-wrap">
              <span className="gallery-filter-label">{t('gallery.modal.filters.source')}</span>
              <button
                onClick={() => { setSelectedSource('all'); setShowFilters(false) }}
                className={`gallery-filter-chip ${selectedSource === 'all' ? 'active' : ''}`}
              >
                {t('gallery.modal.filters.all')}
              </button>
              {visibleSources.map((source) => {
                const info = getSourceInfo(source.id)
                return (
                  <button
                    key={source.id}
                    onClick={() => { setSelectedSource(source.id); setShowFilters(false) }}
                    className={`gallery-filter-chip ${selectedSource === source.id ? info.colorClass : ''}`}
                  >
                    {source.name || info.label}
                  </button>
                )
              })}
            </div>
          </div>
        )}
      </div>

      {/* 상세 보기 라이트박스 */}
      {selectedItem && (
        <div
          className="fixed inset-0 z-portal overflow-y-auto overscroll-contain px-3 pb-[calc(env(safe-area-inset-bottom)+1rem)] pt-[calc(env(safe-area-inset-top)+0.75rem)] md:flex md:items-center md:justify-center md:overflow-visible md:p-8"
          onPointerDownCapture={detailOverlayDismiss.onRootPointerDownCapture}
        >
          <div
            className="absolute inset-0 gallery-backdrop"
            onPointerDown={detailOverlayDismiss.onOverlayPointerDown}
            onClick={detailOverlayDismiss.onOverlayClick}
          />

          <div
            className="relative mx-auto flex w-full max-w-5xl flex-col gap-4 md:max-h-full md:flex-row md:gap-6"
            onClick={(e) => e.stopPropagation()}
          >
            {/* 미디어 (이미지/비디오/오디오) */}
            <div className="flex flex-1 items-center justify-center">
              {selectedItem.media_type === 'video' ? (
                <video
                  src={selectedItem.url}
                  controls
                  autoPlay
                  className="max-w-full max-h-[58svh] object-contain rounded-[12px] md:max-h-[75vh] md:rounded-[16px]"
                />
              ) : selectedItem.media_type === 'audio' ? (
                <div className="w-full max-w-3xl rounded-[28px] overflow-hidden bg-black/70 border border-white/10 backdrop-blur-xl">
                  <div className="relative">
                    <img
                      src={selectedItem.thumbnail_url || selectedItem.url}
                      alt={selectedItem.title || t('gallery.modal.audio.waveformAlt')}
                      className="w-full max-h-[36svh] object-cover md:max-h-[46vh]"
                    />
                    <div className="absolute inset-0 bg-gradient-to-t from-black/80 via-black/15 to-transparent pointer-events-none" />
                    <div className="absolute bottom-4 left-4 inline-flex items-center gap-2 rounded-[16px] bg-black/55 px-3 py-1.5 text-white backdrop-blur-md">
                      <AudioLines size={16} className="text-cyan-200" />
                      <span className="text-xs font-medium tracking-[0.12em] uppercase">{t('gallery.modal.audio.waveformPreview')}</span>
                    </div>
                  </div>
                  <div className="p-5 md:p-6 flex flex-col gap-4">
                    <div className="flex items-center gap-3 text-white/90">
                      <div className="w-11 h-11 rounded-[16px] bg-white/10 flex items-center justify-center border border-white/10">
                        <AudioLines size={18} className="text-cyan-200" />
                      </div>
                      <div className="min-w-0">
                        <div className="text-sm uppercase tracking-[0.18em] text-white/50">{t('gallery.modal.audio.asset')}</div>
                        <div className="text-lg font-medium truncate">{selectedItem.title || t('gallery.modal.audio.untitled')}</div>
                      </div>
                    </div>
                    <audio
                      src={selectedItem.url}
                      controls
                      autoPlay
                      className="w-full"
                    />
                  </div>
                </div>
              ) : (
                <div className="relative group/image">
                  <img
                    src={selectedItem.url}
                    alt={selectedItem.title || galleryItemAlt}
                    className="max-w-full max-h-[58svh] object-contain rounded-[12px] md:max-h-[75vh] md:rounded-[16px] cursor-zoom-in"
                    decoding="async"
                    onClick={() => setFullscreenMode(true)}
                  />
                  {/* 호버 시 나타나는 액션 버튼들 */}
                  <div className="absolute top-3 right-3 flex items-center gap-2 opacity-0 group-hover/image:opacity-100 transition-opacity duration-200">
                    {/* Edit 버튼 */}
                    <button
                      className={clsx(
                        "w-9 h-9 flex items-center justify-center rounded-[14px] transition-all",
                        boundAI
                          ? "bg-black/60 text-white hover:bg-black/80 hover:scale-110"
                          : "bg-black/40 text-white/40 cursor-not-allowed"
                      )}
                      title={boundAI ? t('gallery.modal.actions.editImage') : t('gallery.modal.actions.bindAIFirst')}
                      disabled={!boundAI}
                      onClick={(e) => {
                        e.stopPropagation()
                        if (!boundAI) return
                        setEditMode(true)
                      }}
                    >
                      <Pencil size={16} />
                    </button>
                    {/* 확대 버튼 */}
                    <button
                      className="w-9 h-9 flex items-center justify-center rounded-[14px] bg-black/60 text-white hover:bg-black/80 hover:scale-110 transition-all"
                      title={t('gallery.modal.actions.viewFullscreen')}
                      onClick={(e) => { e.stopPropagation(); setFullscreenMode(true) }}
                    >
                      <Maximize2 size={16} />
                    </button>
                  </div>
                </div>
              )}
            </div>

            {/* 사이드 패널 - 메타데이터 */}
            <div className="gallery-detail-panel">
              {(() => {
                const info = getSourceInfo(selectedItem.source)
                const isVideo = selectedItem.media_type === 'video'
                const isAudio = selectedItem.media_type === 'audio'
                return (
                  <div className="gallery-detail-panel-header">
                    <span className={`gallery-detail-source-badge ${info.colorClass}`}>
                      {isVideo ? <Video size={12} /> : isAudio ? <AudioLines size={12} /> : <Sparkles size={12} />}
                      {info.label}
                    </span>
                    <button
                      type="button"
                      onClick={() => setSelectedItem(null)}
                      className="gallery-detail-close-button"
                      aria-label={t('gallery.modal.actions.closeDetails')}
                    >
                      <X size={18} />
                    </button>
                  </div>
                )
              })()}

              <div className="gallery-detail-heading">
                <p className="gallery-detail-kicker">{t('gallery.modal.detail.assetDetails')}</p>
                <h3 className="gallery-detail-title">{formatDetailTitle(selectedItem)}</h3>
              </div>

              <div className="gallery-detail-primary-actions">
                <button
                  type="button"
                  onClick={() => void handleDownloadItem(selectedItem)}
                  className="gallery-detail-action-primary"
                >
                  <span className="gallery-detail-action-icon">
                    <Download size={18} />
                  </span>
                  <span className="gallery-detail-action-copy">
                    <span className="gallery-detail-action-label">{t('gallery.modal.actions.download')}</span>
                    <span className="gallery-detail-action-subtitle">{t('gallery.modal.actions.downloadSubtitle')}</span>
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => handleOpenInViewportPreview(selectedItem)}
                  className="gallery-detail-action-secondary"
                >
                  <span className="gallery-detail-action-icon">
                    <PanelsTopLeft size={17} />
                  </span>
                  <span className="gallery-detail-action-copy">
                    <span className="gallery-detail-action-label">{t('gallery.modal.actions.previewInViewport')}</span>
                    <span className="gallery-detail-action-subtitle">{t('gallery.modal.actions.previewInViewportSubtitle')}</span>
                  </span>
                </button>
              </div>

              {/* 프롬프트 */}
              {selectedItem.prompt && (
                <div className="gallery-detail-section">
                  <h4 className="gallery-detail-label">{t('gallery.modal.detail.prompt')}</h4>
                  <p className="gallery-detail-text">
                    {selectedItem.prompt}
                  </p>
                </div>
              )}

              {/* 메타 Info */}
              <div className="gallery-detail-meta-list">
                <div className="gallery-meta-item">
                  <Calendar size={14} />
                  <span>
                    {new Date(selectedItem.created_at).toLocaleDateString(locale === 'ko' ? 'ko-KR' : 'en-US', {
                      year: 'numeric',
                      month: 'long',
                      day: 'numeric',
                      hour: '2-digit',
                      minute: '2-digit',
                    })}
                  </span>
                </div>

                {selectedItem.model && (
                  <div className="gallery-meta-item">
                    <Sparkles size={14} />
                    <span>{selectedItem.model}</span>
                  </div>
                )}

                {selectedItem.tags?.length > 0 && (
                  <div className="gallery-meta-item">
                    <Tag size={14} />
                    <span>{selectedItem.tags.join(', ')}</span>
                  </div>
                )}
              </div>

              {/* 액션 버튼 */}
              <div className="gallery-detail-secondary-actions">
                <button
                  type="button"
                  onClick={() => handleCopyUrl(selectedItem.id, selectedItem.media_type)}
                  className="gallery-detail-action"
                >
                  <Copy size={14} />
                  {t('gallery.modal.actions.copyUrl')}
                </button>
                <a
                  href={selectedItem.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="gallery-detail-action"
                >
                  <ExternalLink size={14} />
                  {t('gallery.modal.actions.openOriginal')}
                </a>
              </div>

              <div className="gallery-actions-divider">
                <button
                  type="button"
                  onClick={() => handleDelete(selectedItem.id, selectedItem.media_type)}
                  disabled={deleting === selectedItem.id}
                  className="gallery-detail-action-delete"
                >
                  {deleting === selectedItem.id ? (
                    <Loader2 size={14} className="animate-spin" />
                  ) : (
                    <Trash2 size={14} />
                  )}
                  {t('common.delete')}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Fullscreen 보기 */}
      {fullscreenMode && selectedItem && (
        <div
          className="fixed inset-0 z-portal bg-black flex items-center justify-center cursor-zoom-out"
          onPointerDownCapture={fullscreenOverlayDismiss.onRootPointerDownCapture}
          onPointerDown={fullscreenOverlayDismiss.onOverlayPointerDown}
          onClick={fullscreenOverlayDismiss.onOverlayClick}
        >
          <img
            src={selectedItem.url}
            alt={selectedItem.title || galleryItemAlt}
            className="max-w-full max-h-full object-contain"
            onClick={(e) => e.stopPropagation()}
          />

          {/* 이전 버튼 */}
          {currentImageIndex > 0 && (
            <button
              onClick={(e) => { e.stopPropagation(); goToPrevious() }}
              className="absolute left-4 top-1/2 -translate-y-1/2 w-10 h-10 flex items-center justify-center rounded-[18px] bg-white/10 text-white hover:bg-white/20 transition-colors"
              title={t('gallery.modal.actions.previous')}
            >
              <ChevronLeft size={24} />
            </button>
          )}

          {/* 다음 버튼 */}
          {currentImageIndex < imageItems.length - 1 && (
            <button
              onClick={(e) => { e.stopPropagation(); goToNext() }}
              className="absolute right-4 top-1/2 -translate-y-1/2 w-10 h-10 flex items-center justify-center rounded-[18px] bg-white/10 text-white hover:bg-white/20 transition-colors"
              title={t('gallery.modal.actions.next')}
            >
              <ChevronRight size={24} />
            </button>
          )}

          {/* 카운터 */}
          {imageItems.length > 1 && (
            <div className="absolute bottom-6 left-1/2 -translate-x-1/2 px-3 py-1.5 rounded-[16px] bg-white/10 text-white text-sm">
              {currentImageIndex + 1} / {imageItems.length}
            </div>
          )}

          {/* Close 버튼 */}
          <button
            onClick={() => setFullscreenMode(false)}
            className="absolute top-6 right-6 w-10 h-10 flex items-center justify-center rounded-[18px] bg-white/10 text-white hover:bg-white/20 transition-colors"
            title={t('gallery.modal.actions.close')}
          >
            <Minimize2 size={20} />
          </button>
        </div>
      )}

      {/* 이미지 Edit 모달 */}
      {editMode && selectedItem && selectedItem.media_type !== 'video' && (
        <Suspense fallback={<GallerySecondaryFallback />}>
          <ImageEditModal
            imageUrl={selectedItem.url}
            imageId={selectedItem.id}
            boundAI={boundAI as any}
            runQuery={runQuery as any}
            lockToInpaintBoundAI
            onClose={() => setEditMode(false)}
            onSave={() => {
              // Edit된 이미지를 갤러리에 Add
              loadItems()
              setEditMode(false)
              setSuccess(t('gallery.modal.messages.imageEditedSaved'))
              setTimeout(() => setSuccess(null), 3000)
            }}
            onSendToChat={(attachment) => {
              // Edit 이미지를 ChatMini로 전달
              setChatAttachments([attachment])
              setShowChatMini(true)
              setEditMode(false)
            }}
          />
        </Suspense>
      )}

      {/* ChatMini 플로팅 창 */}
      {showChatMini && (
        <Suspense fallback={<GallerySecondaryFallback />}>
          {(() => {
            const masonryColumnCount = getGalleryMasonryColumnCountFromWidth(
              masonryViewportWidth,
              visibleMasonryItems.length,
            )
            const isMobileChatMiniViewport = masonryColumnCount <= 2
            return isMobileChatMiniViewport ? (
              <div className="fixed inset-0 z-portal">
                <ChatMini
                  onClose={() => setShowChatMini(false)}
                  onAIChange={handleChatMiniAIChange}
                  externalAttachments={chatAttachments}
                  initialAI={boundAI as any}
                  embedded
                  mobileFullscreen
                  enableMobileViewportWorkspace
                />
              </div>
            ) : (
              <div className="fixed bottom-8 right-8 z-portal">
                <ChatMini
                  onClose={() => setShowChatMini(false)}
                  onAIChange={handleChatMiniAIChange}
                  externalAttachments={chatAttachments}
                  initialAI={boundAI as any}
                />
              </div>
            )
          })()}
        </Suspense>
      )}

      {/* Delete confirmation modal */}
      <ConfirmModal {...confirmModalProps} />
    </div>
  )
}

export default GalleryModal
