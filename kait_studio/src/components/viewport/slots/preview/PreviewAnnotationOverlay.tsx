import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from 'react'

import type {
  PreviewAnnotationDraft,
  PreviewAnnotationStroke,
  PreviewAnnotationTool,
} from './usePreviewAnnotations'

interface PreviewAnnotationOverlayProps {
  active: boolean
  color: string
  size: number
  strokes: PreviewAnnotationStroke[]
  tool: PreviewAnnotationTool
  onCommitStroke: (stroke: PreviewAnnotationDraft) => void
}

interface CanvasSize {
  width: number
  height: number
}

const HIGHlIGHTER_ALPHA = 0.34
const ERASER_COLOR = 'rgba(15, 23, 42, 0.72)'

function drawStroke(
  context: CanvasRenderingContext2D,
  stroke: PreviewAnnotationStroke,
  scaleX: number,
  scaleY: number,
) {
  if (stroke.points.length < 2) return

  context.save()
  context.lineCap = 'round'
  context.lineJoin = 'round'
  context.lineWidth = Math.max(1, stroke.size * ((scaleX + scaleY) / 2))
  context.globalCompositeOperation = stroke.tool === 'eraser' ? 'destination-out' : 'source-over'
  context.globalAlpha = stroke.tool === 'highlighter' ? HIGHlIGHTER_ALPHA : 1
  context.strokeStyle = stroke.tool === 'eraser' ? ERASER_COLOR : stroke.color
  context.beginPath()

  stroke.points.forEach((point, index) => {
    const x = point.x * scaleX
    const y = point.y * scaleY
    if (index === 0) {
      context.moveTo(x, y)
      return
    }

    const previous = stroke.points[index - 1]
    const controlX = previous.x * scaleX
    const controlY = previous.y * scaleY
    context.quadraticCurveTo(controlX, controlY, (controlX + x) / 2, (controlY + y) / 2)
  })

  context.stroke()
  context.restore()
}

function makeStrokeId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID()
  }
  return `preview-annotation-${Date.now()}-${Math.random().toString(36).slice(2)}`
}

function pointFromPointer(event: ReactPointerEvent<HTMLCanvasElement>) {
  const rect = event.currentTarget.getBoundingClientRect()
  return {
    x: Math.max(0, Math.min(rect.width, event.clientX - rect.left)),
    y: Math.max(0, Math.min(rect.height, event.clientY - rect.top)),
  }
}

function PreviewAnnotationOverlay({
  active,
  color,
  size,
  strokes,
  tool,
  onCommitStroke,
}: PreviewAnnotationOverlayProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const activePointerRef = useRef<number | null>(null)
  const [draft, setDraft] = useState<PreviewAnnotationDraft | null>(null)
  const [canvasSize, setCanvasSize] = useState<CanvasSize>({ width: 0, height: 0 })

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas || typeof ResizeObserver === 'undefined') return

    const observer = new ResizeObserver((entries) => {
      const entry = entries[0]
      if (!entry) return
      setCanvasSize({
        width: Math.max(1, Math.round(entry.contentRect.width)),
        height: Math.max(1, Math.round(entry.contentRect.height)),
      })
    })

    observer.observe(canvas)
    return () => observer.disconnect()
  }, [])

  const allStrokes = useMemo(() => (draft ? [...strokes, draft] : strokes), [draft, strokes])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return

    const pixelRatio = window.devicePixelRatio || 1
    const width = Math.max(1, canvasSize.width || canvas.clientWidth || 1)
    const height = Math.max(1, canvasSize.height || canvas.clientHeight || 1)
    const nextWidth = Math.round(width * pixelRatio)
    const nextHeight = Math.round(height * pixelRatio)

    if (canvas.width !== nextWidth) canvas.width = nextWidth
    if (canvas.height !== nextHeight) canvas.height = nextHeight

    const context = canvas.getContext('2d')
    if (!context) return

    context.clearRect(0, 0, canvas.width, canvas.height)
    allStrokes.forEach((stroke) => drawStroke(context, stroke, pixelRatio, pixelRatio))
  }, [allStrokes, canvasSize.height, canvasSize.width])

  useEffect(() => {
    if (active) return
    activePointerRef.current = null
    setDraft(null)
  }, [active])

  const beginStroke = useCallback((event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (!active || event.button !== 0) return
    event.preventDefault()
    event.stopPropagation()
    activePointerRef.current = event.pointerId
    event.currentTarget.setPointerCapture(event.pointerId)
    setDraft({
      id: makeStrokeId(),
      tool,
      color,
      size,
      points: [pointFromPointer(event)],
    })
  }, [active, color, size, tool])

  const extendStroke = useCallback((event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (!active || activePointerRef.current !== event.pointerId) return
    event.preventDefault()
    event.stopPropagation()
    const point = pointFromPointer(event)
    setDraft((current) => {
      if (!current) return current
      const previous = current.points[current.points.length - 1]
      if (previous && Math.abs(previous.x - point.x) < 0.75 && Math.abs(previous.y - point.y) < 0.75) {
        return current
      }
      return { ...current, points: [...current.points, point] }
    })
  }, [active])

  const finishStroke = useCallback((event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (activePointerRef.current !== event.pointerId) return
    event.preventDefault()
    event.stopPropagation()
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
    activePointerRef.current = null
    setDraft((current) => {
      if (current) onCommitStroke(current)
      return null
    })
  }, [onCommitStroke])

  return (
    <canvas
      ref={canvasRef}
      className="absolute inset-0 z-20 h-full w-full touch-none"
      aria-hidden={!active}
      data-preview-annotation-overlay="true"
      onPointerDown={beginStroke}
      onPointerMove={extendStroke}
      onPointerUp={finishStroke}
      onPointerCancel={finishStroke}
      onPointerLeave={finishStroke}
      style={{
        cursor: active ? (tool === 'eraser' ? 'cell' : 'crosshair') : 'default',
        pointerEvents: active ? 'auto' : 'none',
      }}
    />
  )
}

export default memo(PreviewAnnotationOverlay)
