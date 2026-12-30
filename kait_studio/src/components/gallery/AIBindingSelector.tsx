import { useState, useEffect, useCallback, useMemo, memo, useRef, type MouseEvent } from 'react'
import clsx from 'clsx'
import { Bot, Check, Loader2, X, Unlink, Star, Image as ImageIcon, GripVertical } from 'lucide-react'
import { useShallow } from 'zustand/react/shallow'
import useStore from '../../stores/useStore'
import { loadAIInstancesCached } from '../../resources/aiCatalogResource'
import { AIIdentityAvatar } from '../ui/AIIdentityAvatar'
import {
  AI_INSTANCE_FAVORITES_UPDATED_EVENT,
  hydrateFavoriteAIInstanceIdsFromRuntime,
  readFavoriteAIInstanceIds,
  toggleFavoriteAIInstanceId,
} from '../../utils/aiInstanceFavorites'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'
import { useTranslation } from '../../locales'

/**
 * AIBindingSelector - Gallery AI Select 모달
 *
 * kait_studio 패턴 준수:
 * - SidebarItem profile-card 스타일 참조
 * - CSS 변수 기반 테마 (tokens.css)
 * - useMemo/useCallback/memo 최적화
 * - Store useShallow 비교
 */

/** Cognitive pipeline node */
interface PipelineNode {
  type?: string
  tool_name?: string
  allowed_tools?: string[]
}

/** Cognitive pipeline */
interface CognitivePipeline {
  nodes?: Record<string, PipelineNode>
}

/** AI Instance */
interface AIInstance {
  ai_instance_id: string
  name?: string
  description?: string
  profile_image_url?: string
  cognitive_pipeline?: CognitivePipeline
}

/** AI Instance with image generation flag */
interface AIInstanceWithCapability extends AIInstance {
  hasImageGeneration: boolean
}

/** Position coordinates */
interface Position {
  x: number
  y: number
}

/** Drag start reference */
interface DragStartRef {
  x: number
  y: number
  offsetX: number
  offsetY: number
}

/** Store state slice */
interface StoreState {
  aiInstances: AIInstance[]
}

/** AIBindingSelector props */
export interface AIBindingSelectorProps {
  isOpen: boolean
  selectedAI: AIInstance | null
  onSelect: (ai: AIInstance) => void
  onUnbind?: () => void
  onClose?: () => void
}

/** AICard props */
interface AICardProps {
  ai: AIInstanceWithCapability
  isSelected: boolean
  isFavorite: boolean
  onSelect: (ai: AIInstanceWithCapability) => void
  onToggleFavorite: (aiId: string, e: MouseEvent) => void
}

const BUILTIN_IMAGE_TOOLS = new Set([
  'gemini_imagen',
  'dalle_generate_image',
  'gpt_image',
  'stability_generate_image',
  'midjourney_generate',
  'openai_native_image_generation',
])

function isFluxImageTool(toolName?: string): boolean {
  return typeof toolName === 'string' && toolName.startsWith('bfl_flux2_') && toolName.endsWith('_image')
}

function isKlingImageTool(toolName?: string): boolean {
  return typeof toolName === 'string' && toolName.startsWith('kling_') && toolName.endsWith('_image')
}

function AIBindingSelector({ isOpen, selectedAI, onSelect, onUnbind, onClose }: AIBindingSelectorProps) {
  const { t } = useTranslation()
  // Store에서 aiInstances 가져오기 (이미 로드된 경우 재사용)
  const { aiInstances: storeAiInstances } = useStore(
    useShallow((state) => ({ aiInstances: (state as any).aiInstances }))
  )

  const [localAiInstances, setLocalAiInstances] = useState<AIInstance[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [favoriteIds, setFavoriteIds] = useState<Set<string>>(() => readFavoriteAIInstanceIds({ allowLegacyFallback: true }))

  // 드래그 상태
  const [isDragging, setIsDragging] = useState(false)
  const [dragOffset, setDragOffset] = useState<Position>({ x: 0, y: 0 })
  const dragStartRef = useRef<DragStartRef>({ x: 0, y: 0, offsetX: 0, offsetY: 0 })
  const overlayDismiss = useOverlayDismissGuard(onClose)

  // AI Instances - Store 우선, 없으면 로컬 로드
  const aiInstances = useMemo(() => {
    if (storeAiInstances?.length > 0) {
      return storeAiInstances
    }
    return localAiInstances
  }, [storeAiInstances, localAiInstances])

  // 이미지 Create 가능 여부 체크 (memoized)
  const checkImageGenerationCapability = useCallback((ai: AIInstance): boolean => {
    const pipeline = ai.cognitive_pipeline
    if (!pipeline?.nodes) return false

    const nodes = Object.values(pipeline.nodes)
    for (const node of nodes) {
      if (node.type === 'tool' && node.tool_name) {
        if (BUILTIN_IMAGE_TOOLS.has(node.tool_name) || isFluxImageTool(node.tool_name) || isKlingImageTool(node.tool_name)) {
          return true
        }
      }
      if (
        node.type === 'processor' &&
        node.allowed_tools?.some((t) => BUILTIN_IMAGE_TOOLS.has(t) || isFluxImageTool(t) || isKlingImageTool(t))
      ) {
        return true
      }
    }
    return false
  }, [])

  // 정렬된 AI 목록 (memoized) - 즐겨찾기 우선, 이름순
  const sortedInstances = useMemo((): AIInstanceWithCapability[] => {
    return [...aiInstances]
      .map((ai) => ({
        ...ai,
        hasImageGeneration: checkImageGenerationCapability(ai),
      }))
      .sort((a, b) => {
        const aFav = favoriteIds.has(a.ai_instance_id)
        const bFav = favoriteIds.has(b.ai_instance_id)
        if (aFav && !bFav) return -1
        if (!aFav && bFav) return 1
        return (a.name || '').localeCompare(b.name || '')
      })
  }, [aiInstances, favoriteIds, checkImageGenerationCapability])

  // 데이터 로드
  useEffect(() => {
    if (!isOpen) return

    // Store에 이미 있으면 스킵
    if (storeAiInstances?.length > 0) {
      setLoading(false)
      return
    }

    // 없으면 API call
    const loadData = async () => {
      try {
        setLoading(true)
        setError(null)
        const instances = await loadAIInstancesCached()
        setLocalAiInstances(Array.isArray(instances) ? instances as AIInstance[] : [])
      } catch (err) {
        console.error('Failed to load AI instances:', err)
        setError(t('gallery.aiBinding.errors.loadFailed'))
      } finally {
        setLoading(false)
      }
    }

    loadData()
  }, [isOpen, storeAiInstances, t])

  // 모달 열릴 때 드래그 오프셋 Reset
  useEffect(() => {
    if (isOpen) {
      setDragOffset({ x: 0, y: 0 })
    }
  }, [isOpen])

  // ESC 키로 Close
  useEffect(() => {
    if (!isOpen) return
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose?.()
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [isOpen, onClose])

  // 드래그 핸들러
  const handleMouseDown = useCallback((e: MouseEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest('button')) return
    e.preventDefault()
    setIsDragging(true)
    dragStartRef.current = {
      x: e.clientX,
      y: e.clientY,
      offsetX: dragOffset.x,
      offsetY: dragOffset.y,
    }
  }, [dragOffset])

  useEffect(() => {
    if (!isDragging) return

    const handleMouseMove = (e: globalThis.MouseEvent) => {
      setDragOffset({
        x: dragStartRef.current.offsetX + (e.clientX - dragStartRef.current.x),
        y: dragStartRef.current.offsetY + (e.clientY - dragStartRef.current.y),
      })
    }

    const handleMouseUp = () => setIsDragging(false)

    window.addEventListener('mousemove', handleMouseMove)
    window.addEventListener('mouseup', handleMouseUp)
    return () => {
      window.removeEventListener('mousemove', handleMouseMove)
      window.removeEventListener('mouseup', handleMouseUp)
    }
  }, [isDragging])

  useEffect(() => {
    if (!isOpen || aiInstances.length === 0) return

    let cancelled = false
    const handleFavoritesUpdated = (event: Event) => {
      const detail = (event as CustomEvent<{ ids?: string[] }>).detail
      setFavoriteIds(new Set(Array.isArray(detail?.ids) ? detail.ids : []))
    }

    void hydrateFavoriteAIInstanceIdsFromRuntime(aiInstances).then((ids) => {
      if (cancelled) return
      setFavoriteIds(new Set(ids))
    })

    window.addEventListener(AI_INSTANCE_FAVORITES_UPDATED_EVENT, handleFavoritesUpdated as EventListener)
    return () => {
      cancelled = true
      window.removeEventListener(AI_INSTANCE_FAVORITES_UPDATED_EVENT, handleFavoritesUpdated as EventListener)
    }
  }, [aiInstances, isOpen])

  // 즐겨찾기 토글 (memoized)
  const toggleFavorite = useCallback(async (aiId: string, e: MouseEvent) => {
    e.stopPropagation()
    const nextIsFavorite = await toggleFavoriteAIInstanceId(aiId)
    setFavoriteIds((prev) => {
      const next = new Set(prev)
      if (nextIsFavorite) {
        next.add(aiId)
      } else {
        next.delete(aiId)
      }
      return next
    })
  }, [])

  // AI Select (memoized)
  const handleSelect = useCallback((ai: AIInstance) => {
    onSelect(ai)
    onClose?.()
  }, [onSelect, onClose])

  // 바인딩 Clear (memoized)
  const handleUnbind = useCallback(() => {
    onUnbind?.()
    onClose?.()
  }, [onUnbind, onClose])

  if (!isOpen) return null

  return (
    <div
      className="fixed inset-0 z-[100] pointer-events-none"
      onPointerDownCapture={overlayDismiss.onRootPointerDownCapture}
    >
      {/* 백드롭 */}
      <div
        className="absolute inset-x-0 top-0 bottom-[140px] bg-[color:color-mix(in_oklab,var(--surface-scrim)_56%,transparent)] pointer-events-auto"
        onPointerDown={overlayDismiss.onOverlayPointerDown}
        onClick={overlayDismiss.onOverlayClick}
      />

      {/* 모달 - Search바 위쪽에 위치하도록 bottom 조정 */}
      <div
        className={`
          pointer-events-auto absolute w-80 max-h-[60vh]
          flex flex-col overflow-hidden rounded-xl
          gallery-ai-selector-modal
          ${isDragging ? 'cursor-grabbing select-none' : ''}
        `}
        style={{
          bottom: `calc(140px - ${dragOffset.y}px)`,
          left: `calc(50% + ${dragOffset.x}px)`,
          transform: 'translateX(-50%)',
        }}
      >
        {/* 헤더 - 드래그 핸들 */}
        <div
          onMouseDown={handleMouseDown}
          className={`
            flex-shrink-0 px-4 py-3 flex items-center justify-between
            gallery-ai-selector-header
            ${isDragging ? 'cursor-grabbing' : 'cursor-grab'}
          `}
        >
          <div className="flex items-center gap-2">
            <GripVertical size={14} className="text-ide-muted" />
            <Bot size={18} className="text-category-ai" />
            <span className="font-medium text-ide-text">{t('gallery.aiBinding.title')}</span>
          </div>
          <button
            onClick={onClose}
            className="p-1.5 rounded-lg hover:bg-ide-hover text-ide-muted hover:text-ide-text transition-colors"
          >
            <X size={16} />
          </button>
        </div>

        {/* 목록 */}
        <div className="flex-1 overflow-y-auto p-2 gallery-ai-selector-body">
          {loading ? (
            <div className="flex items-center justify-center py-12 text-ide-muted">
              <Loader2 size={24} className="animate-spin" />
            </div>
          ) : error ? (
            <div className="text-center py-8 text-red-400 text-sm">{error}</div>
          ) : aiInstances.length === 0 ? (
            <div className="text-center py-8 text-ide-muted text-sm">
              <Bot size={32} className="mx-auto mb-2 opacity-30" />
              {t('gallery.aiBinding.empty')}
            </div>
          ) : (
            <div className="space-y-1">
              {/* 바인딩 Clear 버튼 */}
              {selectedAI && (
                <button
                  onClick={handleUnbind}
                  className="w-full flex items-center gap-3 px-3 py-2.5 rounded-lg
                             text-red-400 hover:bg-red-500/10 border border-red-500/20
                             transition-colors text-left"
                >
                  <Unlink size={16} />
                  <span className="text-sm font-medium">{t('gallery.aiBinding.unbindCurrent')}</span>
                </button>
              )}

              {/* AI 목록 - SidebarItem profile-card 스타일 */}
              {sortedInstances.map((ai) => (
                <AICard
                  key={ai.ai_instance_id}
                  ai={ai}
                  isSelected={selectedAI?.ai_instance_id === ai.ai_instance_id}
                  isFavorite={favoriteIds.has(ai.ai_instance_id)}
                  onSelect={handleSelect}
                  onToggleFavorite={toggleFavorite}
                />
              ))}
            </div>
          )}
        </div>

        {/* 푸터 */}
        <div className="flex-shrink-0 px-4 py-2 gallery-ai-selector-footer">
          <p className="text-2xs text-ide-muted text-center">
            <ImageIcon size={10} className="inline mr-1" />
            {t('gallery.aiBinding.canGenerateImages')}
          </p>
        </div>
      </div>
    </div>
  )
}

/**
 * AICard - 개별 AI 카드 (SidebarItem profile-card 스타일)
 */
const AICard = memo(function AICard({ ai, isSelected, isFavorite, onSelect, onToggleFavorite }: AICardProps) {
  return (
    <div
      onClick={() => onSelect(ai)}
      className={`
        group overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-xs flex items-center gap-3 p-2.5 rounded-lg cursor-pointer transition-all
        gallery-ai-card
        ${isSelected ? 'gallery-ai-card-selected' : ''}
      `}
    >
      {/* 아바타 - SidebarItem 패턴 */}
      <div className={clsx(
        'relative flex h-9 w-9 flex-shrink-0 items-center justify-center overflow-visible rounded-lg',
        isSelected ? 'bg-ide-accent/20' : 'bg-ide-sidebar'
      )}>
        <AIIdentityAvatar
          aiInstanceId={ai.ai_instance_id}
          profileImageUrl={ai.profile_image_url}
          alt={ai.name || 'AI'}
          size={36}
          imageShape="rounded"
        />
      </div>

      {/* Info */}
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-1.5">
          <span className={`
            text-sm font-medium truncate
            ${isSelected ? 'text-ide-accent' : 'text-ide-text'}
          `}>
            {ai.name}
          </span>
          {ai.hasImageGeneration && (
            <span className="flex items-center px-1.5 py-0.5 rounded-full
                           bg-amber-500/15 text-amber-400 text-2xs">
              <ImageIcon size={10} />
            </span>
          )}
        </div>
        {ai.description && (
          <p className="text-2xs text-ide-muted truncate mt-0.5">{ai.description}</p>
        )}
      </div>

      {/* 액션 */}
      <div className={clsx('overlay-rail overlay-rail--end items-center gap-1', (isSelected || isFavorite) ? 'overlay-reveal--visible' : 'overlay-reveal')}>
        <button
          onClick={(e) => onToggleFavorite(ai.ai_instance_id, e)}
          className={`p-1 rounded transition-colors ${isFavorite ? 'text-amber-400' : 'text-ide-muted hover:text-amber-400'}`}
        >
          <Star size={14} className={isFavorite ? 'fill-current' : ''} />
        </button>
        {isSelected && <Check size={16} className="text-ide-accent" />}
      </div>
    </div>
  )
})

export default memo(AIBindingSelector)
