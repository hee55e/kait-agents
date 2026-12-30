import type {
  ChatBlock,
  ContentBlock,
  ParallelContainerBlock,
  ToolCallBlock,
} from '../messageHelpers'
import type { SSEEventData } from './types'
import { resolveMediaUrlForRender } from '../../../../utils/mediaUrl'
import { buildImageMarkdown, isStandaloneImageMarkdownContent } from '../imageMarkdown'

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function extractImageUrlFromData(data: SSEEventData | undefined): string | null {
  if (!data) return null

  const directImageUrl = (data as { image?: { url?: string } }).image?.url
  if (typeof directImageUrl === 'string' && directImageUrl) return directImageUrl

  const delta = data.delta
  if (!delta) return null

  const deltaImageUrl = delta.image_url?.url
  if (typeof deltaImageUrl === 'string' && deltaImageUrl) return deltaImageUrl

  const deltaImage = delta.image?.url
  if (typeof deltaImage === 'string' && deltaImage) return deltaImage

  return null
}

export function imageMarkdown(url: string): string {
  const resolved = resolveMediaUrlForRender(url)
  return buildImageMarkdown(resolved || url)
}

export function isImageMarkdownContent(content: unknown): boolean {
  return isStandaloneImageMarkdownContent(content)
}

export function hasImageMarkdownBlock(blocks: ChatBlock[], url: string): boolean {
  return blocks.some(
    (block) =>
      block.type === 'content' &&
      typeof (block as ContentBlock).content === 'string' &&
      ((block as ContentBlock).content || '').includes(url)
  )
}

export function extractAssetUrlsFromSavedMedia(
  value: unknown,
  kind: 'image' | 'video' | 'audio'
): string[] {
  if (!Array.isArray(value)) return []

  const urls: string[] = []
  for (const item of value) {
    if (typeof item === 'string') {
      if (item.trim()) urls.push(item.trim())
      continue
    }
    if (!isRecord(item)) continue

    const explicitUrl =
      (typeof item.asset_url === 'string' && item.asset_url) ||
      (typeof item.url === 'string' && item.url) ||
      (typeof item.original_url === 'string' && item.original_url) ||
      ''
    if (explicitUrl) {
      urls.push(explicitUrl)
      continue
    }

    if (kind === 'image' && typeof item.image_id === 'string' && item.image_id) {
      urls.push(`/api/v1/image-search/assets/${item.image_id}`)
      continue
    }
    if (kind === 'video' && typeof item.video_id === 'string' && item.video_id) {
      urls.push(`/api/v1/video-search/assets/${item.video_id}`)
      continue
    }
    if (kind === 'audio' && typeof item.audio_id === 'string' && item.audio_id) {
      urls.push(`/api/v1/audio-search/assets/${item.audio_id}`)
    }
  }

  return Array.from(new Set(urls))
}

function buildUrlMatchTokens(url: string): string[] {
  const trimmed = String(url || '').trim()
  if (!trimmed) return []

  const tokens = new Set<string>([trimmed])
  try {
    const parsed = new URL(trimmed)
    const pathToken = `${parsed.pathname}${parsed.search}${parsed.hash}`
    if (pathToken) tokens.add(pathToken)
  } catch {
    // Relative URL - keep as is.
  }
  return Array.from(tokens)
}

export function hasToolMediaUrl(blocks: ChatBlock[], url: string): boolean {
  const tokens = buildUrlMatchTokens(url)
  if (tokens.length === 0) return false

  for (const block of blocks) {
    if (block.type !== 'tool_call') continue
    const toolBlock = block as ToolCallBlock
    const imageUrls = extractAssetUrlsFromSavedMedia(toolBlock.savedImages, 'image')
    const videoUrls = extractAssetUrlsFromSavedMedia(toolBlock.savedVideos, 'video')
    const audioUrls = extractAssetUrlsFromSavedMedia((toolBlock as ToolCallBlock & { savedAudios?: unknown }).savedAudios, 'audio')
    const candidates = [...imageUrls, ...videoUrls, ...audioUrls]
    if (candidates.length === 0) continue

    for (const candidate of candidates) {
      const candidateTokens = buildUrlMatchTokens(candidate)
      if (candidateTokens.some((token) => tokens.includes(token))) {
        return true
      }
    }
  }

  return false
}

export function removeImageMarkdownContentDuplicates(
  blocks: ChatBlock[],
  urls: string[]
): ChatBlock[] {
  if (!Array.isArray(blocks) || blocks.length === 0 || urls.length === 0) {
    return blocks
  }

  const tokenSet = new Set<string>()
  urls.forEach((url) => {
    buildUrlMatchTokens(url).forEach((token) => tokenSet.add(token))
  })
  if (tokenSet.size === 0) return blocks

  const shouldDropContent = (content: unknown): boolean => {
    if (typeof content !== 'string') return false
    if (!/!?\[[^\]]*\]\([^)]+\)/.test(content)) return false
    for (const token of tokenSet) {
      if (token && content.includes(token)) return true
    }
    return false
  }

  return blocks.flatMap((block) => {
    if (block.type === 'content') {
      return shouldDropContent((block as ContentBlock).content) ? [] : [block]
    }

    if (block.type !== 'parallel_container') {
      return [block]
    }

    const container = block as ParallelContainerBlock
    const nextSlots = container.slots.map((slot) => ({
      ...slot,
      blocks: slot.blocks.filter((slotBlock) => {
        if (slotBlock.type !== 'content') return true
        return !shouldDropContent((slotBlock as ContentBlock).content)
      }),
    }))
    return [{ ...container, slots: nextSlots }]
  })
}
