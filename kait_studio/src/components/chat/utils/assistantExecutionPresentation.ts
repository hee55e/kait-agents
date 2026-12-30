import { readManagedLoginOfferId, readManagedLoginSettlement } from '../contracts/browserAuth'
import { resolveAppArtifactPresentation } from './appArtifactPresentation'
export interface AssistantExecutionBlock {
  type?: string
  renderSlot?: string
  [key: string]: unknown
}

export type AssistantExecutionPresentationMode = 'trace' | 'none'
export type AssistantExecutionGroupPresentation = 'trace'

export interface AssistantExecutionRenderEntry {
  kind: 'block' | 'detail_group'
  key: string
  indices: number[]
  diagnostic?: 'thinking_only_completed'
  presentation?: AssistantExecutionGroupPresentation
  /** Live tool/result lane that must stay open even after later prose arrives. */
  containsActiveToolResult?: boolean
}

const DETAIL_BLOCK_TYPES = new Set([
  'thinking',
  'processor_start',
  'perception_log',
  'parallel_container',
  'tool_call',
  'native_tool_call',
  'tool_output',
  'script_result',
])

const PRIMARY_BLOCK_TYPES = new Set([
  'content',
  'error',
  'hitl_request',
  'api_response',
  'app',
  'artifact',
  'visual_block',
  'merge_result',
  'image_generation',
  'audio_generation',
  'video_generation',
])

function normalizeType(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function getRecordField(record: Record<string, unknown>, keys: string[]): Record<string, unknown> | null {
  for (const key of keys) {
    const value = record[key]
    if (isRecord(value)) return value
  }
  return null
}

function getStringField(record: Record<string, unknown>, keys: string[]): string | null {
  for (const key of keys) {
    const value = record[key]
    if (typeof value !== 'string') continue
    const trimmed = value.trim()
    if (trimmed) return trimmed
  }
  return null
}

function normalizeToolName(value: string | null): string {
  const separators = new Set(['/', '\\', '.', ':', ' ', '\t', '\n', '\r'])
  return Array.from((value || '').trim().toLowerCase())
    .map((char) => (separators.has(char) ? '_' : char))
    .join('')
}

function getToolName(block: AssistantExecutionBlock): string | null {
  const record = block as Record<string, unknown>
  return getStringField(record, [
    'toolName',
    'tool_name',
    'name',
    'tool',
    'providerNativeToolName',
    'provider_native_tool_name',
  ])
}

function getToolArguments(block: AssistantExecutionBlock): Record<string, unknown> | null {
  const record = block as Record<string, unknown>
  return getRecordField(record, ['arguments', 'toolArgs', 'tool_args', 'args', 'input', 'request'])
}

function getToolAction(block: AssistantExecutionBlock): string | null {
  const record = block as Record<string, unknown>
  const args = getToolArguments(block)
  return (
    getStringField(record, ['action', 'operation', 'kind', 'mode']) ||
    (args ? getStringField(args, ['action', 'operation', 'kind', 'mode']) : null)
  )
}

function pluralize(count: number, singular: string, plural?: string): string {
  return `${count} ${count === 1 ? singular : (plural || `${singular}s`)}`
}

function bump(counts: Map<string, number>, key: string, amount = 1): void {
  counts.set(key, (counts.get(key) || 0) + amount)
}

function isToolResultBlock(block: AssistantExecutionBlock): boolean {
  const type = normalizeType(block?.type)
  const renderSlot = normalizeType(block?.renderSlot)
  return type === 'tool_output' || renderSlot === 'tool_output'
}

function isToolInvocationBlock(block: AssistantExecutionBlock): boolean {
  if (isToolResultBlock(block)) return false
  const type = normalizeType(block?.type)
  const renderSlot = normalizeType(block?.renderSlot)
  return type === 'tool_call' || type === 'native_tool_call' || renderSlot === 'tool_call'
}

function hasVisibleToolResult(block: AssistantExecutionBlock): boolean {
  if (!isToolInvocationBlock(block) && !isToolResultBlock(block)) return false
  const record = block as Record<string, unknown>
  if (record.result !== undefined && record.result !== null) return true
  return isToolResultBlock(block) && Boolean(record.content || record.output)
}

function isShellTool(toolName: string): boolean {
  return (
    toolName === 'shell' ||
    toolName.includes('terminal') ||
    toolName.includes('command_runner') ||
    toolName.includes('run_command') ||
    toolName.includes('bash') ||
    toolName.includes('powershell')
  )
}

function isFilesystemTool(toolName: string): boolean {
  return (
    toolName.includes('file_ops') ||
    toolName.includes('filesystem') ||
    toolName.includes('read_file') ||
    toolName.includes('write_file') ||
    toolName.includes('edit_file') ||
    toolName.includes('list_file') ||
    toolName.includes('search_file') ||
    toolName.includes('discovery')
  )
}

function isFilesystemReadAction(action: string | null, toolName: string): boolean {
  if (toolName.includes('read_file') || toolName.includes('list_file') || toolName.includes('search_file')) return true
  const normalized = (action || '').trim().toLowerCase()
  return [
    'read',
    'head',
    'tail',
    'page',
    'preview',
    'stat',
    'list',
    'tree',
    'names',
    'content',
    'hybrid',
    'roots',
  ].includes(normalized)
}

function isFilesystemWriteAction(action: string | null, toolName: string): boolean {
  if (toolName.includes('write_file') || toolName.includes('edit_file')) return true
  const normalized = (action || '').trim().toLowerCase()
  return ['write', 'edit', 'move', 'copy', 'delete', 'mkdir', 'patch'].includes(normalized)
}

export function isWebResearchExecutionBlock(block: AssistantExecutionBlock): boolean {
  if (!isToolInvocationBlock(block)) return false
  const toolName = normalizeToolName(getToolName(block))
  return (
    toolName.includes('web_search') ||
    toolName.includes('google_search') ||
    toolName.includes('web_fetch') ||
    toolName.includes('x_search') ||
    toolName.includes('collections_search')
  )
}

export function isThinkingExecutionBlock(block: AssistantExecutionBlock): boolean {
  const type = normalizeType(block?.type)
  const renderSlot = normalizeType(block?.renderSlot)
  return type === 'thinking' || renderSlot === 'thinking'
}

export function isThinkingOnlyCompletedTurn(
  blocks: AssistantExecutionBlock[],
  isStreaming: boolean
): boolean {
  if (isStreaming || !Array.isArray(blocks) || blocks.length === 0) return false
  if (hasPrimaryContentBlock(blocks)) return false
  return blocks.some((block) => isThinkingExecutionBlock(block)) && blocks.every((block) => isThinkingExecutionBlock(block))
}

function countWebResearchExecutionBlocks(
  blocks: AssistantExecutionBlock[],
  indices: number[]
): number {
  let searchCount = 0
  indices.forEach((index) => {
    if (isWebResearchExecutionBlock(blocks[index])) searchCount += 1
  })
  return searchCount
}

function isContentBlock(block: AssistantExecutionBlock): boolean {
  return normalizeType(block?.type) === 'content'
}

function hasPrimaryContentBlock(blocks: AssistantExecutionBlock[]): boolean {
  return blocks.some((block) => isContentBlock(block))
}

function hasPrimaryRenderableBlock(blocks: AssistantExecutionBlock[]): boolean {
  return blocks.some((block) => PRIMARY_BLOCK_TYPES.has(normalizeType(block?.type)))
}

function isProcessorStartBlock(block: AssistantExecutionBlock): boolean {
  return normalizeType(block?.type) === 'processor_start'
}

function shouldCollapseProcessorOnlyTrace(
  blocks: AssistantExecutionBlock[],
  isStreaming: boolean
): boolean {
  if (isStreaming) return false
  if (!Array.isArray(blocks) || blocks.length === 0) return false
  return blocks.every((block) => isProcessorStartBlock(block))
}

function isDetailCandidate(block: AssistantExecutionBlock): boolean {
  const type = normalizeType(block?.type)
  if (!type) return false
  if (PRIMARY_BLOCK_TYPES.has(type)) return false
  // An Owner action or its receipt belongs in the conversation, not collapsed tool trace.
  if ((type === 'tool_call' || type === 'native_tool_call') && (
    readManagedLoginOfferId(block.toolName, block.result) || readManagedLoginSettlement(block.toolName, block.result)
  )) return false
  // A UI app call that draws its artifact card is a result the Owner reads and
  // acts on (preview, install, open), not execution detail. Collapsing it would
  // hide the very thing the call existed to produce. Calls that only return a
  // receipt (`list`, `manage` without source) stay grouped as trace.
  if ((type === 'tool_call' || type === 'native_tool_call') && resolveAppArtifactPresentation(block).rendersCard) {
    return false
  }
  if (DETAIL_BLOCK_TYPES.has(type)) return true

  const renderSlot = normalizeType(block?.renderSlot)
  if (renderSlot === 'tool_call' || renderSlot === 'tool_output' || renderSlot === 'skeleton') {
    return true
  }

  return false
}

export function isCountedExecutionDetailCandidate(block: AssistantExecutionBlock): boolean {
  if (!isDetailCandidate(block)) return false
  const type = normalizeType(block?.type)
  if (type === 'processor_start') return false
  return true
}

function countGroupedExecutionDetailLeaves(
  blocks: AssistantExecutionBlock[],
  indices: number[]
): number {
  let count = 0
  for (let i = 0; i < indices.length; i += 1) {
    if (isCountedExecutionDetailCandidate(blocks[indices[i]])) {
      count += 1
    }
  }
  return count
}

function hasToolExecutionSegment(blocks: AssistantExecutionBlock[], indices: number[]): boolean {
  return indices.some((index) => {
    const block = blocks[index]
    return isToolInvocationBlock(block) || isToolResultBlock(block)
  })
}

export function buildExecutionDetailSummary(
  blocks: AssistantExecutionBlock[],
  indices: number[]
): string {
  if (!Array.isArray(blocks) || !Array.isArray(indices) || indices.length === 0) return ''

  let countedLeafCount = 0
  let toolInvocationCount = 0
  let toolResultCount = 0
  const webResearchCount = countWebResearchExecutionBlocks(blocks, indices)
  const semanticCounts = new Map<string, number>()

  indices.forEach((index) => {
    const block = blocks[index]
    if (!isCountedExecutionDetailCandidate(block)) return

    countedLeafCount += 1
    const type = normalizeType(block?.type)
    const toolName = normalizeToolName(getToolName(block))
    const action = getToolAction(block)

    if (isThinkingExecutionBlock(block) || isWebResearchExecutionBlock(block)) {
      return
    }

    if (isToolInvocationBlock(block)) {
      toolInvocationCount += 1
      if (isShellTool(toolName)) {
        bump(semanticCounts, 'shell')
      } else if (isFilesystemTool(toolName)) {
        if (isFilesystemWriteAction(action, toolName)) bump(semanticCounts, 'filesystem writes')
        else if (isFilesystemReadAction(action, toolName)) bump(semanticCounts, 'filesystem reads')
        else bump(semanticCounts, 'filesystem ops')
      } else if (toolName.includes('browser') || toolName.includes('chromium')) {
        bump(semanticCounts, 'browser actions')
      } else if (toolName.includes('delegate')) {
        bump(semanticCounts, 'delegations')
      }
      return
    }

    if (isToolResultBlock(block)) {
      toolResultCount += 1
      return
    }

    if (type === 'perception_log') {
      bump(semanticCounts, 'cognitive logs')
      return
    }
    if (type === 'parallel_container') {
      bump(semanticCounts, 'parallel branches')
      return
    }
    if (type === 'script_result') {
      bump(semanticCounts, 'scripts')
    }
  })

  const labels: string[] = []
  if (webResearchCount > 0) labels.push(pluralize(webResearchCount, 'search', 'searches'))
  if (toolInvocationCount > 0) {
    labels.push(pluralize(toolInvocationCount, 'tool call'))
  } else if (toolResultCount > 0) {
    labels.push(pluralize(toolResultCount, 'tool result'))
  }

  const semanticLabelOrder = [
    'shell',
    'filesystem reads',
    'filesystem writes',
    'filesystem ops',
    'browser actions',
    'delegations',
    'cognitive logs',
    'parallel branches',
    'scripts',
  ]

  semanticLabelOrder.forEach((key) => {
    const count = semanticCounts.get(key) || 0
    if (!count) return
    if (key === 'shell') labels.push(pluralize(count, 'shell', 'shell'))
    else labels.push(`${count} ${key}`)
  })

  if (labels.length === 0 && countedLeafCount > 0) {
    labels.push(pluralize(countedLeafCount, 'trace event'))
  }

  return labels.slice(0, 4).join(' · ')
}

export function shouldDeferHistoricalExecutionDetailGroupMount(
  blocks: AssistantExecutionBlock[],
  isStreaming: boolean
): boolean {
  if (!Array.isArray(blocks) || blocks.length === 0) return false
  if (isStreaming) return false
  if (!hasPrimaryContentBlock(blocks)) return false

  let countedDetailCount = 0
  let hasNonThinkingDetail = false
  for (let index = 0; index < blocks.length; index += 1) {
    if (!isCountedExecutionDetailCandidate(blocks[index])) continue
    countedDetailCount += 1
    if (!isThinkingExecutionBlock(blocks[index])) hasNonThinkingDetail = true
    if (countedDetailCount >= 2 && hasNonThinkingDetail) return true
  }

  return false
}

const HISTORICAL_TOOL_ONLY_EXECUTION_DEFER_THRESHOLD = 8

export function shouldDeferHistoricalToolOnlyExecutionBlockMount(
  blocks: AssistantExecutionBlock[],
  isStreaming: boolean
): boolean {
  if (!Array.isArray(blocks) || blocks.length === 0) return false
  if (isStreaming) return false
  if (hasPrimaryRenderableBlock(blocks)) return false

  let countedDetailCount = 0
  let hasNonThinkingDetail = false
  for (let index = 0; index < blocks.length; index += 1) {
    const block = blocks[index]
    if (!isDetailCandidate(block)) return false
    if (!isCountedExecutionDetailCandidate(block)) continue

    countedDetailCount += 1
    if (!isThinkingExecutionBlock(block)) hasNonThinkingDetail = true
    if (countedDetailCount >= HISTORICAL_TOOL_ONLY_EXECUTION_DEFER_THRESHOLD && hasNonThinkingDetail) {
      return true
    }
  }

  return false
}

function buildBlockRenderEntry(index: number, renderKeys: string[]): AssistantExecutionRenderEntry {
  return {
    kind: 'block',
    key: renderKeys[index] || `block:${index}`,
    indices: [index],
  }
}

function buildRawBlockRenderEntries(
  blocks: AssistantExecutionBlock[],
  renderKeys: string[]
): AssistantExecutionRenderEntry[] {
  return blocks.map((_block, index) => buildBlockRenderEntry(index, renderKeys))
}

function buildTraceRenderEntries(
  blocks: AssistantExecutionBlock[],
  renderKeys: string[]
): AssistantExecutionRenderEntry[] {
  const entries: AssistantExecutionRenderEntry[] = []
  let index = 0

  while (index < blocks.length) {
    if (!isDetailCandidate(blocks[index])) {
      entries.push(buildBlockRenderEntry(index, renderKeys))
      index += 1
      continue
    }

    const startIndex = index
    const indices: number[] = []
    while (index < blocks.length && isDetailCandidate(blocks[index])) {
      indices.push(index)
      index += 1
    }

    // TRACE groups execution/tool segments in their original position. Thinking
    // may ride inside a neighboring trace run, but thinking-only runs remain raw
    // unless handled by the explicit diagnostic contract.
    if (!hasToolExecutionSegment(blocks, indices)) {
      indices.forEach((detailIndex) => entries.push(buildBlockRenderEntry(detailIndex, renderKeys)))
      continue
    }

    // Key is anchored on the group's start block only. A trace group is a
    // maximal run of adjacent detail blocks bounded by non-detail blocks, so
    // its start block uniquely identifies it. Appending later steps must NOT
    // change this key — otherwise React remounts AssistantExecutionDetails and
    // wipes its local expand state, collapsing a user-opened trace on every
    // step update.
    const firstKey = renderKeys[startIndex] || `trace:${startIndex}`
    entries.push({
      kind: 'detail_group',
      key: `trace:${firstKey}`,
      indices,
      presentation: 'trace',
    })
  }

  return entries
}

export function buildAssistantExecutionRenderEntries(
  blocks: AssistantExecutionBlock[],
  renderKeys: string[],
  isStreaming: boolean,
  mode: AssistantExecutionPresentationMode = 'trace'
): AssistantExecutionRenderEntry[] {
  if (!Array.isArray(blocks) || blocks.length === 0) return []

  if (mode === 'none') return buildRawBlockRenderEntries(blocks, renderKeys)

  if (isThinkingOnlyCompletedTurn(blocks, isStreaming)) {
    const indices = blocks.map((_block, index) => index)
    const firstKey = renderKeys[indices[0] ?? 0] || 'thinking-only:0'
    return [{
      kind: 'detail_group',
      key: `thinking-only:${firstKey}:${indices.length}`,
      indices,
      diagnostic: 'thinking_only_completed',
    }]
  }

  const entries = buildTraceRenderEntries(blocks, renderKeys)
  if (!isStreaming) return entries
  let latestSettledTrace = -1
  for (let entryIndex = entries.length - 1; entryIndex >= 0; entryIndex -= 1) {
    const entry = entries[entryIndex]
    if (entry.kind !== 'detail_group' || entry.presentation !== 'trace') continue
    if (!entry.indices.some((blockIndex) => hasVisibleToolResult(blocks[blockIndex]))) continue
    latestSettledTrace = entryIndex
    break
  }
  return entries.map((entry, entryIndex) => {
    if (entry.kind !== 'detail_group' || entry.presentation !== 'trace') return entry
    const settled = entry.indices.some((blockIndex) => hasVisibleToolResult(blocks[blockIndex]))
    if (!settled) return entry
    return { ...entry, containsActiveToolResult: entryIndex === latestSettledTrace }
  })
}
