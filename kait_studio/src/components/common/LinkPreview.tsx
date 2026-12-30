/**
 * LinkPreview - 링크 호버 시 메타데이터 프리뷰를 보여주는 컴포넌트
 *
 * 주요 기능:
 * - Hover 트리거 프리뷰 (500ms 딜레이)
 * - 화면 경계 자동 조정 (뷰포트 밖으로 나가지 않음)
 * - 로딩/에러 상태 처리
 * - 키보드 접근성 (focus 시 프리뷰)
 * - Tailwind CSS + CSS 변수 활용
 * - 프리페치 지원
 */
import {
  useState,
  useRef,
  useEffect,
  useCallback,
  useMemo,
  memo,
  type ReactNode,
  type CSSProperties,
  type MouseEvent,
  type AnchorHTMLAttributes,
} from 'react'
import { createPortal } from 'react-dom'
import clsx from 'clsx'
import { ExternalLink, Globe, AlertCircle, Loader2 } from 'lucide-react'
import type { LinkPreviewData } from '../../api/uiRuntime.contract'
import {
  getCachedPreview,
  isPreviewFetchableHttpUrl,
  prefetchLinkPreviews,
  useLinkPreview,
} from '../../hooks/useLinkPreview'
import { routeExternalLinkToBrowserViewport } from './browser/viewportBridge'

// =============================================================================
// Types
// =============================================================================

export interface PreviewPosition {
  x: number
  y: number
  transform: string
}

export interface PreviewCardProps {
  preview: LinkPreviewData | null
  isLoading: boolean
  error: Error | null
  position: PreviewPosition
  style?: CSSProperties
}

export interface LinkPreviewProps extends Omit<AnchorHTMLAttributes<HTMLAnchorElement>, 'href'> {
  /** 프리뷰할 URL */
  url: string
  /** 링크 텍스트/요소 */
  children: ReactNode
  /** 외부 링크 아이콘 표시 (기본: true) */
  showIcon?: boolean
  /** 마운트 시 프리페치 (기본: false) */
  prefetch?: boolean
  /** 프리뷰 Disable (기본: false) */
  disabled?: boolean
  /** Raw URL labels are visually noisy in chat, collapse them to a readable source label. */
  compactUrlLabel?: boolean
  /** Compact numbered source marker used by canonical url_citation annotations. */
  citation?: boolean
}

export interface LinkPreviewCardProps {
  /** 프리뷰할 URL */
  url: string
  /** Add CSS 클래스 */
  className?: string
  /** 컴팩트 모드 (기본: false) */
  compact?: boolean
}

// =============================================================================
// Constants
// =============================================================================

const HOVER_DELAY = 500 // ms
const PREVIEW_WIDTH = 320 // px
const PREVIEW_PADDING = 12 // px (뷰포트 경계 여유)

function parseHttpUrl(url: string): URL | null {
  try {
    const parsed = new URL(url)
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed : null
  } catch {
    return null
  }
}

function getDisplayHost(url: string): string {
  const parsed = parseHttpUrl(url)
  if (!parsed) return ''
  return parsed.hostname.replace(/^www\./i, '')
}

function decodePathSegment(value: string): string {
  try {
    return decodeURIComponent(value)
  } catch {
    return value
  }
}

function buildCompactUrlLabel(url: string): string {
  const parsed = parseHttpUrl(url)
  if (!parsed) return url

  const host = getDisplayHost(url) || parsed.hostname
  const pathParts = parsed.pathname
    .split('/')
    .filter(Boolean)
    .map(decodePathSegment)

  if (pathParts.length === 0) return host

  const lastMeaningfulPart = pathParts[pathParts.length - 1]
  const shortenedPart = lastMeaningfulPart.length > 28
    ? `${lastMeaningfulPart.slice(0, 24)}…`
    : lastMeaningfulPart
  return `${host} / ${shortenedPart}`
}

function isRawUrlText(children: ReactNode, url: string): boolean {
  if (typeof children !== 'string') return false
  const label = children.trim().replace(/\/$/, '')
  const href = url.trim().replace(/\/$/, '')
  if (!label || !href) return false
  return label === href
}

function isSourceLabelText(children: ReactNode): boolean {
  if (typeof children !== 'string') return false
  const normalized = children.trim().replace(/[:：]$/, '')
  if (!normalized) return false
  return /^(?:url|uri|source|sources|ref|refs|reference|references|link|links|출처|참고|링크)$/i.test(normalized)
}

function buildCitationLabel(children: ReactNode): ReactNode {
  if (typeof children !== 'string') return children
  const normalized = children.trim()
  const match = normalized.match(/^\[\[(\d+)\]\]$/) || normalized.match(/^cite:(\d+)$/)
  return match ? match[1] : children
}

function isLocalHostname(hostname: string): boolean {
  return (
    hostname === 'localhost' ||
    hostname === '127.0.0.1' ||
    hostname === '0.0.0.0' ||
    hostname === '::1' ||
    /^10\./.test(hostname) ||
    /^192\.168\./.test(hostname) ||
    /^172\.(1[6-9]|2\d|3[0-1])\./.test(hostname)
  )
}

function buildFaviconCandidates(url: string, previewFavicon?: string | null): string[] {
  const parsed = parseHttpUrl(url)
  if (!parsed || !isPreviewFetchableHttpUrl(url)) return []

  const candidates: string[] = []
  const addCandidate = (candidate?: string | null): void => {
    const normalized = typeof candidate === 'string' ? candidate.trim() : ''
    if (normalized && !candidates.includes(normalized)) {
      candidates.push(normalized)
    }
  }

  addCandidate(previewFavicon)
  if (!isLocalHostname(parsed.hostname)) {
    addCandidate(`https://www.google.com/s2/favicons?domain=${encodeURIComponent(parsed.hostname)}&sz=64`)
  }
  addCandidate(`${parsed.origin}/favicon.ico`)

  return candidates
}

interface SiteFaviconProps {
  url: string
  previewFavicon?: string | null
  className?: string
}

const SiteFavicon = memo(function SiteFavicon({ url, previewFavicon, className }: SiteFaviconProps) {
  const candidates = useMemo(() => buildFaviconCandidates(url, previewFavicon), [previewFavicon, url])
  const candidateKey = candidates.join('\u0000')
  const [candidateIndex, setCandidateIndex] = useState(0)

  useEffect(() => {
    setCandidateIndex(0)
  }, [candidateKey])

  const currentSrc = candidates[candidateIndex]
  if (!currentSrc) {
    return <Globe aria-hidden="true" className={clsx('shrink-0 text-ide-muted', className)} />
  }

  return (
    <img
      src={currentSrc}
      alt=""
      className={clsx('shrink-0 object-cover', className)}
      loading="lazy"
      decoding="async"
      referrerPolicy="no-referrer"
      onError={() => {
        setCandidateIndex((index) => index + 1)
      }}
    />
  )
})

// =============================================================================
// PreviewCard Component
// =============================================================================

/**
 * 프리뷰 카드 컴포넌트 (내부용)
 */
const PreviewCard = memo(function PreviewCard({
  preview,
  isLoading,
  error,
  position,
  style,
}: PreviewCardProps) {
  if (!preview && !isLoading) return null

  return (
    <div
      role="tooltip"
      aria-live="polite"
      className={clsx(
        'fixed z-tooltip w-80 max-w-[90vw]',
        'bg-ide-panel border border-ide-border rounded-xl',
        '',
        'overflow-hidden pointer-events-none',
        'animate-scale-in'
      )}
      style={{
        left: `${position.x}px`,
        top: `${position.y}px`,
        transform: position.transform,
        ...style,
      }}
    >
      {/* 로딩 상태 */}
      {isLoading && (
        <div className="flex items-center justify-center gap-2 p-4 text-ide-muted">
          <Loader2 className="w-4 h-4 animate-spin" />
          <span className="text-sm">Loading preview...</span>
        </div>
      )}

      {/* 프리뷰 콘텐츠 */}
      {preview && !isLoading && (
        <>
          {/* 이미지 */}
          {preview.image && (
            <div className="relative w-full h-40 bg-ide-bg overflow-hidden">
              <img
                src={preview.image}
                alt=""
                className="w-full h-full object-cover"
                loading="lazy"
                onError={(e) => {
                  const target = e.target as HTMLImageElement
                  const parent = target.closest('div')
                  if (parent) parent.style.display = 'none'
                }}
              />
              {/* 비디오 인디케이터 */}
              {preview?.og_type === 'video' && (
                <div className="absolute inset-0 flex items-center justify-center bg-black/30">
                  <div className="w-12 h-12 rounded-full bg-white/90 flex items-center justify-center">
                    <div className="w-0 h-0 border-t-6 border-t-transparent border-l-8 border-l-gray-800 border-b-6 border-b-transparent ml-1" />
                  </div>
                </div>
              )}
            </div>
          )}

          {/* 콘텐츠 */}
          <div className="p-3 space-y-2">
            {/* 타이틀 */}
            {preview.title && (
              <h4
                className={clsx(
                  'text-sm font-semibold text-ide-text leading-tight',
                  'line-clamp-2'
                )}
              >
                {preview.title}
              </h4>
            )}

            {/* 설명 */}
            {preview.description && (
              <p
                className={clsx(
                  'text-xs text-ide-muted leading-relaxed',
                  'line-clamp-3'
                )}
              >
                {preview.description}
              </p>
            )}

            {/* 사이트 Info */}
            <div className="flex items-center gap-2 pt-1">
              {preview.favicon ? (
                <img
                  src={preview.favicon}
                  alt=""
                  className="w-4 h-4 rounded-sm shrink-0"
                  onError={(e) => {
                    const target = e.target as HTMLImageElement
                    target.style.display = 'none'
                  }}
                />
              ) : (
                <Globe className="w-4 h-4 text-ide-muted shrink-0" />
              )}
              <span className="text-xs text-ide-muted truncate">
                {preview.site_name || new URL(preview.url).hostname}
              </span>
              {preview.author && (
                <>
                  <span className="text-ide-border">•</span>
                  <span className="text-xs text-ide-muted truncate">
                    {preview.author}
                  </span>
                </>
              )}
            </div>

            {/* 에러 표시 (폴백 데이터 사용 중) */}
            {error && (
              <div className="flex items-center gap-1.5 text-xs text-amber-500/80">
                <AlertCircle className="w-3 h-3" />
                <span>Limited preview available</span>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  )
})

// =============================================================================
// LinkPreview Component
// =============================================================================

/**
 * 메인 LinkPreview 컴포넌트
 */
function LinkPreview({
  url,
  children,
  className,
  showIcon = true,
  prefetch = false,
  disabled = false,
  compactUrlLabel = true,
  citation = false,
  onClick,
  ...props
}: LinkPreviewProps) {
  const [showPreview, setShowPreview] = useState(false)
  const [position, setPosition] = useState<PreviewPosition>({ x: 0, y: 0, transform: 'translate(-50%, 0)' })

  const linkRef = useRef<HTMLAnchorElement>(null)
  const hoverTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  // 프리뷰 데이터 훅
  const { preview, isLoading, error } = useLinkPreview(url, {
    enabled: showPreview && !disabled,
    debounceMs: 100, // 호버 후에는 빠르게 로드
    prefetch: false,
  })

  // 프리페치
  useEffect(() => {
    if (prefetch && url) {
      prefetchLinkPreviews(url)
    }
  }, [prefetch, url])

  // 위치 계산
  const calculatePosition = useCallback(() => {
    if (!linkRef.current) return

    const rect = linkRef.current.getBoundingClientRect()
    const viewportWidth = window.innerWidth
    const viewportHeight = window.innerHeight

    // 기본 위치: 링크 아래 중앙
    let x = rect.left + rect.width / 2
    let y = rect.bottom + 8
    let transform = 'translate(-50%, 0)'

    // 오른쪽 경계 체크
    if (x + PREVIEW_WIDTH / 2 > viewportWidth - PREVIEW_PADDING) {
      x = viewportWidth - PREVIEW_WIDTH - PREVIEW_PADDING
      transform = 'translate(0, 0)'
    }
    // 왼쪽 경계 체크
    else if (x - PREVIEW_WIDTH / 2 < PREVIEW_PADDING) {
      x = PREVIEW_PADDING
      transform = 'translate(0, 0)'
    }

    // 아래 경계 체크 - 위로 표시
    const estimatedHeight = 280 // 대략적인 프리뷰 높이
    if (y + estimatedHeight > viewportHeight - PREVIEW_PADDING) {
      y = rect.top - 8
      transform = transform.replace('0)', '-100%)')
    }

    setPosition({ x, y, transform })
  }, [])

  const handleAnchorClick = useCallback((event: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(event)
    if (event.defaultPrevented) return
    routeExternalLinkToBrowserViewport(url, event)
  }, [onClick, url])

  // 마우스 진입
  const handleMouseEnter = useCallback(() => {
    if (disabled) return

    hoverTimerRef.current = setTimeout(() => {
      calculatePosition()
      setShowPreview(true)
    }, HOVER_DELAY)
  }, [disabled, calculatePosition])

  // 마우스 이탈
  const handleMouseLeave = useCallback(() => {
    if (hoverTimerRef.current) {
      clearTimeout(hoverTimerRef.current)
    }
    setShowPreview(false)
  }, [])

  // 포커스 (키보드 접근성)
  const handleFocus = useCallback(() => {
    if (disabled) return
    calculatePosition()
    setShowPreview(true)
  }, [disabled, calculatePosition])

  const handleBlur = useCallback(() => {
    setShowPreview(false)
  }, [])

  // 클린업
  useEffect(() => {
    return () => {
      if (hoverTimerRef.current) {
        clearTimeout(hoverTimerRef.current)
      }
    }
  }, [])

  // 스크롤/리사이즈 시 위치 업데이트
  useEffect(() => {
    if (!showPreview) return

    const handleReposition = (): void => {
      calculatePosition()
    }

    window.addEventListener('scroll', handleReposition, true)
    window.addEventListener('resize', handleReposition)

    return () => {
      window.removeEventListener('scroll', handleReposition, true)
      window.removeEventListener('resize', handleReposition)
    }
  }, [showPreview, calculatePosition])

  const displayHost = useMemo(() => getDisplayHost(url), [url])
  const visibleChildren = useMemo(() => {
    if (citation) return buildCitationLabel(children)
    if (!compactUrlLabel || (!isRawUrlText(children, url) && !isSourceLabelText(children))) return children
    return buildCompactUrlLabel(url)
  }, [children, citation, compactUrlLabel, url])

  return (
    <>
      <a
        ref={linkRef}
        href={url}
        target="_blank"
        rel="noopener noreferrer"
        className={clsx(
          citation
            ? [
                'group/link-preview inline-flex min-w-[1.45em] items-center justify-center align-super',
                'ml-[0.22em] rounded-full border bg-ide-accent/[0.09]',
                'px-[0.38em] py-[0.08em] text-[0.68em] font-semibold leading-none text-ide-accent',
                'no-underline',
                'transition-[background-color,border-color,color,transform] duration-150',
                'hover:-translate-y-px hover:bg-ide-accent/[0.16] hover:brightness-110',
                'focus:outline-none focus:ring-2',
              ]
            : [
                'group/link-preview text-ide-accent transition-colors hover:brightness-110',
                'rounded-[0.42em] bg-ide-accent/[0.07] px-[0.24em] py-[0.04em]',
                'underline-offset-[0.18em]',
                'focus:outline-none focus:ring-2 focus:rounded-[0.42em]',
              ],
          className
        )}
        data-inline-citation={citation ? 'true' : undefined}
        onMouseEnter={handleMouseEnter}
        onMouseLeave={handleMouseLeave}
        onFocus={handleFocus}
        onBlur={handleBlur}
        onClick={handleAnchorClick}
        aria-describedby={showPreview ? 'link-preview-tooltip' : undefined}
        title={displayHost || undefined}
        {...props}
      >
        {showIcon && !citation && (
          <SiteFavicon
            url={url}
            previewFavicon={preview?.favicon}
            className="mr-[0.28em] inline-block h-[1em] w-[1em] translate-y-[-0.08em] rounded-[0.22em] align-middle opacity-95"
          />
        )}
        <span className="align-baseline">{visibleChildren}</span>
      </a>

      {/* 프리뷰 포털 */}
      {showPreview &&
        typeof document !== 'undefined' &&
        createPortal(
          <PreviewCard
            preview={preview || getCachedPreview(url)}
            isLoading={isLoading}
            error={error ? new Error(String(error)) : null}
            position={position}
          />,
          document.body
        )}
    </>
  )
}

export default memo(LinkPreview)

// =============================================================================
// LinkPreviewCard Component
// =============================================================================

/**
 * LinkPreviewCard - 인라인 프리뷰 카드 (채팅 메시지 등에서 사용)
 *
 * AI 메시지에서 링크를 시각적으로 풍부하게 표시
 * - 이미지가 있으면 상단에 크게 표시
 * - 없으면 컴팩트한 형태로 표시
 */
export const LinkPreviewCard = memo(function LinkPreviewCard({
  url,
  className,
  compact = false,
}: LinkPreviewCardProps) {
  const { preview, isLoading } = useLinkPreview(url, {
    enabled: true,
    debounceMs: 0,
    prefetch: false,
  })

  // 로딩 스켈레톤
  if (isLoading) {
    return (
      <div
        className={clsx(
          'rounded-xl overflow-hidden',
          'bg-ide-bg border border-ide-border',
          'animate-pulse',
          compact ? 'max-w-sm' : 'max-w-lg',
          className
        )}
      >
        {/* 이미지 스켈레톤 */}
        {!compact && <div className="w-full h-40" />}
        {/* 콘텐츠 스켈레톤 */}
        <div className="p-3 space-y-2">
          <div className="h-4 w-3/4 rounded" />
          <div className="h-3 w-full rounded" />
          <div className="h-3 w-2/3 rounded" />
          <div className="flex items-center gap-2 pt-1">
            <div className="w-4 h-4 rounded" />
            <div className="h-3 w-24 rounded" />
          </div>
        </div>
      </div>
    )
  }

  if (!preview) return null

  const handleCardClick = (event: MouseEvent<HTMLAnchorElement>): void => {
    routeExternalLinkToBrowserViewport(url, event)
  }

  const hasImage = preview.image && !compact

  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      onClick={handleCardClick}
      className={clsx(
        'group block rounded-xl overflow-hidden',
        'bg-ide-bg border border-ide-border',
        '',
        'transition-all duration-200',
        compact ? 'max-w-sm' : 'max-w-lg',
        className
      )}
    >
      {/* 이미지 (상단에 크게) */}
      {hasImage && (
        <div className="relative w-full h-44 overflow-hidden">
          <img
            src={preview.image}
            alt=""
            className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
            loading="lazy"
            onError={(e) => {
              const target = e.target as HTMLImageElement
              const parent = target.closest('div')
              if (parent) parent.style.display = 'none'
            }}
          />
          {/* 비디오 타입 오버레이 */}
          {((preview as LinkPreviewData)?.og_type === 'video.other' || (preview as LinkPreviewData)?.og_type === 'video') && (
            <div className="absolute inset-0 flex items-center justify-center bg-black/20">
              <div className="w-14 h-14 rounded-full bg-white/90 flex items-center justify-center">
                <div className="w-0 h-0 border-t-[10px] border-t-transparent border-l-[16px] border-l-gray-800 border-b-[10px] border-b-transparent ml-1" />
              </div>
            </div>
          )}
        </div>
      )}

      {/* 콘텐츠 */}
      <div className={clsx('p-3', compact && 'flex gap-3')}>
        {/* 컴팩트 모드에서 작은 썸네일 */}
        {compact && preview.image && (
          <div className="w-16 h-16 shrink-0 rounded-lg overflow-hidden">
            <img
              src={preview.image}
              alt=""
              className="w-full h-full object-cover"
              loading="lazy"
              onError={(e) => {
                const target = e.target as HTMLImageElement
                const parent = target.closest('div')
                if (parent) parent.style.display = 'none'
              }}
            />
          </div>
        )}

        <div className={clsx('flex-1 min-w-0', compact && 'py-0.5')}>
          {/* 타이틀 */}
          <h4
            className={clsx(
              'font-semibold text-ide-text leading-snug',
              'group-hover:text-ide-accent transition-colors',
              hasImage ? 'text-base line-clamp-2' : 'text-sm line-clamp-1'
            )}
          >
            {preview.title}
          </h4>

          {/* 설명 */}
          {preview.description && (
            <p
              className={clsx(
                'mt-1.5 text-ide-muted leading-relaxed',
                hasImage ? 'text-sm line-clamp-2' : 'text-xs line-clamp-2'
              )}
            >
              {preview.description}
            </p>
          )}

          {/* 사이트 Info */}
          <div className="overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-xs mt-2 flex items-center gap-2 text-xs text-ide-muted">
            {preview.favicon ? (
              <img
                src={preview.favicon}
                alt=""
                className="w-3.5 h-3.5 rounded-sm"
                onError={(e) => {
                  const target = e.target as HTMLImageElement
                  target.style.display = 'none'
                }}
              />
            ) : (
              <Globe className="w-3.5 h-3.5" />
            )}
            <span className="truncate">{preview.site_name || new URL(preview.url).hostname}</span>
            <ExternalLink className="overlay-meta-label overlay-meta-label--end-middle overlay-reveal ml-auto h-3 w-3 opacity-70" />
          </div>
        </div>
      </div>
    </a>
  )
})
