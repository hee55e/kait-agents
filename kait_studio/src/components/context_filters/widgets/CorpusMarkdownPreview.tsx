import { useCallback, useMemo, type CSSProperties, type MouseEvent } from 'react'
import clsx from 'clsx'
import MarkdownRenderer from '../../common/MarkdownRenderer'
import {
  parseInternalMarkdownHref,
  rewriteWikiAndTagsToMarkdownLinks,
} from '../../common/markdown/markdownLinkSyntax'

type CorpusContent = string | Record<string, unknown> | unknown[] | null | undefined

interface CorpusMarkdownPreviewProps {
  content?: CorpusContent
  className?: string
  emptyText?: string
  showLinkCards?: boolean
  compact?: boolean
  onWikiLinkClick?: (link: string) => void
  onTagClick?: (tag: string) => void
}

const CORPUS_PREVIEW_SURFACE_STYLE: CSSProperties = {
  backdropFilter: 'none',
  WebkitBackdropFilter: 'none',
  fontSynthesis: 'none',
  textDecorationSkipInk: 'auto',
  textUnderlinePosition: 'under',
  textRendering: 'optimizeLegibility',
  WebkitFontSmoothing: 'antialiased',
}

function hasRenderableShape(value: unknown, depth: number = 0): boolean {
  if (depth > 3 || value == null) return false

  if (Array.isArray(value)) {
    return value.some((item) => hasRenderableShape(item, depth + 1))
  }

  if (typeof value !== 'object') return false
  const obj = value as Record<string, unknown>

  if (
    typeof obj.type === 'string' ||
    typeof obj.text === 'string' ||
    typeof obj.url === 'string' ||
    typeof obj.src === 'string' ||
    (obj.image_url && typeof obj.image_url === 'object') ||
    Array.isArray(obj.content)
  ) {
    return true
  }

  return Object.values(obj).some((nested) => hasRenderableShape(nested, depth + 1))
}

function tryParseStructuredContent(raw: string): CorpusContent {
  const trimmed = raw.trim()
  if (!trimmed) return ''

  const startsAsJson = (trimmed.startsWith('{') && trimmed.endsWith('}'))
    || (trimmed.startsWith('[') && trimmed.endsWith(']'))
  if (!startsAsJson) return raw

  try {
    const parsed = JSON.parse(trimmed) as unknown
    return hasRenderableShape(parsed) ? (parsed as CorpusContent) : raw
  } catch {
    return raw
  }
}

function isEffectivelyEmpty(value: CorpusContent): boolean {
  if (value == null) return true
  if (typeof value === 'string') return value.trim().length === 0
  if (Array.isArray(value)) return value.length === 0
  if (typeof value === 'object') return Object.keys(value).length === 0
  return false
}

function CorpusMarkdownPreview({
  content,
  className,
  emptyText = 'No content',
  showLinkCards = false,
  compact = false,
  onWikiLinkClick,
  onTagClick,
}: CorpusMarkdownPreviewProps) {
  const normalizedContent = useMemo<CorpusContent>(() => {
    if (typeof content !== 'string') return content
    const parsed = tryParseStructuredContent(content)
    if (typeof parsed !== 'string') return parsed
    return rewriteWikiAndTagsToMarkdownLinks(parsed)
  }, [content])

  const handleClick = useCallback((event: MouseEvent<HTMLDivElement>) => {
    if (!onWikiLinkClick && !onTagClick) return

    const target = event.target as HTMLElement
    const anchor = target.closest('a') as HTMLAnchorElement | null
    if (!anchor) return

    const href = anchor.getAttribute('href') || ''
    const internalTarget = parseInternalMarkdownHref(href)
    if (internalTarget?.type === 'wiki') {
      event.preventDefault()
      onWikiLinkClick?.(internalTarget.value)
      return
    }
    if (internalTarget?.type === 'tag') {
      event.preventDefault()
      onTagClick?.(internalTarget.value)
    }
  }, [onWikiLinkClick, onTagClick])

  if (isEffectivelyEmpty(normalizedContent)) {
    return (
      <div
        className={clsx(
          'rounded-xl border border-dashed border-ide-border/60',
          compact ? 'px-3 py-2 text-xs' : 'px-4 py-5 text-sm',
          className
        )}
      >
        {emptyText}
      </div>
    )
  }

  return (
    <div
      className={clsx(
        'rounded-xl border border-ide-border/60',
        compact ? 'px-3 py-2' : 'px-4 py-3',
        className
      )}
      style={CORPUS_PREVIEW_SURFACE_STYLE}
      onClick={handleClick}
    >
      <MarkdownRenderer
        content={normalizedContent as any}
        showLinkCards={showLinkCards}
        className={clsx(
          compact ? 'text-[13px] leading-6' : 'text-[15px] leading-7',
          '[&_a]:cursor-pointer [&_a]:underline [&_a]:underline-offset-2'
        )}
      />
    </div>
  )
}

export default CorpusMarkdownPreview
