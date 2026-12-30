import { memo, useState, useCallback, type MouseEvent } from 'react'
import { ChevronLeft, ChevronRight, ExternalLink, X, ZoomIn } from 'lucide-react'
import clsx from 'clsx'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'

/**
 * VisualResource Type
 */
interface VisualResource {
  ref_type: 'url' | 'base64' | 'asset_id' | 'tool_result_ref' | string
  value: string
  meta?: {
    mime_type?: string
    alt?: string
    source_label?: string
    [key: string]: unknown
  }
}

interface ImageCarouselData {
  items?: VisualResource[]
  aspect_ratio?: '1:1' | '16:9' | '4:3'
}

interface ImageCarouselProps {
  data: ImageCarouselData | null
  interactive?: boolean
}

/**
 * VisualResource 이미지 URL 해석
 * UVIP 규격: ref_type에 따라 실제 URL 반환
 */
function resolveImageUrl(resource: VisualResource | null | undefined): string | null {
  if (!resource) return null

  const { ref_type, value, meta } = resource

  switch (ref_type) {
    case 'url':
      return value
    case 'base64': {
      // base64 데이터인 경우 data URL Create
      const mimeType = meta?.mime_type || 'image/png'
      return `data:${mimeType};base64,${value}`
    }
    case 'asset_id':
      // 내부 에셋 API Path
      return `/api/assets/${value}`
    case 'tool_result_ref':
      // tool_result_ref는 별도 resolver 필요
      return null
    default:
      // fallback: value가 URL 형식이면 그대로 사용
      if (value?.startsWith('http') || value?.startsWith('data:')) {
        return value
      }
      return null
  }
}

/**
 * ImageCarousel Component
 *
 * UVIP image_carousel 렌더러
 *
 * @param data - 컴포넌트 데이터
 * @param data.items - VisualResource 배열
 * @param data.aspect_ratio - "1:1" | "16:9" | "4:3"
 * @param interactive - 조작 가능 여부
 */
function ImageCarousel({ data, interactive = true }: ImageCarouselProps) {
  const [currentIndex, setCurrentIndex] = useState(0)
  const [lightboxOpen, setLightboxOpen] = useState(false)
  const [loadErrors, setLoadErrors] = useState<Set<number>>(new Set())
  const lightboxDismiss = useOverlayDismissGuard(() => setLightboxOpen(false))

  const items = data?.items || []
  const aspectRatio = data?.aspect_ratio || '16:9'

  // Aspect ratio 클래스
  const aspectClass = {
    '1:1': 'aspect-square',
    '16:9': 'aspect-video',
    '4:3': 'aspect-[4/3]',
  }[aspectRatio] || 'aspect-video'

  // 네비게이션
  const goToPrev = useCallback(() => {
    setCurrentIndex((prev) => (prev === 0 ? items.length - 1 : prev - 1))
  }, [items.length])

  const goToNext = useCallback(() => {
    setCurrentIndex((prev) => (prev === items.length - 1 ? 0 : prev + 1))
  }, [items.length])

  // 이미지 로드 에러 핸들링
  const handleImageError = useCallback((index: number) => {
    setLoadErrors((prev) => new Set([...prev, index]))
  }, [])

  // 비어있는 경우
  if (items.length === 0) {
    return (
      <div className="flex items-center justify-center h-32 rounded-lg bg-ide-panel border border-ide-border">
        <span className="text-ide-muted text-sm">No images to display</span>
      </div>
    )
  }

  const currentItem = items[currentIndex]
  const currentUrl = resolveImageUrl(currentItem)

  return (
    <div className="visual-image-carousel">
      {/* 메인 이미지 영역 */}
      <div className="relative rounded-lg overflow-hidden bg-ide-bg border border-ide-border group">
        <div className={clsx('w-full', aspectClass)}>
          {currentUrl && !loadErrors.has(currentIndex) ? (
            <img
              src={currentUrl}
              alt={currentItem?.meta?.alt || `Image ${currentIndex + 1}`}
              className="w-full h-full object-cover"
              loading="lazy"
              onError={() => handleImageError(currentIndex)}
            />
          ) : (
            <div className="w-full h-full flex items-center justify-center bg-ide-panel">
              <span className="text-ide-muted text-sm">Image unavailable</span>
            </div>
          )}
        </div>

        {/* 좌우 네비게이션 (2개 이상일 때만) */}
        {interactive && items.length > 1 && (
          <>
            <button
              onClick={goToPrev}
              className="absolute left-2 top-1/2 -translate-y-1/2 p-1.5 rounded-full bg-black/50 text-white opacity-0 group-hover:opacity-100 transition-opacity hover:bg-black/70"
            >
              <ChevronLeft size={20} />
            </button>
            <button
              onClick={goToNext}
              className="absolute right-2 top-1/2 -translate-y-1/2 p-1.5 rounded-full bg-black/50 text-white opacity-0 group-hover:opacity-100 transition-opacity hover:bg-black/70"
            >
              <ChevronRight size={20} />
            </button>
          </>
        )}

        {/* 액션 버튼들 (우상단) */}
        {interactive && currentUrl && (
          <div className="absolute top-2 right-2 flex gap-1 opacity-0 group-hover:opacity-100 transition-opacity">
            <button
              onClick={() => setLightboxOpen(true)}
              className="p-1.5 rounded bg-black/50 text-white hover:bg-black/70"
              title="Zoom"
            >
              <ZoomIn size={16} />
            </button>
            <a
              href={currentUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="p-1.5 rounded bg-black/50 text-white hover:bg-black/70"
              title="Open original"
            >
              <ExternalLink size={16} />
            </a>
          </div>
        )}

        {/* 카운터 (좌하단) */}
        {items.length > 1 && (
          <div className="absolute bottom-2 left-2 px-2 py-1 rounded bg-black/50 text-white text-xs">
            {currentIndex + 1} / {items.length}
          </div>
        )}

        {/* 소스 라벨 (우하단) */}
        {currentItem?.meta?.source_label && (
          <div className="absolute bottom-2 right-2 px-2 py-1 rounded bg-black/50 text-white text-xs">
            {currentItem.meta.source_label}
          </div>
        )}
      </div>

      {/* 썸네일 스트립 (5개 이상일 때) */}
      {items.length > 1 && items.length <= 10 && (
        <div className="flex gap-1 mt-2 overflow-x-auto pb-1">
          {items.map((item, index) => {
            const thumbUrl = resolveImageUrl(item)
            return (
              <button
                key={index}
                onClick={() => interactive && setCurrentIndex(index)}
                className={clsx(
                  'flex-shrink-0 w-12 h-12 rounded overflow-hidden border-2 transition-all',
                  currentIndex === index
                    ? 'border-ide-accent ring-1 ring-ide-accent'
                    : 'border-transparent hover:border-ide-border'
                )}
              >
                {thumbUrl && !loadErrors.has(index) ? (
                  <img
                    src={thumbUrl}
                    alt=""
                    className="w-full h-full object-cover"
                    onError={() => handleImageError(index)}
                  />
                ) : (
                  <div className="w-full h-full bg-ide-panel" />
                )}
              </button>
            )
          })}
        </div>
      )}

      {/* Lightbox (확대 보기) */}
      {lightboxOpen && currentUrl && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/90"
          onPointerDownCapture={lightboxDismiss.onRootPointerDownCapture}
          onPointerDown={lightboxDismiss.onOverlayPointerDown}
          onClick={lightboxDismiss.onOverlayClick}
        >
          <button
            className="absolute top-4 right-4 p-2 rounded-full bg-white/10 text-white hover:bg-white/20"
            onClick={() => setLightboxOpen(false)}
          >
            <X size={24} />
          </button>
          <img
            src={currentUrl}
            alt={currentItem?.meta?.alt || 'Image'}
            className="max-w-[90vw] max-h-[90vh] object-contain"
            onClick={(e: MouseEvent<HTMLImageElement>) => e.stopPropagation()}
          />
        </div>
      )}
    </div>
  )
}

export default memo(ImageCarousel)
