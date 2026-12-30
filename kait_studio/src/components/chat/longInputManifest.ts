import type {
  LongInputAssetManifest,
  LongInputOffsetRange,
  LongInputProjectionPayload,
  LongInputProjectionTextRange,
} from '../../api/client'

export const LONG_INPUT_PROJECTION_PREFIX = '[KAIT_LONG_INPUT_PROJECTION]\n'

export interface ParsedLongInputMessage {
  manifest: LongInputAssetManifest
  projection: LongInputProjectionPayload
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function finiteNonNegativeInteger(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value) || !Number.isInteger(value) || value < 0) return null
  return value
}

function unicodeCodePointLength(value: string): number {
  return Array.from(value).length
}

function extractCanonicalProjectionText(content: unknown): string | null {
  if (typeof content === 'string') return content
  if (!Array.isArray(content) || content.length !== 1) return null

  const onlyPart = content[0]
  if (!isRecord(onlyPart) || onlyPart.type !== 'text' || typeof onlyPart.text !== 'string') return null
  return onlyPart.text
}

export function hasLongInputAssetMetadata(metadata: unknown): boolean {
  return isRecord(metadata) && Object.prototype.hasOwnProperty.call(metadata, 'long_input_asset')
}

function parseOffsetRanges(value: unknown): LongInputOffsetRange[] | null {
  if (!Array.isArray(value)) return null
  const ranges: LongInputOffsetRange[] = []
  for (const item of value) {
    if (!isRecord(item)) return null
    const start = finiteNonNegativeInteger(item.start)
    const end = finiteNonNegativeInteger(item.end)
    if (start === null || end === null || end <= start) return null
    ranges.push({ start, end })
  }
  return ranges
}

function parseProjectionTextRanges(value: unknown): LongInputProjectionTextRange[] | null {
  if (!Array.isArray(value)) return null
  const ranges: LongInputProjectionTextRange[] = []
  for (const item of value) {
    if (!isRecord(item) || typeof item.text !== 'string') return null
    const start = finiteNonNegativeInteger(item.start)
    const end = finiteNonNegativeInteger(item.end)
    if (start === null || end === null || end <= start || unicodeCodePointLength(item.text) !== end - start) return null
    ranges.push({ start, end, text: item.text })
  }
  return ranges
}

function sameOffsetRanges(left: LongInputOffsetRange[], right: LongInputOffsetRange[]): boolean {
  return left.length === right.length && left.every((item, index) => (
    item.start === right[index]?.start && item.end === right[index]?.end
  ))
}

function hasValidProjectionTopology(
  projectedRanges: LongInputOffsetRange[],
  omittedRanges: LongInputOffsetRange[],
  totalChars: number,
): boolean {
  if (projectedRanges.length < 1 || projectedRanges.length > 2 || omittedRanges.length > 1) return false
  if (projectedRanges[0]?.start !== 0) return false
  if (projectedRanges[projectedRanges.length - 1]?.end !== totalChars) return false
  if (projectedRanges.some((range) => range.end > totalChars)) return false

  if (projectedRanges.length === 1) {
    return omittedRanges.length === 0
  }

  const head = projectedRanges[0]
  const tail = projectedRanges[1]
  if (!head || !tail || head.end > tail.start) return false
  if (head.end === tail.start) return omittedRanges.length === 0

  const omitted = omittedRanges[0]
  return omittedRanges.length === 1
    && omitted?.start === head.end
    && omitted.end === tail.start
}

function normalizeManifestReader(value: unknown): LongInputAssetManifest['reader'] {
  if (!isRecord(value)) return undefined
  const reader: NonNullable<LongInputAssetManifest['reader']> = {}
  if (typeof value.tool === 'string') reader.tool = value.tool
  if (typeof value.availability === 'string') reader.availability = value.availability
  return Object.keys(reader).length > 0 ? reader : undefined
}

function normalizeProjectionReader(value: unknown): LongInputProjectionPayload['reader'] {
  if (!isRecord(value)) return undefined
  const reader: NonNullable<LongInputProjectionPayload['reader']> = {}
  if (typeof value.tool === 'string') reader.tool = value.tool
  if (typeof value.availability === 'string') reader.availability = value.availability
  if (typeof value.instruction === 'string') reader.instruction = value.instruction
  return Object.keys(reader).length > 0 ? reader : undefined
}

export function parseLongInputMessage(
  content: unknown,
  metadata: Record<string, unknown> | undefined,
): ParsedLongInputMessage | null {
  const projectionText = extractCanonicalProjectionText(content)
  if (projectionText === null || !metadata) return null

  const manifestRaw = metadata.long_input_asset
  if (!isRecord(manifestRaw)) return null

  let projectionRaw: unknown
  const retainedRanges = isRecord(manifestRaw.projection)
    ? parseOffsetRanges(manifestRaw.projection.projected_ranges) : null
  const retainedOmissions = isRecord(manifestRaw.projection)
    ? parseOffsetRanges(manifestRaw.projection.omitted_ranges) : null
  const isExactRetainedText = retainedRanges?.length === 1
    && retainedRanges[0]?.start === 0
    && retainedRanges[0]?.end === manifestRaw.total_chars
    && retainedOmissions?.length === 0
    && unicodeCodePointLength(projectionText) === manifestRaw.total_chars
    && new TextEncoder().encode(projectionText).length === manifestRaw.total_utf8_bytes

  if (isExactRetainedText) {
    // New input retains its original text; old messages retain their envelope.
    // Both pass the same manifest, identity and range validation below.
    projectionRaw = {
      schema: 'kait.long_input_projection.v1',
      handle: manifestRaw.handle,
      revision: manifestRaw.revision,
      total_chars: manifestRaw.total_chars,
      total_utf8_bytes: manifestRaw.total_utf8_bytes,
      projected_ranges: [{ start: 0, end: manifestRaw.total_chars, text: projectionText }],
      omitted_ranges: [],
    }
  } else {
    if (!projectionText.startsWith(LONG_INPUT_PROJECTION_PREFIX)) return null
    try {
      projectionRaw = JSON.parse(projectionText.slice(LONG_INPUT_PROJECTION_PREFIX.length))
    } catch {
      return null
    }
  }
  if (!isRecord(projectionRaw)) return null

  const manifestTotalChars = finiteNonNegativeInteger(manifestRaw.total_chars)
  const manifestTotalBytes = finiteNonNegativeInteger(manifestRaw.total_utf8_bytes)
  const manifestRevision = finiteNonNegativeInteger(manifestRaw.revision)
  const projectionTotalChars = finiteNonNegativeInteger(projectionRaw.total_chars)
  const projectionTotalBytes = finiteNonNegativeInteger(projectionRaw.total_utf8_bytes)
  const projectionRevision = finiteNonNegativeInteger(projectionRaw.revision)
  const manifestHandle = typeof manifestRaw.handle === 'string' ? manifestRaw.handle : ''
  const projectionHandle = typeof projectionRaw.handle === 'string' ? projectionRaw.handle : ''
  const handle = manifestHandle.trim()

  const manifestProjectionRaw = manifestRaw.projection
  if (!isRecord(manifestProjectionRaw)) return null
  const manifestProjectedRanges = parseOffsetRanges(manifestProjectionRaw.projected_ranges)
  const manifestOmittedRanges = parseOffsetRanges(manifestProjectionRaw.omitted_ranges)
  const projectionTextRanges = parseProjectionTextRanges(projectionRaw.projected_ranges)
  const projectionOmittedRanges = parseOffsetRanges(projectionRaw.omitted_ranges)
  if (
    manifestRaw.schema !== 'kait.long_input_asset.v1'
    || manifestRaw.state !== 'active'
    || manifestRaw.media_type !== 'text/plain'
    || manifestRaw.encoding !== 'utf-8'
    || manifestProjectionRaw.schema !== 'kait.long_input_projection.v1'
    || projectionRaw.schema !== 'kait.long_input_projection.v1'
    || !handle
    || manifestHandle !== handle
    || projectionHandle !== handle
    || manifestRevision === null
    || manifestRevision < 1
    || projectionRevision !== manifestRevision
    || manifestTotalChars === null
    || manifestTotalBytes === null
    || projectionTotalChars !== manifestTotalChars
    || projectionTotalBytes !== manifestTotalBytes
    || !manifestProjectedRanges
    || !manifestOmittedRanges
    || !projectionTextRanges
    || !projectionOmittedRanges
    || !sameOffsetRanges(manifestProjectedRanges, projectionTextRanges)
    || !sameOffsetRanges(manifestOmittedRanges, projectionOmittedRanges)
    || !hasValidProjectionTopology(manifestProjectedRanges, manifestOmittedRanges, manifestTotalChars)
  ) {
    return null
  }

  const manifest: LongInputAssetManifest = {
    schema: 'kait.long_input_asset.v1',
    handle,
    revision: manifestRevision,
    state: 'active',
    media_type: 'text/plain',
    encoding: 'utf-8',
    total_chars: manifestTotalChars,
    total_utf8_bytes: manifestTotalBytes,
    projection: {
      schema: 'kait.long_input_projection.v1',
      projected_ranges: manifestProjectedRanges,
      omitted_ranges: manifestOmittedRanges,
    },
  }
  const manifestReader = normalizeManifestReader(manifestRaw.reader)
  if (manifestReader) manifest.reader = manifestReader

  const projection: LongInputProjectionPayload = {
    schema: 'kait.long_input_projection.v1',
    handle,
    revision: projectionRevision,
    total_chars: projectionTotalChars,
    total_utf8_bytes: projectionTotalBytes,
    projected_ranges: projectionTextRanges,
    omitted_ranges: projectionOmittedRanges,
  }
  const projectionReader = normalizeProjectionReader(projectionRaw.reader)
  if (projectionReader) projection.reader = projectionReader

  return { manifest, projection }
}
