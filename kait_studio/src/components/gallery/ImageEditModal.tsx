/**
 * Generative Studio - Immersive Image Editing Experience
 *
 * A full-screen creative workspace for AI-powered image editing.
 * Features: Centered canvas, floating tool island, seamless evolution, quantum brush.
 *
 * Design Principles:
 * - Immersive: Full viewport canvas with nebula-drift background
 * - Seamless: In-place generation without closing modal
 * - Tactile: iOS-style floating tool palette
 * - Performant: 60fps brush engine with GPU acceleration
 */

import { useState, useRef, useEffect, useCallback, memo, type MouseEvent, type TouchEvent } from 'react'
import {
  X,
  Pencil,
  Eraser,
  RotateCcw,
  Loader2,
  Sparkles,
  Wand2,
  Trash2,
  ImagePlus,
  Bot,
  Lock,
  Zap,
  SplitSquareHorizontal,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
} from 'lucide-react'
import clsx from 'clsx'
import apiClient from '../../api/client'
import { SyncTarget, useSyncSubscription } from '../../hooks/useSyncFocus'
import { dataUrlToBlob, requestImageEdit } from './services/galleryApi'
import { resolveGalleryUploadAssetUrl } from '../../utils/galleryUploadUrl'
import { useTranslation, type TranslationKey } from '../../locales'

// ============================================
// Types
// ============================================

type OperationType = 'inpaint' | 'remove_obj' | 'remove_bg'
type ExecutionModeType = 'bound_ai' | 'direct_api'
type ProviderType = 'stability' | 'openai_dalle' | 'google_imagen'
type ToolType = 'brush' | 'eraser'
type GenerationPhase = 'idle' | 'scanning' | 'generating' | 'morphing' | 'complete'

interface Size {
  width: number
  height: number
}

interface CursorPosition {
  x: number
  y: number
  visible: boolean
}

interface AIInstance {
  ai_instance_id: string
  name: string
}

interface Attachment {
  filename: string
  content_base64: string
  mime: string
  type?: string
  mime_type?: string
}

export interface ImageEditModalProps {
  imageUrl: string
  imageId?: string
  onClose: () => void
  onSave?: (imageRef: string) => void
  onSendToChat?: (attachment: Attachment, prompt: string | null) => void
  boundAI?: AIInstance | null
  runQuery?: (prompt: string, attachments?: Attachment[]) => Promise<void>
  lockToInpaintBoundAI?: boolean
  uploadMode?: 'gallery' | 'identity'
  uploadTags?: string
}

// ============================================
// Constants
// ============================================

const OPERATIONS = [
  { id: 'inpaint' as const, labelKey: 'gallery.imageEdit.operations.inpaint.label' as TranslationKey, icon: Wand2, descriptionKey: 'gallery.imageEdit.operations.inpaint.description' as TranslationKey },
  { id: 'remove_obj' as const, labelKey: 'gallery.imageEdit.operations.removeObj.label' as TranslationKey, icon: Trash2, descriptionKey: 'gallery.imageEdit.operations.removeObj.description' as TranslationKey },
  { id: 'remove_bg' as const, labelKey: 'gallery.imageEdit.operations.removeBg.label' as TranslationKey, icon: ImagePlus, descriptionKey: 'gallery.imageEdit.operations.removeBg.description' as TranslationKey },
]

const PROVIDERS = [
  { id: 'stability' as const, label: 'Stability AI', status: 'active' as const },
  { id: 'google_imagen' as const, label: 'Google Imagen', status: 'active' as const },
]

// ============================================
// Sub-Components
// ============================================

/** Neural Scan Animation - Scanning effect during generation */
const NeuralScanOverlay = memo(function NeuralScanOverlay({ phase }: { phase: GenerationPhase }) {
  const { t } = useTranslation()
  if (phase !== 'scanning' && phase !== 'generating') return null

  return (
    <div className="absolute inset-0 pointer-events-none overflow-hidden rounded-2xl">
      {/* Scanning line effect */}
      <div
        className="absolute left-0 right-0 h-1 bg-gradient-to-r from-transparent to-transparent"
        style={{
          animation: 'neuralScan 1.5s ease-in-out infinite',
          boxShadow: '0 0 20px var(--accent-primary), 0 0 40px var(--accent-primary)',
        }}
      />
      {/* Grid overlay */}
      <div
        className="absolute inset-0 opacity-20"
        style={{
          backgroundImage: `
            linear-gradient(to right, oklch(from var(--accent-primary) l c h / 0.1) 1px, transparent 1px),
            linear-gradient(to bottom, oklch(from var(--accent-primary) l c h / 0.1) 1px, transparent 1px)
          `,
          backgroundSize: '40px 40px',
          animation: 'gridPulse 2s ease-in-out infinite',
        }}
      />
      {/* Status text */}
      <div className="absolute bottom-6 left-1/2 -translate-x-1/2 flex items-center gap-3 px-6 py-3 rounded-full bg-black/60 backdrop-blur-md border border-white/10">
        <Loader2 size={18} className="animate-spin" />
        <span className="text-sm font-medium text-white">
          {phase === 'scanning' ? t('gallery.imageEdit.status.neuralScan') : t('gallery.imageEdit.status.generating')}
        </span>
      </div>
    </div>
  )
})

/** Comparison Slider - Before/After view */
const ComparisonSlider = memo(function ComparisonSlider({
  originalUrl,
  resultUrl,
  onClose,
}: {
  originalUrl: string
  resultUrl: string
  onClose: () => void
}) {
  const { t } = useTranslation()
  const [position, setPosition] = useState(50)
  const containerRef = useRef<HTMLDivElement>(null)

  const handleMove = useCallback((e: MouseEvent | TouchEvent) => {
    if (!containerRef.current) return
    const rect = containerRef.current.getBoundingClientRect()
    const clientX = 'touches' in e ? e.touches[0].clientX : e.clientX
    const newPos = ((clientX - rect.left) / rect.width) * 100
    setPosition(Math.max(0, Math.min(100, newPos)))
  }, [])

  return (
    <div className="absolute inset-0 z-20">
      <div
        ref={containerRef}
        className="relative w-full h-full cursor-ew-resize"
        onMouseMove={handleMove}
        onTouchMove={handleMove}
      >
        {/* Original (left) */}
        <div className="absolute inset-0 overflow-hidden">
          <img src={originalUrl} alt={t('gallery.imageEdit.comparison.originalAlt')} className="w-full h-full object-contain" />
          <div className="absolute top-4 left-4 px-3 py-1.5 rounded-full bg-black/60 text-xs text-white/80">
            {t('gallery.imageEdit.comparison.before')}
          </div>
        </div>
        {/* Result (right) */}
        <div
          className="absolute inset-0 overflow-hidden"
          style={{ clipPath: `inset(0 0 0 ${position}%)` }}
        >
          <img src={resultUrl} alt={t('gallery.imageEdit.comparison.resultAlt')} className="w-full h-full object-contain" />
          <div className="absolute top-4 right-4 px-3 py-1.5 rounded-full text-xs text-white">
            {t('gallery.imageEdit.comparison.after')}
          </div>
        </div>
        {/* Divider */}
        <div
          className="absolute top-0 bottom-0 w-1 bg-white"
          style={{ left: `${position}%`, transform: 'translateX(-50%)' }}
        >
          <div className="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 w-10 h-10 rounded-full bg-white flex items-center justify-center">
            <SplitSquareHorizontal size={18} className="text-gray-800" />
          </div>
        </div>
      </div>
      {/* Close comparison */}
      <button
        onClick={onClose}
        className="absolute bottom-6 left-1/2 -translate-x-1/2 px-6 py-3 rounded-full text-white font-medium hover:opacity-90 transition-opacity"
      >
        {t('gallery.imageEdit.actions.continueEditing')}
      </button>
    </div>
  )
})

/** Floating Tool Island - iOS-style tool palette */
const FloatingToolIsland = memo(function FloatingToolIsland({
  tool,
  setTool,
  brushSize,
  setBrushSize,
  hasMask,
  onClear,
}: {
  tool: ToolType
  setTool: (t: ToolType) => void
  brushSize: number
  setBrushSize: (s: number) => void
  hasMask: boolean
  onClear: () => void
}) {
  const { t } = useTranslation()
  return (
    <div className="absolute left-6 top-1/2 -translate-y-1/2 z-10">
      <div className="floating-island p-2 space-y-2">
        {/* Tool buttons */}
        <button
          onClick={() => setTool('brush')}
          className={clsx(
            'w-12 h-12 rounded-xl flex items-center justify-center transition-all',
            tool === 'brush'
              ? 'text-white'
              : 'bg-white/10 text-white/70 hover:bg-white/20'
          )}
          title={t('gallery.imageEdit.tools.brush')}
        >
          <Pencil size={20} />
        </button>
        <button
          onClick={() => setTool('eraser')}
          className={clsx(
            'w-12 h-12 rounded-xl flex items-center justify-center transition-all',
            tool === 'eraser'
              ? 'text-white'
              : 'bg-white/10 text-white/70 hover:bg-white/20'
          )}
          title={t('gallery.imageEdit.tools.eraser')}
        >
          <Eraser size={20} />
        </button>

        {/* Divider */}
        <div className="h-px bg-white/10 mx-2" />

        {/* Brush size */}
        <div className="px-2 py-2 space-y-2">
          <div className="text-2xs text-white/50 text-center">{brushSize}px</div>
          <input
            type="range"
            min="5"
            max="100"
            value={brushSize}
            onChange={(e) => setBrushSize(Number(e.target.value))}
            className="w-full h-24 appearance-none cursor-pointer"
            style={{
              writingMode: 'vertical-lr',
              direction: 'rtl',
              background: 'transparent',
            }}
          />
        </div>

        {/* Divider */}
        <div className="h-px bg-white/10 mx-2" />

        {/* Clear */}
        <button
          onClick={onClear}
          disabled={!hasMask}
          className="w-12 h-12 rounded-xl flex items-center justify-center bg-white/10 text-white/70 hover:bg-white/20 disabled:opacity-30 disabled:cursor-not-allowed transition-all"
          title={t('gallery.imageEdit.tools.clearMask')}
        >
          <RotateCcw size={18} />
        </button>
      </div>
    </div>
  )
})

/** Settings Panel - Bottom floating panel for operation settings */
const SettingsPanel = memo(function SettingsPanel({
  operation,
  setOperation,
  executionMode,
  setExecutionMode,
  provider,
  setProvider,
  prompt,
  setPrompt,
  boundAI,
  processing,
  hasMask,
  onExecute,
  lockToInpaintBoundAI,
}: {
  operation: OperationType
  setOperation: (o: OperationType) => void
  executionMode: ExecutionModeType
  setExecutionMode: (m: ExecutionModeType) => void
  provider: ProviderType
  setProvider: (p: ProviderType) => void
  prompt: string
  setPrompt: (p: string) => void
  boundAI?: AIInstance | null
  processing: boolean
  hasMask: boolean
  onExecute: () => void
  lockToInpaintBoundAI: boolean
}) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(false)
  const requiresMask = operation !== 'remove_bg'
  const boundAIMissing = lockToInpaintBoundAI && !boundAI
  const canExecute = !processing && (!requiresMask || hasMask) && (!lockToInpaintBoundAI || !!boundAI)

  return (
    <div className="absolute bottom-6 left-1/2 -translate-x-1/2 z-10 w-full max-w-2xl px-6">
      <div className="floating-island overflow-hidden">
        {/* Compact view */}
        <div className="p-4 flex items-center gap-4">
          {/* Operation selector */}
          <div className="flex gap-1 p-1 rounded-xl bg-white/5">
            {OPERATIONS.map((op) => (
              <button
                key={op.id}
                onClick={() => {
                  if (!lockToInpaintBoundAI || op.id === 'inpaint') {
                    setOperation(op.id)
                  }
                }}
                disabled={lockToInpaintBoundAI && op.id !== 'inpaint'}
                className={clsx(
                  'px-4 py-2 rounded-lg text-sm font-medium transition-all flex items-center gap-2',
                  operation === op.id
                    ? 'text-white'
                    : 'text-white/60 hover:text-white hover:bg-white/10',
                  lockToInpaintBoundAI && op.id !== 'inpaint' && 'opacity-45 cursor-not-allowed hover:text-white/60 hover:bg-transparent'
                )}
              >
                <op.icon size={16} />
                {t(op.labelKey)}
                {lockToInpaintBoundAI && op.id !== 'inpaint' && <Lock size={12} className="opacity-70" />}
              </button>
            ))}
          </div>

          {/* Expand button */}
          <button
            onClick={() => setExpanded(!expanded)}
            className="p-2 rounded-lg bg-white/10 text-white/60 hover:bg-white/20 transition-colors"
          >
            <ChevronDown size={18} className={clsx('transition-transform', expanded && 'rotate-180')} />
          </button>

          {/* Execute button */}
          <button
            onClick={onExecute}
            disabled={!canExecute}
            className="ml-auto px-6 py-2.5 rounded-xl text-white font-medium hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed transition-all flex items-center gap-2"
          >
            {processing ? (
              <Loader2 size={18} className="animate-spin" />
            ) : (
              <Sparkles size={18} />
            )}
            {processing ? t('gallery.imageEdit.status.processing') : boundAIMissing ? t('gallery.imageEdit.actions.bindAIFirst') : t('gallery.imageEdit.actions.generate')}
          </button>
        </div>

        {/* Expanded settings */}
        {expanded && (
          <div className="px-4 pb-4 pt-2 border-t border-white/10 space-y-4">
            {/* Execution mode */}
            <div className="flex gap-2">
              <button
                onClick={() => setExecutionMode('bound_ai')}
                disabled={!boundAI}
                className={clsx(
                  'flex-1 px-4 py-3 rounded-xl text-sm font-medium transition-all flex items-center justify-center gap-2',
                  executionMode === 'bound_ai'
                    ? 'border'
                    : 'bg-white/5 text-white/60 hover:bg-white/10 border border-transparent',
                  !boundAI && 'opacity-40 cursor-not-allowed'
                )}
              >
                <Bot size={18} />
                {boundAI ? boundAI.name : t('gallery.imageEdit.status.noAiBound')}
              </button>
              <button
                onClick={() => {
                  if (!lockToInpaintBoundAI) {
                    setExecutionMode('direct_api')
                  }
                }}
                disabled={lockToInpaintBoundAI}
                className={clsx(
                  'flex-1 px-4 py-3 rounded-xl text-sm font-medium transition-all flex items-center justify-center gap-2',
                  executionMode === 'direct_api'
                    ? 'border'
                    : 'bg-white/5 text-white/60 hover:bg-white/10 border border-transparent',
                  lockToInpaintBoundAI && 'opacity-45 cursor-not-allowed hover:bg-white/5'
                )}
              >
                <Zap size={18} />
                {t('gallery.imageEdit.execution.directApi')}
                {lockToInpaintBoundAI && <Lock size={12} className="opacity-70" />}
              </button>
            </div>

            {lockToInpaintBoundAI && (
              <div className="px-3 py-2 rounded-lg bg-white/5 border border-white/10 text-xs text-white/70 flex items-center gap-2">
                <Lock size={12} />
                {t('gallery.imageEdit.lockedModeHint')}
              </div>
            )}

            {/* Provider (for direct API) */}
            {!lockToInpaintBoundAI && executionMode === 'direct_api' && (
              <select
                value={provider}
                onChange={(e) => setProvider(e.target.value as ProviderType)}
                className="w-full px-4 py-3 rounded-xl bg-white/5 text-white border border-white/10 outline-none transition-colors"
              >
                {PROVIDERS.map((p) => (
                  <option key={p.id} value={p.id} className="bg-gray-900">
                    {p.label}
                  </option>
                ))}
              </select>
            )}

            {/* Prompt (for inpaint) */}
            {operation === 'inpaint' && (
              <textarea
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                placeholder={t('gallery.imageEdit.promptPlaceholder')}
                rows={2}
                className="w-full px-4 py-3 rounded-xl bg-white/5 text-white placeholder-white/30 border border-white/10 outline-none resize-none transition-colors"
              />
            )}
          </div>
        )}
      </div>
    </div>
  )
})

// ============================================
// Main Component
// ============================================

function ImageEditModal({
  imageUrl,
  onClose,
  onSave,
  boundAI,
  runQuery,
  lockToInpaintBoundAI = false,
  uploadMode = 'gallery',
  uploadTags = '',
}: ImageEditModalProps) {
  const { t } = useTranslation()
  // Canvas refs
  const canvasContainerRef = useRef<HTMLDivElement>(null)
  const imageCanvasRef = useRef<HTMLCanvasElement>(null)
  const maskCanvasRef = useRef<HTMLCanvasElement>(null)
  const displayCanvasRef = useRef<HTMLCanvasElement>(null)
  const animationRef = useRef<number | null>(null)
  const marchingOffset = useRef(0)
  const lastDrawPoint = useRef<{ x: number; y: number } | null>(null)

  // Image state
  const [imageLoaded, setImageLoaded] = useState(false)
  const [imageSize, setImageSize] = useState<Size>({ width: 0, height: 0 })
  const [canvasSize, setCanvasSize] = useState<Size>({ width: 0, height: 0 })

  // Image history for navigation (원본 + Create된 이미지들)
  const [imageHistory, setImageHistory] = useState<string[]>([imageUrl])
  const [currentHistoryIndex, setCurrentHistoryIndex] = useState(0)
  const currentImageUrl = imageHistory[currentHistoryIndex]

  // Drawing state
  const [isDrawing, setIsDrawing] = useState(false)
  const [tool, setTool] = useState<ToolType>('brush')
  const [brushSize, setBrushSize] = useState(30)
  const [hasMask, setHasMask] = useState(false)
  const [cursorPos, setCursorPos] = useState<CursorPosition>({ x: 0, y: 0, visible: false })

  // Edit settings
  const [operation, setOperation] = useState<OperationType>('inpaint')
  const [provider, setProvider] = useState<ProviderType>('stability')
  const [prompt, setPrompt] = useState('')
  const [executionMode, setExecutionMode] = useState<ExecutionModeType>(
    lockToInpaintBoundAI ? 'bound_ai' : (boundAI ? 'bound_ai' : 'direct_api')
  )

  // Generation state
  const [generationPhase, setGenerationPhase] = useState<GenerationPhase>('idle')
  const [resultImageUrl, setResultImageUrl] = useState<string | null>(null)
  const [showComparison, setShowComparison] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!lockToInpaintBoundAI) return
    setOperation('inpaint')
    setExecutionMode('bound_ai')
  }, [lockToInpaintBoundAI])

  // ========================================
  // Real-time Sync: Subscribe to image generation events (for boundAI mode)
  // ========================================

  useSyncSubscription(SyncTarget.GALLERY, useCallback((event: any) => {
    // Only handle image generation events while generating
    if (generationPhase !== 'generating') return

    const isImageEvent = (
      event.eventType === 'image_generation' ||
      event.eventType === 'image_saved' ||
      event.eventType === 'media_generated' ||
      event.eventType === 'asset_created'
    )

    if (isImageEvent) {
      const data = event?.data || {}
      const image = data.image || data.asset || {}
      const url = image?.url || data.url || data.asset_url

      if (url) {
        // Add generated image to history
        setImageHistory(prev => [...prev, url])
        setCurrentHistoryIndex(prev => prev + 1)
        setGenerationPhase('idle')
        setResultImageUrl(null)
      }
    }
  }, [generationPhase]))

  // ========================================
  // Image Loading
  // ========================================

  useEffect(() => {
    const img = new Image()
    img.crossOrigin = 'anonymous'
    img.onload = () => {
      setImageSize({ width: img.width, height: img.height })
      setImageLoaded(true)
    }
    img.onerror = () => setError(t('gallery.imageEdit.errors.loadImageFailed'))
    img.src = currentImageUrl
  }, [currentImageUrl, t])

  // ========================================
  // Canvas Sizing
  // ========================================

  const calculateCanvasSize = useCallback(() => {
    if (!imageLoaded || !canvasContainerRef.current || imageSize.width === 0) return

    const container = canvasContainerRef.current
    const maxWidth = container.clientWidth - 160 // Safe zone for floating tools
    const maxHeight = container.clientHeight - 160

    if (maxWidth <= 0 || maxHeight <= 0) return

    const scale = Math.min(maxWidth / imageSize.width, maxHeight / imageSize.height, 1)
    setCanvasSize({
      width: Math.floor(imageSize.width * scale),
      height: Math.floor(imageSize.height * scale),
    })
  }, [imageLoaded, imageSize])

  useEffect(() => {
    calculateCanvasSize()
    const container = canvasContainerRef.current
    if (!container) return

    const observer = new ResizeObserver(calculateCanvasSize)
    observer.observe(container)
    return () => observer.disconnect()
  }, [calculateCanvasSize])

  // ========================================
  // Canvas Initialization
  // ========================================

  useEffect(() => {
    if (!imageLoaded || canvasSize.width === 0) return

    const imageCanvas = imageCanvasRef.current
    const maskCanvas = maskCanvasRef.current
    const displayCanvas = displayCanvasRef.current
    if (!imageCanvas || !maskCanvas || !displayCanvas) return

    // Set canvas dimensions
    ;[imageCanvas, maskCanvas, displayCanvas].forEach((c) => {
      c.width = canvasSize.width
      c.height = canvasSize.height
    })

    // Draw image
    const ctx = imageCanvas.getContext('2d')
    if (!ctx) return

    const img = new Image()
    img.crossOrigin = 'anonymous'
    img.onload = () => ctx.drawImage(img, 0, 0, canvasSize.width, canvasSize.height)
    img.src = currentImageUrl

    // Clear mask when switching images (inline to avoid dependency issues)
    maskCanvas.getContext('2d')?.clearRect(0, 0, maskCanvas.width, maskCanvas.height)
    displayCanvas.getContext('2d')?.clearRect(0, 0, displayCanvas.width, displayCanvas.height)
    setHasMask(false)
  }, [imageLoaded, canvasSize, currentImageUrl])

  // ========================================
  // Mask Display (Marching Ants)
  // ========================================

  const renderMaskDisplay = useCallback(() => {
    const maskCanvas = maskCanvasRef.current
    const displayCanvas = displayCanvasRef.current
    if (!maskCanvas || !displayCanvas) return

    // willReadFrequently: true optimizes repeated getImageData calls (marching ants animation)
    const maskCtx = maskCanvas.getContext('2d', { willReadFrequently: true })
    const displayCtx = displayCanvas.getContext('2d', { willReadFrequently: true })
    if (!maskCtx || !displayCtx) return

    const { width, height } = maskCanvas
    displayCtx.clearRect(0, 0, width, height)

    const maskData = maskCtx.getImageData(0, 0, width, height)
    const data = maskData.data

    // Check if has selection
    let hasSelection = false
    for (let i = 3; i < data.length; i += 4) {
      if (data[i] > 0) {
        hasSelection = true
        break
      }
    }
    if (!hasSelection) return

    // Overlay with accent color
    const overlayData = displayCtx.createImageData(width, height)
    for (let i = 0; i < data.length; i += 4) {
      if (data[i + 3] > 0) {
        overlayData.data[i] = 100     // R
        overlayData.data[i + 1] = 180 // G
        overlayData.data[i + 2] = 255 // B
        overlayData.data[i + 3] = 80  // A
      }
    }
    displayCtx.putImageData(overlayData, 0, 0)

    // Marching ants edge
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        const idx = (y * width + x) * 4
        if (data[idx + 3] > 0) {
          const isEdge =
            (x === 0 || data[(y * width + x - 1) * 4 + 3] === 0) ||
            (x === width - 1 || data[(y * width + x + 1) * 4 + 3] === 0) ||
            (y === 0 || data[((y - 1) * width + x) * 4 + 3] === 0) ||
            (y === height - 1 || data[((y + 1) * width + x) * 4 + 3] === 0)

          if (isEdge) {
            const offset = (x + y + Math.floor(marchingOffset.current)) % 8
            displayCtx.fillStyle = offset < 4 ? '#FFFFFF' : '#000000'
            displayCtx.fillRect(x, y, 1, 1)
          }
        }
      }
    }
  }, [])

  // Animation loop
  useEffect(() => {
    const animate = () => {
      marchingOffset.current = (marchingOffset.current + 0.3) % 16
      renderMaskDisplay()
      animationRef.current = requestAnimationFrame(animate)
    }

    if (hasMask) {
      animationRef.current = requestAnimationFrame(animate)
    }

    return () => {
      if (animationRef.current) cancelAnimationFrame(animationRef.current)
    }
  }, [hasMask, renderMaskDisplay])

  // ========================================
  // Drawing Functions
  // ========================================

  const checkHasMask = useCallback((): boolean => {
    const maskCanvas = maskCanvasRef.current
    if (!maskCanvas) return false
    const ctx = maskCanvas.getContext('2d', { willReadFrequently: true })
    if (!ctx) return false
    const data = ctx.getImageData(0, 0, maskCanvas.width, maskCanvas.height).data
    for (let i = 3; i < data.length; i += 4) {
      if (data[i] > 0) return true
    }
    return false
  }, [])

  const getCanvasCoords = useCallback((e: MouseEvent | TouchEvent): { x: number; y: number } => {
    const canvas = maskCanvasRef.current
    if (!canvas) return { x: 0, y: 0 }

    const rect = canvas.getBoundingClientRect()
    const clientX = 'touches' in e ? e.touches[0].clientX : e.clientX
    const clientY = 'touches' in e ? e.touches[0].clientY : e.clientY

    return {
      x: ((clientX - rect.left) / rect.width) * canvas.width,
      y: ((clientY - rect.top) / rect.height) * canvas.height,
    }
  }, [])

  // Smooth line drawing between points
  const drawLine = useCallback((x0: number, y0: number, x1: number, y1: number) => {
    const maskCanvas = maskCanvasRef.current
    if (!maskCanvas) return

    const ctx = maskCanvas.getContext('2d')
    if (!ctx) return

    const dist = Math.sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2)
    const steps = Math.max(Math.ceil(dist / 2), 1)

    for (let i = 0; i <= steps; i++) {
      const t = i / steps
      const x = x0 + (x1 - x0) * t
      const y = y0 + (y1 - y0) * t

      ctx.beginPath()
      ctx.arc(x, y, brushSize / 2, 0, Math.PI * 2)

      if (tool === 'brush') {
        ctx.fillStyle = 'rgba(255, 255, 255, 1)'
        ctx.fill()
      } else {
        ctx.globalCompositeOperation = 'destination-out'
        ctx.fillStyle = 'rgba(0, 0, 0, 1)'
        ctx.fill()
        ctx.globalCompositeOperation = 'source-over'
      }
    }

    renderMaskDisplay()
  }, [brushSize, tool, renderMaskDisplay])

  const startDrawing = useCallback((e: MouseEvent<HTMLCanvasElement> | TouchEvent<HTMLCanvasElement>) => {
    e.preventDefault()
    setIsDrawing(true)
    const { x, y } = getCanvasCoords(e)
    lastDrawPoint.current = { x, y }
    drawLine(x, y, x, y)
  }, [getCanvasCoords, drawLine])

  const continueDrawing = useCallback((e: MouseEvent<HTMLCanvasElement> | TouchEvent<HTMLCanvasElement>) => {
    e.preventDefault()

    const displayCanvas = displayCanvasRef.current
    if (displayCanvas) {
      const rect = displayCanvas.getBoundingClientRect()
      const clientX = 'touches' in e ? e.touches[0].clientX : e.clientX
      const clientY = 'touches' in e ? e.touches[0].clientY : e.clientY
      setCursorPos({ x: clientX - rect.left, y: clientY - rect.top, visible: true })
    }

    if (!isDrawing || !lastDrawPoint.current) return

    const { x, y } = getCanvasCoords(e)
    drawLine(lastDrawPoint.current.x, lastDrawPoint.current.y, x, y)
    lastDrawPoint.current = { x, y }
  }, [isDrawing, getCanvasCoords, drawLine])

  const stopDrawing = useCallback(() => {
    setIsDrawing(false)
    lastDrawPoint.current = null
    setHasMask(checkHasMask())
  }, [checkHasMask])

  const clearMask = useCallback(() => {
    const maskCanvas = maskCanvasRef.current
    const displayCanvas = displayCanvasRef.current
    if (!maskCanvas) return

    maskCanvas.getContext('2d')?.clearRect(0, 0, maskCanvas.width, maskCanvas.height)
    displayCanvas?.getContext('2d')?.clearRect(0, 0, displayCanvas.width, displayCanvas.height)
    setHasMask(false)
  }, [])

  // ========================================
  // Generation Helpers
  // ========================================

  const getMaskAsBase64 = useCallback((): string | null => {
    const maskCanvas = maskCanvasRef.current
    if (!maskCanvas) return null

    const standardCanvas = document.createElement('canvas')
    standardCanvas.width = maskCanvas.width
    standardCanvas.height = maskCanvas.height
    const ctx = standardCanvas.getContext('2d')
    if (!ctx) return null

    ctx.fillStyle = 'black'
    ctx.fillRect(0, 0, standardCanvas.width, standardCanvas.height)

    const maskCtx = maskCanvas.getContext('2d', { willReadFrequently: true })
    if (!maskCtx) return null

    const maskData = maskCtx.getImageData(0, 0, maskCanvas.width, maskCanvas.height)
    const standardData = ctx.getImageData(0, 0, standardCanvas.width, standardCanvas.height)

    for (let i = 0; i < maskData.data.length; i += 4) {
      if (maskData.data[i + 3] > 0) {
        standardData.data[i] = standardData.data[i + 1] = standardData.data[i + 2] = standardData.data[i + 3] = 255
      }
    }

    ctx.putImageData(standardData, 0, 0)
    return standardCanvas.toDataURL('image/png').split(',')[1]
  }, [])

  const getImageAsBase64 = useCallback((): string | null => {
    const imageCanvas = imageCanvasRef.current
    if (!imageCanvas) return null
    return imageCanvas.toDataURL('image/png').split(',')[1]
  }, [])

  const getImageWithOverlay = useCallback((): string | null => {
    const imageCanvas = imageCanvasRef.current
    const maskCanvas = maskCanvasRef.current
    if (!imageCanvas || !maskCanvas) return null

    const composite = document.createElement('canvas')
    composite.width = imageCanvas.width
    composite.height = imageCanvas.height
    const ctx = composite.getContext('2d')
    if (!ctx) return null

    ctx.drawImage(imageCanvas, 0, 0)

    const maskCtx = maskCanvas.getContext('2d', { willReadFrequently: true })
    if (!maskCtx) return composite.toDataURL('image/png').split(',')[1]

    const maskData = maskCtx.getImageData(0, 0, maskCanvas.width, maskCanvas.height)
    const compositeData = ctx.getImageData(0, 0, composite.width, composite.height)

    for (let i = 0; i < maskData.data.length; i += 4) {
      if (maskData.data[i + 3] > 0) {
        const alpha = 0.4
        compositeData.data[i] = Math.round(compositeData.data[i] * (1 - alpha) + 100 * alpha)
        compositeData.data[i + 1] = Math.round(compositeData.data[i + 1] * (1 - alpha) + 180 * alpha)
        compositeData.data[i + 2] = Math.round(compositeData.data[i + 2] * (1 - alpha) + 255 * alpha)
      }
    }

    ctx.putImageData(compositeData, 0, 0)
    return composite.toDataURL('image/png').split(',')[1]
  }, [])

  // ========================================
  // Execute Generation
  // ========================================

  const handleExecute = useCallback(async () => {
    if (lockToInpaintBoundAI) {
      if (operation !== 'inpaint') {
        setError(t('gallery.imageEdit.errors.onlyInpaintAvailable'))
        return
      }
      if (executionMode !== 'bound_ai') {
        setError(t('gallery.imageEdit.errors.directApiLocked'))
        return
      }
      if (!boundAI || !runQuery) {
        setError(t('gallery.imageEdit.errors.bindAiFirst'))
        return
      }
    }

    if (operation === 'inpaint' && !prompt.trim()) {
      setError(t('gallery.imageEdit.errors.promptRequired'))
      return
    }
    if (operation !== 'remove_bg' && !hasMask) {
      setError(t('gallery.imageEdit.errors.areaRequired'))
      return
    }

    setError(null)
    setGenerationPhase('scanning')

    // Neural scan animation delay
    await new Promise((r) => setTimeout(r, 1500))
    setGenerationPhase('generating')

    try {
      if (executionMode === 'bound_ai' && boundAI && runQuery) {
        const overlayImage = operation !== 'remove_bg' ? getImageWithOverlay() : getImageAsBase64()

        let aiPrompt = ''
        if (operation === 'inpaint') {
          aiPrompt = `Modify the blue-highlighted area in this image: "${prompt}". The blue overlay indicates the area to change.`
        } else if (operation === 'remove_obj') {
          aiPrompt = 'Remove the object in the blue-highlighted area and fill with surrounding background naturally.'
        } else {
          aiPrompt = 'Remove the background and make it transparent, keeping only the main subject.'
        }

        const attachment: Attachment = {
          type: 'inline_data',
          mime_type: 'image/png',
          content_base64: overlayImage || '',
          filename: `edit_${Date.now()}.png`,
          mime: 'image/png',
        }

        await runQuery(aiPrompt, [attachment])
        // Don't close - wait for image event via useSyncSubscription
        // Generation phase will be updated when image arrives
        return
      }

      if (lockToInpaintBoundAI) {
        throw new Error(t('gallery.imageEdit.errors.directApiUnavailable'))
      }

      // Direct API
      const imageBase64 = getImageAsBase64()
      const maskBase64 = getMaskAsBase64()

      const data = await requestImageEdit({
        operation,
        provider,
        image: imageBase64 ?? '',
        mask: operation !== 'remove_bg' ? maskBase64 : null,
        prompt: prompt.trim() || undefined,
      })

      if (data?.image) {
        const newImageUrl = `data:image/png;base64,${data.image}`

        // Cross-fade transition
        setGenerationPhase('morphing')
        setResultImageUrl(newImageUrl)

        await new Promise((r) => setTimeout(r, 500))

        // Add to history and navigate to new image
        setImageHistory(prev => [...prev, newImageUrl])
        setCurrentHistoryIndex(prev => prev + 1)

        setGenerationPhase('idle')
        setResultImageUrl(null)
        clearMask()

        // Upload to gallery
        const blob = dataUrlToBlob(newImageUrl)
        const file = new File([blob], `edited_${Date.now()}.png`, { type: 'image/png' })
        if (uploadMode === 'identity') {
          const uploaded = await apiClient.uploadIdentityImage(file)
          onSave?.(uploaded.url)
        } else {
          const uploaded = await apiClient.uploadGalleryImage(
            file,
            prompt || `${operation} edit`,
            `Edited with ${provider}`,
            uploadTags
          )
          const uploadedAssetUrl = resolveGalleryUploadAssetUrl(uploaded)
          if (!uploadedAssetUrl) {
            throw new Error(t('gallery.imageEdit.errors.resolveUploadedAssetFailed'))
          }
          onSave?.(uploadedAssetUrl)
        }
      }
    } catch (err) {
      console.error('Generation error:', err)
      setError((err as Error).message || t('gallery.imageEdit.errors.generationFailed'))
      setGenerationPhase('idle')
    }
  }, [
    operation,
    prompt,
    hasMask,
    executionMode,
    boundAI,
    runQuery,
    provider,
    getImageAsBase64,
    getMaskAsBase64,
    getImageWithOverlay,
    onSave,
    clearMask,
    lockToInpaintBoundAI,
    uploadMode,
    uploadTags,
    t,
  ])

  // ========================================
  // Keyboard Shortcuts
  // ========================================

  useEffect(() => {
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
      else if (e.key === 'b' || e.key === 'B') setTool('brush')
      else if (e.key === 'e' || e.key === 'E') setTool('eraser')
      else if (e.key === '[') setBrushSize((s) => Math.max(5, s - 5))
      else if (e.key === ']') setBrushSize((s) => Math.min(100, s + 5))
      // History navigation with arrow keys
      else if (e.key === 'ArrowLeft' && imageHistory.length > 1) {
        setCurrentHistoryIndex(i => Math.max(0, i - 1))
      }
      else if (e.key === 'ArrowRight' && imageHistory.length > 1) {
        setCurrentHistoryIndex(i => Math.min(imageHistory.length - 1, i + 1))
      }
    }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [onClose, imageHistory.length])

  // ========================================
  // Render
  // ========================================

  const processing = generationPhase !== 'idle' && generationPhase !== 'complete'

  return (
    <div className="fixed inset-0 z-portal generative-studio">
      {/* Nebula background */}
      <div className="absolute inset-0 nebula-drift opacity-30" />
      <div className="absolute inset-0 bg-gradient-to-b from-transparent via-black/50 to-black/80" />

      {/* Close button */}
      <button
        onClick={onClose}
        className="absolute top-6 right-6 z-20 w-12 h-12 rounded-full bg-white/10 backdrop-blur-md text-white/80 hover:bg-white/20 hover:text-white transition-all flex items-center justify-center"
      >
        <X size={22} />
      </button>

      {/* Header */}
      <div className="absolute top-6 left-6 z-20 flex items-center gap-3">
        <div className="w-10 h-10 rounded-xl flex items-center justify-center">
          <Sparkles size={20} className="" />
        </div>
        <div>
          <h2 className="text-lg font-semibold text-white">{t('gallery.imageEdit.title')}</h2>
          <p className="text-xs text-white/50">
            {lockToInpaintBoundAI
              ? t('gallery.imageEdit.subtitleLocked')
              : t('gallery.imageEdit.subtitle')}
          </p>
        </div>
        {/* History indicator */}
        {imageHistory.length > 1 && (
          <div className="ml-4 px-3 py-1.5 rounded-full bg-white/10 backdrop-blur-md text-xs text-white/70">
            {currentHistoryIndex + 1} / {imageHistory.length}
          </div>
        )}
      </div>

      {/* Canvas container */}
      <div
        ref={canvasContainerRef}
        className="absolute inset-0 flex items-center justify-center"
      >
        {!imageLoaded ? (
          <div className="flex items-center gap-3 text-white/60">
            <Loader2 className="animate-spin" size={24} />
            <span>{t('gallery.imageEdit.status.loadingImage')}</span>
          </div>
        ) : (
          <div
            className="relative rounded-2xl overflow-hidden"
            style={{ width: canvasSize.width, height: canvasSize.height }}
          >
            {/* Image canvas */}
            <canvas
              ref={imageCanvasRef}
              className="absolute inset-0"
              style={{ width: canvasSize.width, height: canvasSize.height }}
            />

            {/* Result image (cross-fade) */}
            {resultImageUrl && (
              <img
                src={resultImageUrl}
                alt={t('gallery.imageEdit.comparison.resultAlt')}
                className="absolute inset-0 w-full h-full object-contain transition-opacity duration-500"
                style={{ opacity: generationPhase === 'morphing' || generationPhase === 'complete' ? 1 : 0 }}
              />
            )}

            {/* Hidden mask canvas */}
            <canvas
              ref={maskCanvasRef}
              className="absolute inset-0 pointer-events-none opacity-0"
            />

            {/* Display canvas */}
            <canvas
              ref={displayCanvasRef}
              className="absolute inset-0"
              style={{ cursor: 'none' }}
              onMouseDown={startDrawing}
              onMouseMove={continueDrawing}
              onMouseUp={stopDrawing}
              onMouseLeave={() => {
                stopDrawing()
                setCursorPos((p) => ({ ...p, visible: false }))
              }}
              onTouchStart={startDrawing}
              onTouchMove={continueDrawing}
              onTouchEnd={stopDrawing}
            />

            {/* Brush cursor */}
            {cursorPos.visible && !processing && (
              <div
                className="pointer-events-none absolute rounded-full border-2"
                style={{
                  width: brushSize,
                  height: brushSize,
                  left: cursorPos.x,
                  top: cursorPos.y,
                  transform: 'translate(-50%, -50%)',
                  borderColor: tool === 'brush' ? 'oklch(0.7 0.15 250 / 0.9)' : 'oklch(0.7 0.2 25 / 0.9)',
                  backgroundColor: tool === 'brush' ? 'oklch(0.7 0.15 250 / 0.2)' : 'oklch(0.7 0.2 25 / 0.2)',
                  boxShadow: tool === 'brush'
                    ? '0 0 12px oklch(0.7 0.15 250 / 0.5), inset 0 0 8px oklch(0.7 0.15 250 / 0.3)'
                    : '0 0 12px oklch(0.7 0.2 25 / 0.5)',
                }}
              />
            )}

            {/* Neural scan overlay */}
            <NeuralScanOverlay phase={generationPhase} />

            {/* Comparison slider */}
            {showComparison && resultImageUrl && (
              <ComparisonSlider
                originalUrl={imageUrl}
                resultUrl={resultImageUrl}
                onClose={() => setShowComparison(false)}
              />
            )}
          </div>
        )}

        {/* History Navigation - Left/Right arrows */}
        {imageHistory.length > 1 && !processing && (
          <>
            {/* Previous button */}
            <button
              onClick={() => setCurrentHistoryIndex(i => Math.max(0, i - 1))}
              disabled={currentHistoryIndex === 0}
              className="absolute left-4 top-1/2 -translate-y-1/2 w-12 h-12 rounded-full bg-black/40 backdrop-blur-md text-white/80 hover:bg-black/60 hover:text-white disabled:opacity-30 disabled:cursor-not-allowed transition-all flex items-center justify-center z-10"
              title={t('gallery.imageEdit.actions.previousImage')}
            >
              <ChevronLeft size={24} />
            </button>
            {/* Next button */}
            <button
              onClick={() => setCurrentHistoryIndex(i => Math.min(imageHistory.length - 1, i + 1))}
              disabled={currentHistoryIndex === imageHistory.length - 1}
              className="absolute right-4 top-1/2 -translate-y-1/2 w-12 h-12 rounded-full bg-black/40 backdrop-blur-md text-white/80 hover:bg-black/60 hover:text-white disabled:opacity-30 disabled:cursor-not-allowed transition-all flex items-center justify-center z-10"
              title={t('gallery.imageEdit.actions.nextImage')}
            >
              <ChevronRight size={24} />
            </button>
          </>
        )}
      </div>

      {/* Floating tool island */}
      {!processing && !showComparison && (
        <FloatingToolIsland
          tool={tool}
          setTool={setTool}
          brushSize={brushSize}
          setBrushSize={setBrushSize}
          hasMask={hasMask}
          onClear={clearMask}
        />
      )}

      {/* Settings panel */}
      {!showComparison && (
        <SettingsPanel
          operation={operation}
          setOperation={setOperation}
          executionMode={executionMode}
          setExecutionMode={setExecutionMode}
          provider={provider}
          setProvider={setProvider}
          prompt={prompt}
          setPrompt={setPrompt}
          boundAI={boundAI}
          processing={processing}
          hasMask={hasMask}
          onExecute={handleExecute}
          lockToInpaintBoundAI={lockToInpaintBoundAI}
        />
      )}

      {/* Error toast */}
      {error && (
        <div className="absolute top-20 left-1/2 -translate-x-1/2 z-30 px-6 py-3 rounded-xl bg-red-500/90 text-white text-sm font-medium">
          {error}
        </div>
      )}

      {/* CSS Animations */}
      <style>{`
        @keyframes neuralScan {
          0%, 100% { top: 0; }
          50% { top: calc(100% - 4px); }
        }
        @keyframes gridPulse {
          0%, 100% { opacity: 0.1; }
          50% { opacity: 0.25; }
        }
        .generative-studio {
          background: oklch(0.08 0.01 270);
        }
      `}</style>
    </div>
  )
}

export default memo(ImageEditModal)
