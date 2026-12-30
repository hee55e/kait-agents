/**
 * NativeToolCall DefaultStyle - Generic native tool display
 */
import { memo, useState, type Dispatch, type SetStateAction, type ReactNode } from 'react'
import {
  ChevronDown,
  ChevronRight,
  Code,
  ExternalLink,
  Globe,
  Image,
  Search,
  Terminal,
  Wrench,
  type LucideIcon,
} from 'lucide-react'
import { ImageCard } from '../../../common/markdown/renderers/MediaEmbedRenderer'
import { InlineProcessRow, InlineProcessSegment } from '../common/InlineProcessSegment'
import { NativeToolMetadataBadges } from './metadataBadges'

/** Tool configuration */
interface ToolConfig {
  icon: LucideIcon
  label: string
  color: string
  bgClass: string
  textClass: string
}

// Tool-specific icon and color mapping
const NATIVE_TOOL_CONFIG: Record<string, ToolConfig> = {
  web_search: {
    icon: Search,
    label: 'Web Search',
    color: 'blue',
    bgClass: 'bg-blue-500/10',
    textClass: 'text-blue-400',
  },
  google_search: {
    icon: Globe,
    label: 'Google Search',
    color: 'blue',
    bgClass: 'bg-blue-500/10',
    textClass: 'text-blue-400',
  },
  google_maps: {
    icon: Globe,
    label: 'Google Maps',
    color: 'emerald',
    bgClass: 'bg-emerald-500/10',
    textClass: 'text-emerald-400',
  },
  code_execution: {
    icon: Terminal,
    label: 'Code Execution',
    color: 'green',
    bgClass: 'bg-green-500/10',
    textClass: 'text-green-400',
  },
  file_search: {
    icon: Search,
    label: 'File Search',
    color: 'purple',
    bgClass: 'bg-purple-500/10',
    textClass: 'text-purple-400',
  },
  image_generation: {
    icon: Image,
    label: 'Image Generation',
    color: 'pink',
    bgClass: 'bg-pink-500/10',
    textClass: 'text-pink-400',
  },
  web_fetch: {
    icon: ExternalLink,
    label: 'Web Fetch',
    color: 'cyan',
    bgClass: 'bg-cyan-500/10',
    textClass: 'text-cyan-400',
  },
  computer_use: {
    icon: Code,
    label: 'Computer Use',
    color: 'orange',
    bgClass: 'bg-orange-500/10',
    textClass: 'text-orange-400',
  },
}

const DEFAULT_TOOL_CONFIG: ToolConfig = {
  icon: Wrench,
  label: 'Native Tool',
  color: 'gray',
  bgClass: 'bg-gray-500/10',
  textClass: 'text-gray-400',
}

function normalizeStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value
    .filter((item): item is string => typeof item === 'string')
    .map((item) => item.trim())
    .filter(Boolean)
}

function uniqueStrings(values: string[]): string[] {
  const seen = new Set<string>()
  return values.filter((value) => {
    if (seen.has(value)) return false
    seen.add(value)
    return true
  })
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function pickString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed || null
}

function resolveNestedUrl(value: unknown, depth = 0): string | null {
  if (depth > 5 || value === null || value === undefined) return null
  if (typeof value === 'string') return pickString(value)
  if (Array.isArray(value)) {
    for (const item of value) {
      const nested = resolveNestedUrl(item, depth + 1)
      if (nested) return nested
    }
    return null
  }
  if (!isRecord(value)) return null

  const direct =
    pickString(value.url)
    || pickString(value.asset_url)
    || pickString(value.file_url)
    || pickString(value.image_url)
    || pickString(value.uri)
    || pickString(value.href)
  if (direct) return direct

  const image = isRecord(value.image) ? resolveNestedUrl(value.image, depth + 1) : null
  if (image) return image

  const imageUrl = isRecord(value.image_url) ? resolveNestedUrl(value.image_url, depth + 1) : null
  if (imageUrl) return imageUrl

  const result = resolveNestedUrl(value.result, depth + 1)
  if (result) return result

  const data = resolveNestedUrl(value.data, depth + 1)
  if (data) return data

  const output = resolveNestedUrl(value.output, depth + 1)
  if (output) return output

  return null
}

function resolveNativeGeneratedImageUrl(block: NativeToolCallBlock): string | null {
  if (block.toolName !== 'image_generation') return null
  return resolveNestedUrl(block.result) || resolveNestedUrl(block.data)
}

function resolveGeneratedImageFileName(url: string | null): string {
  if (!url) return 'generated-image.png'
  const leaf = url.split('?')[0].split('#')[0].split('/').pop()?.trim()
  if (leaf && /\.[a-z0-9]{2,8}$/i.test(leaf)) return leaf
  return 'generated-image.png'
}

function formatWebSearchActionType(actionType: string | undefined): string | null {
  if (!actionType) return null
  return actionType
    .split('_')
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

/** Grounding chunk (Gemini format) */
interface GroundingChunk {
  web?: {
    uri?: string
    title?: string
  }
  maps?: {
    uri?: string
    title?: string
    placeId?: string
  }
  retrievedContext?: {
    uri?: string
    title?: string
  }
}

/** Grounding support */
interface GroundingSupport {
  segment?: {
    text?: string
  }
}

/** Search result */
interface SearchResult {
  url: string
  title?: string
  page_age?: string
  source?: string
  type?: string
}

interface WebSearchAction {
  type?: string
  query?: string
  queries?: string[]
  sources?: SearchResult[]
  url?: string
  page_url?: string
  pattern?: string
  text?: string
  [key: string]: unknown
}

/** Source data from search */
interface SourceData {
  grounding_chunks?: GroundingChunk[]
  groundingChunks?: GroundingChunk[]
  grounding_supports?: GroundingSupport[]
  groundingSupports?: GroundingSupport[]
  results?: SearchResult[]
  web_search_results?: SearchResult[]
  sources?: SearchResult[]
  queries?: string[]
  web_search_queries?: string[]
  webSearchQueries?: string[]
  action?: WebSearchAction
  googleMapsWidgetContextToken?: string
  google_maps_widget_context_token?: string
}

/** Code execution result */
interface CodeExecutionResult {
  output?: string
  error?: string
  return_code?: number
}

/** Native tool call block data */
export interface NativeToolCallBlock {
  toolName: string
  provider?: 'claude' | 'openai' | 'gemini' | 'anthropic' | string
  nativeToolProvider?: string
  providerNativeToolName?: string
  attributionProvider?: string
  usageObservability?: 'exact' | 'provider_usage' | 'estimated' | 'opaque' | string
  completed?: boolean
  statusMessage?: string
  result?: SourceData | CodeExecutionResult | unknown
  data?: SourceData | CodeExecutionResult & { query?: string }
  [key: string]: unknown
}

/** Component props */
export interface DefaultStyleProps {
  block: NativeToolCallBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

function hasVisibleMetadataString(value: unknown): boolean {
  return typeof value === 'string' && value.trim().length > 0
}

function hasVisibleNativeToolMetadata(block: NativeToolCallBlock): boolean {
  const attribution = typeof block.attributionProvider === 'string'
    ? block.attributionProvider.trim().toLowerCase()
    : ''
  return Boolean(
    hasVisibleMetadataString(block.nativeToolProvider)
    || hasVisibleMetadataString(block.usageObservability)
    || (attribution && attribution !== 'unknown')
  )
}

function DefaultStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: DefaultStyleProps) {
  const [localExpanded, setLocalExpanded] = useState(false)
  const [resultPayloadExpanded, setResultPayloadExpanded] = useState(false)
  const [showAllSearchSources, setShowAllSearchSources] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded

  const toolConfig = NATIVE_TOOL_CONFIG[block.toolName] || DEFAULT_TOOL_CONFIG
  const Icon = toolConfig.icon

  // Provider label mapping
  const providerLabels: Record<string, string> = {
    claude: 'Claude',
    openai: 'OpenAI',
    gemini: 'Gemini',
    anthropic: 'Claude',
  }
  const providerLabel = providerLabels[block.provider || ''] || block.provider

  // Render search results (web_search, google_search, google_maps)
  const renderSearchResults = (): ReactNode => {
    const sourceData = (block.result || block.data || {}) as SourceData
    const groundingChunks = sourceData.grounding_chunks || sourceData.groundingChunks || []
    const groundingSupports = sourceData.grounding_supports || sourceData.groundingSupports || []
    const action = sourceData.action || {}
    const regularResults = [
      ...(sourceData.results || []),
      ...(sourceData.web_search_results || []),
      ...(sourceData.sources || []),
      ...(action.sources || []),
    ]
    const queries = uniqueStrings([
      ...normalizeStringList(sourceData.web_search_queries),
      ...normalizeStringList(sourceData.webSearchQueries),
      ...normalizeStringList(sourceData.queries),
      ...normalizeStringList(action.queries),
      ...(typeof action.query === 'string' && action.query.trim() ? [action.query.trim()] : []),
    ])
    const actionLabel = formatWebSearchActionType(action.type)
    const widgetToken =
      sourceData.googleMapsWidgetContextToken || sourceData.google_maps_widget_context_token

    // Extract URLs from grounding_chunks (Gemini format)
    const extractedSources: SearchResult[] = groundingChunks
      .map((chunk) => {
        const web =
          chunk.maps ||
          chunk.web ||
          (chunk.retrievedContext?.uri
            ? { uri: chunk.retrievedContext?.uri, title: chunk.retrievedContext?.title }
            : null)
        if (web?.uri) {
          return { url: web.uri, title: web.title || web.uri }
        }
        return null
      })
      .filter((s) => s !== null) as SearchResult[]

    // Combine all sources (deduplicated)
    const allResults: SearchResult[] = [...regularResults]
    const seenUrls = new Set(allResults.map((r) => r.url))
    extractedSources.forEach((src) => {
      if (!seenUrls.has(src.url)) {
        allResults.push(src)
        seenUrls.add(src.url)
      }
    })

    // Extract grounding supports info
    const supportSegments = groundingSupports
      .slice(0, 3)
      .map((support, idx) => {
        const segmentText = support.segment?.text || ''
        return segmentText ? { text: segmentText.substring(0, 100), idx } : null
      })
      .filter((s): s is { text: string; idx: number } => s !== null)

    if (allResults.length === 0 && queries.length === 0 && supportSegments.length === 0 && !widgetToken) {
      return null
    }

    const visibleResults = showAllSearchSources ? allResults : allResults.slice(0, 5)
    const hiddenResultCount = Math.max(0, allResults.length - visibleResults.length)

    return (
      <div className="mt-2 space-y-2">
        {actionLabel && (
          <div className="text-xs text-ide-muted">
            <span className="font-medium">Action:</span>{' '}
            <span className="inline-block px-1.5 py-0.5 rounded bg-ide-bg text-ide-text">
              {actionLabel}
            </span>
          </div>
        )}
        {queries.length > 0 && (
          <div className="text-xs text-ide-muted">
            <span className="font-medium">Queries:</span>{' '}
            {queries.map((q, i) => (
              <span
                key={i}
                className="inline-block px-1.5 py-0.5 rounded bg-blue-500/20 text-blue-300 mr-1 mb-1"
              >
                {q}
              </span>
            ))}
          </div>
        )}
        {allResults.length > 0 && (
          <div className="space-y-1">
            {visibleResults.map((result, idx) => (
              <a
                key={idx}
                href={result.url}
                target="_blank"
                rel="noopener noreferrer"
                className="block text-xs rounded p-1.5 transition-colors"
              >
                <div className="text-blue-400 hover:underline truncate">
                  {result.title || result.url}
                </div>
                {result.page_age && (
                  <span className="text-ide-muted text-[10px]">{result.page_age}</span>
                )}
              </a>
            ))}
            {allResults.length > 5 && (
              <button
                type="button"
                onClick={() => setShowAllSearchSources((value) => !value)}
                className="inline-flex items-center gap-1 rounded px-1.5 py-1 text-xs font-medium text-ide-muted transition-colors hover:text-ide-text focus:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/40"
                aria-expanded={showAllSearchSources}
                aria-label={showAllSearchSources ? 'Show fewer sources' : `Show ${hiddenResultCount} more sources`}
              >
                {showAllSearchSources ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                <span>{showAllSearchSources ? 'Show fewer sources' : `Show ${hiddenResultCount} more sources`}</span>
              </button>
            )}
          </div>
        )}
        {supportSegments.length > 0 && allResults.length === 0 && (
          <div className="text-xs text-ide-muted italic">
            {supportSegments.map((s) => (
              <div key={s.idx} className="truncate">
                "{s.text}..."
              </div>
            ))}
          </div>
        )}
        {widgetToken && (
          <div className="text-xs text-ide-muted">
            Context token available for Google Maps widget rendering.
          </div>
        )}
      </div>
    )
  }

  // Render code execution result
  const renderCodeExecutionResult = (): ReactNode => {
    const execResult = (block.result || block.data || {}) as CodeExecutionResult
    const output = execResult.output
    const error = execResult.error
    const returnCode = execResult.return_code

    if (!output && !error) return null

    return (
      <div className="mt-2 space-y-2">
        {output && (
          <pre className="text-xs bg-ide-bg rounded p-2 text-green-300 max-h-48 overflow-auto whitespace-pre-wrap">
            {output}
          </pre>
        )}
        {error && (
          <pre className="text-xs rounded p-2 text-ide-error max-h-48 overflow-auto whitespace-pre-wrap">
            {error}
          </pre>
        )}
        {returnCode !== undefined && returnCode !== null && (
          <div className="text-xs text-ide-muted">
            Exit code:{' '}
            <code className={returnCode === 0 ? 'text-green-400' : 'text-red-400'}>
              {returnCode}
            </code>
          </div>
        )}
      </div>
    )
  }

  const renderImageGenerationResult = (): ReactNode => {
    const imageUrl = resolveNativeGeneratedImageUrl(block)
    if (!imageUrl) return null
    const fileName = resolveGeneratedImageFileName(imageUrl)

    return (
      <div className="mt-2 rounded-lg p-2">
        <div className="mb-2 flex flex-wrap items-center gap-1.5 text-[11px] text-ide-muted">
          <span className="h-1.5 w-1.5 rounded-full bg-[var(--status-success-text)]" />
          <span className="font-medium text-ide-text">Image ready</span>
          <span>Preview, download, or open in viewport.</span>
        </div>
        <ImageCard
          url={imageUrl}
          fileName={fileName}
          mimeType="image/png"
          alt={fileName}
          surfaceAction="preview"
          className="my-0"
          surfaceClassName="w-full"
          mediaClassName="block h-auto max-h-72 w-full object-contain"
        />
      </div>
    )
  }

  const blockData = (block.data || {}) as { query?: string; status?: unknown }
  const blockResultRecord = block.result && typeof block.result === 'object' && !Array.isArray(block.result)
    ? block.result as Record<string, unknown>
    : null
  const resultStatusToken = typeof blockResultRecord?.status === 'string'
    ? blockResultRecord.status.trim().toLowerCase()
    : (typeof blockData.status === 'string' ? blockData.status.trim().toLowerCase() : '')
  const blockStatus = typeof block.status === 'string' ? block.status : ''
  const blockError = typeof block.error === 'string' && block.error.trim() ? block.error.trim() : undefined
  const nativeToolFailed = blockStatus === 'error' ||
    resultStatusToken === 'failed' ||
    resultStatusToken === 'failure' ||
    resultStatusToken === 'error' ||
    resultStatusToken === 'incomplete' ||
    Boolean(blockError)
  const nativeToolTerminal = block.completed || blockStatus === 'completed' || nativeToolFailed

  // Render result (based on tool type)
  const renderResult = (): ReactNode => {
    if (!nativeToolTerminal || !block.result) return null

    if (['web_search', 'google_search', 'google_maps'].includes(block.toolName)) {
      return renderSearchResults()
    }

    if (block.toolName === 'code_execution') {
      return renderCodeExecutionResult()
    }

    if (block.toolName === 'image_generation') {
      const imageResult = renderImageGenerationResult()
      if (imageResult) return imageResult
    }

    const status = typeof blockResultRecord?.status === 'string' ? blockResultRecord.status : null
    const message = typeof blockResultRecord?.message === 'string'
      ? blockResultRecord.message
      : (typeof blockResultRecord?.summary === 'string' ? blockResultRecord.summary : blockError || null)
    const serialized = typeof block.result === 'string' ? block.result : JSON.stringify(block.result, null, 2)

    return (
      <div className="mt-2 space-y-1.5">
        <div className="text-[11px] text-ide-muted">
          <span className="font-medium">Native tool result</span>
          {status ? <span className="ml-2 text-ide-muted">{status}</span> : null}
        </div>
        {message ? (
          <div className="text-xs break-words">{message}</div>
        ) : null}
        <button
          type="button"
          onClick={() => setResultPayloadExpanded((prev) => !prev)}
          className="inline-flex items-center gap-1 text-[11px] text-ide-muted hover:text-ide-text"
        >
          {resultPayloadExpanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
          {resultPayloadExpanded ? 'Hide structured result' : 'Inspect structured result'}
        </button>
        {resultPayloadExpanded ? (
          <pre className="max-h-48 overflow-auto rounded-md p-2 text-[11px] text-ide-muted whitespace-pre-wrap break-words">
            {serialized}
          </pre>
        ) : null}
      </div>
    )
  }

  const isImageGeneration = block.toolName === 'image_generation' && Boolean(resolveNativeGeneratedImageUrl(block))
  const tone = nativeToolFailed ? 'failed' : nativeToolTerminal ? 'complete' : 'running'
  const processSummary = nativeToolFailed
    ? (blockError || 'failed')
    : nativeToolTerminal
    ? (isImageGeneration ? 'ready' : providerLabel || null)
    : (block.statusMessage || providerLabel || null)
  const showMetadataBadges = hasVisibleNativeToolMetadata(block)

  return (
    <InlineProcessSegment
      icon={Icon}
      label={toolConfig.label}
      summary={processSummary}
      statusLabel={!isImageGeneration && nativeToolTerminal && block.result
        ? (nativeToolFailed ? 'failed result' : 'result available')
        : null}
      expanded={expanded}
      onToggle={() => setExpanded(!expanded)}
      tone={tone}
      className={isImageGeneration ? 'chat-inline-process--domain-body' : undefined}
      ariaLabel={expanded ? `Collapse ${toolConfig.label} details` : `Expand ${toolConfig.label} details`}
    >
      {showMetadataBadges ? (
        <NativeToolMetadataBadges
          provider={block.provider}
          nativeToolProvider={block.nativeToolProvider}
          attributionProvider={block.attributionProvider}
          usageObservability={block.usageObservability}
        />
      ) : null}
      {!nativeToolTerminal && blockData.query ? (
        <InlineProcessRow icon={Search} title={blockData.query} meta="query" titleText={blockData.query} />
      ) : null}
      {isImageGeneration ? (
        <InlineProcessRow icon={Image} title="Image ready" meta="preview and download" />
      ) : null}
      {nativeToolTerminal ? renderResult() : null}
    </InlineProcessSegment>
  )
}

export default memo(DefaultStyle)
