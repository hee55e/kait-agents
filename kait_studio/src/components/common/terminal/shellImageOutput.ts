export interface ShellImageOutput {
  imageUrl: string
  mediaType?: string
  source?: string
  protocols: string[]
  resizeOperation: 'resizeShellImageOutput'
  intrinsicWidthPx: number | null
  intrinsicHeightPx: number | null
  alt: string
}

export interface ShellImageResizeInput {
  intrinsicWidthPx?: number | null
  intrinsicHeightPx?: number | null
  viewportWidthPx: number
  viewportHeightPx?: number | null
  maxWidthPx?: number | null
  maxHeightPx?: number | null
  minWidthPx?: number | null
}

export interface ShellImageResizeResult {
  widthPx: number
  heightPx: number | null
  scale: number | null
  resized: boolean
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function asString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value : null
}

function asNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value) && value > 0) return value
  if (typeof value === 'string' && value.trim()) {
    const parsed = Number(value)
    if (Number.isFinite(parsed) && parsed > 0) return parsed
  }
  return null
}

function clampPositive(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(Math.round(value), Math.max(min, Math.round(max))))
}

export function resizeShellImageOutput({
  intrinsicWidthPx,
  intrinsicHeightPx,
  viewportWidthPx,
  viewportHeightPx = null,
  maxWidthPx = null,
  maxHeightPx = null,
  minWidthPx = 120,
}: ShellImageResizeInput): ShellImageResizeResult {
  const viewportWidth = Math.max(1, Math.floor(viewportWidthPx || 1))
  const widthLimit = Math.max(1, Math.floor(maxWidthPx || viewportWidth))
  const effectiveMaxWidth = Math.max(1, Math.min(viewportWidth, widthLimit))
  const heightLimit = Math.max(1, Math.floor(maxHeightPx || viewportHeightPx || 320))
  const minWidth = Math.max(1, Math.min(Math.floor(minWidthPx || 1), effectiveMaxWidth))
  const width = asNumber(intrinsicWidthPx)
  const height = asNumber(intrinsicHeightPx)

  if (!width || !height) {
    return {
      widthPx: clampPositive(effectiveMaxWidth, minWidth, effectiveMaxWidth),
      heightPx: null,
      scale: null,
      resized: false,
    }
  }

  const widthScale = Math.min(1, effectiveMaxWidth / width)
  const heightScale = Math.min(1, heightLimit / height)
  const scale = Math.min(widthScale, heightScale)
  const nextWidth = clampPositive(width * scale, minWidth, effectiveMaxWidth)
  const nextHeight = clampPositive(height * scale, 1, heightLimit)

  return {
    widthPx: nextWidth,
    heightPx: nextHeight,
    scale,
    resized: scale < 0.999,
  }
}

function resolveFinalOutputImageUrl(finalOutput: unknown): string | null {
  if (!Array.isArray(finalOutput)) return null
  for (const item of finalOutput) {
    if (!isRecord(item)) continue
    const directUrl = asString(item.url) || asString(item.file_url) || asString(item.asset_url)
    if (directUrl) return directUrl
    const imageUrl = isRecord(item.image_url) ? asString(item.image_url.url) : null
    if (imageUrl) return imageUrl
  }
  return null
}

function resolveProtocolNames(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  const protocols = new Set<string>()
  value.forEach((item) => {
    if (typeof item === 'string' && item.trim()) {
      protocols.add(item.trim())
      return
    }
    if (isRecord(item)) {
      const name = asString(item.name) || asString(item.protocol)
      if (name) protocols.add(name)
    }
  })
  return [...protocols]
}

export function resolveShellImageOutput(payload: unknown): ShellImageOutput | null {
  if (!isRecord(payload)) return null

  const terminalImage = isRecord(payload.terminal_image) ? payload.terminal_image : null
  const imageUrl =
    resolveFinalOutputImageUrl(payload.final_output) ||
    (terminalImage && isRecord(terminalImage.image_url) ? asString(terminalImage.image_url.url) : null) ||
    (terminalImage ? asString(terminalImage.url) : null)

  if (!imageUrl) return null

  const mediaType =
    (terminalImage ? asString(terminalImage.media_type) : null) ||
    asString(payload.image_media_type) ||
    undefined
  const source =
    (terminalImage ? asString(terminalImage.source) : null) ||
    asString(payload.image_source) ||
    undefined
  const protocols = resolveProtocolNames(terminalImage?.protocols)
  const intrinsicWidthPx =
    asNumber(terminalImage?.intrinsic_width_px) ??
    asNumber(terminalImage?.width_px) ??
    asNumber(payload.image_width_px)
  const intrinsicHeightPx =
    asNumber(terminalImage?.intrinsic_height_px) ??
    asNumber(terminalImage?.height_px) ??
    asNumber(payload.image_height_px)
  const resizeOperation = terminalImage?.resize_operation === 'resizeShellImageOutput'
    ? 'resizeShellImageOutput'
    : 'resizeShellImageOutput'

  return {
    imageUrl,
    mediaType,
    source,
    protocols: protocols.length > 0 ? protocols : ['html_img'],
    resizeOperation,
    intrinsicWidthPx,
    intrinsicHeightPx,
    alt: mediaType ? `Shell image output (${mediaType})` : 'Shell image output',
  }
}

export function isShellImageSummaryText(text: string): boolean {
  return /^\s*\[Image (?:file )?output detected/i.test(text || '')
}
