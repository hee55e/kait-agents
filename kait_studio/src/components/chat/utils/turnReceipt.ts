import {
  mergeUnifiedDiffStats,
  normalizeDiffBlock,
  shellDiffEvidenceStats,
  type NormalizedDiffFile,
  type NormalizedDiffPayload,
  type ShellDiffEvidence,
  type UnifiedDiffStats,
} from '../../../utils/diff'
import { resolveCorpusAction, type CorpusAction } from '../../../utils/corpusTool'
import { isCommandRunnerToolName, normalizeCommandRunnerToolName } from './commandRunnerTools'

export type TurnReceiptStatus = 'passed' | 'failed' | 'running' | 'unknown'

export interface TurnReceiptBlockLike {
  type?: unknown
  toolName?: unknown
  arguments?: unknown
  toolArgs?: unknown
  result?: unknown
  completed?: unknown
  error?: unknown
  status?: unknown
  callId?: unknown
  commandId?: unknown
  data?: unknown
  savedImages?: unknown
  savedVideos?: unknown
  savedAudios?: unknown
  artifactData?: unknown
  rawSegment?: unknown
  slots?: unknown
  blocks?: unknown
  [key: string]: unknown
}

export interface TurnReceiptFileDiffPreview {
  id: string
  diff: string
  operation: NormalizedDiffPayload['operation']
  replacements: number | null
  stats: UnifiedDiffStats
  evidenceSource?: 'filesystem' | 'console'
  command?: string | null
}

export interface TurnReceiptFileChange {
  id: string
  path: string | null
  operation: NormalizedDiffPayload['operation']
  operations: NormalizedDiffPayload['operation'][]
  editPasses: number
  replacements: number | null
  stats: UnifiedDiffStats
  diffPreviews: TurnReceiptFileDiffPreview[]
  evidenceSource?: 'filesystem' | 'console'
  command?: string | null
}

interface TurnReceiptFileAccumulator extends TurnReceiptFileChange {
  diffFingerprints: Set<string>
}

export interface TurnReceiptDiffSummary extends UnifiedDiffStats {
  fileCount: number
  editPassCount: number
  replacements: number | null
  files: TurnReceiptFileChange[]
}

export interface TurnReceiptCorpusChange {
  id: string
  action: CorpusAction
  path: string | null
}

export interface TurnReceiptArtifact {
  id: string
  kind: 'image' | 'video' | 'audio' | 'artifact' | 'asset'
  label: string
  url?: string
  source?: 'gallery' | 'artifact'
}

export interface TurnReceiptVerification {
  id: string
  label: string
  status: TurnReceiptStatus
  exitCode: number | null
  command: string | null
}

export interface TurnReceiptToolRun {
  id: string
  toolName: string
  label: string
  status: TurnReceiptStatus
}

export interface TurnReceiptModel {
  id: string
  diff: TurnReceiptDiffSummary | null
  corpusChanges: TurnReceiptCorpusChange[]
  artifacts: TurnReceiptArtifact[]
  verifications: TurnReceiptVerification[]
  toolRuns: TurnReceiptToolRun[]
  totals: {
    changedFiles: number
    corpusChanges: number
    artifacts: number
    verifications: number
    tools: number
    failures: number
  }
}

export interface BuildTurnReceiptInput {
  blocks?: unknown[] | null
  metadata?: Record<string, unknown> | null
  finalized?: boolean
}

const MUTATING_CORPUS_ACTIONS = new Set<CorpusAction>(['write', 'patch', 'delete', 'context_projection'])
const VERIFICATION_COMMAND_PATTERN = /\b(type-?check|tsc|vitest|jest|test|pytest|lint|build|check|playwright|npm\s+run\s+(?:type-check|test|build|lint|check)|pnpm\s+(?:type-check|test|build|lint|check)|yarn\s+(?:type-check|test|build|lint|check))\b/i
const DIFF_COMMAND_PATTERN = /\b(?:git\s+(?:--no-pager\s+)?diff|diff\s+(?:-[\w-]+\s+)*-[uU]\b|diff\s+(?:-[\w-]+\s+)*--unified\b)/i
const TOOL_BLOCK_TYPES = new Set(['tool_call', 'native_tool_call'])

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function asBlock(value: unknown): TurnReceiptBlockLike | null {
  return isRecord(value) ? value as TurnReceiptBlockLike : null
}

function toText(value: unknown): string | null {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed.length > 0 ? trimmed : null
  }
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return null
}

function toNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim()) {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : null
  }
  return null
}

function parseJsonRecord(value: unknown): Record<string, unknown> | null {
  if (isRecord(value)) return value
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  if (!trimmed || (!trimmed.startsWith('{') && !trimmed.startsWith('['))) return null

  try {
    const parsed = JSON.parse(trimmed) as unknown
    return isRecord(parsed) ? parsed : null
  } catch {
    return null
  }
}

function unwrapPayload(value: unknown): Record<string, unknown> | null {
  const parsed = parseJsonRecord(value)
  if (!parsed) return null
  if (isRecord(parsed.data)) return { ...parsed, ...parsed.data }
  if (isRecord(parsed.result)) return { ...parsed, ...parsed.result }
  return parsed
}

function readArgs(block: TurnReceiptBlockLike): Record<string, unknown> | undefined {
  const direct = parseJsonRecord(block.arguments) || parseJsonRecord(block.toolArgs)
  if (direct) return direct

  const data = parseJsonRecord(block.data)
  if (data) {
    const nested = parseJsonRecord(data.arguments) || parseJsonRecord(data.tool_args) || parseJsonRecord(data.input)
    if (nested) return nested
    return data
  }

  return undefined
}

function readToolName(block: TurnReceiptBlockLike): string {
  const direct = toText(block.toolName)
  if (direct) return direct

  const data = parseJsonRecord(block.data)
  return (
    toText(data?.toolName) ||
    toText(data?.tool_name) ||
    toText(data?.name) ||
    toText(block.providerNativeToolName) ||
    toText(block.provider_native_tool_name) ||
    'tool'
  )
}

function readCallIdentity(block: TurnReceiptBlockLike, index: number): string {
  return (
    toText(block.callId) ||
    toText(block.call_id) ||
    toText(block.commandId) ||
    toText(block.command_id) ||
    `tool-${index}`
  )
}

function normalizeReceiptPath(path: string | null): string | null {
  if (!path) return null
  const normalized = path.trim().replace(/\\/g, '/').replace(/^([ab])\//, '')
  return normalized.length > 0 ? normalized : null
}

function buildDiffFingerprint(file: NormalizedDiffFile): string {
  return `${file.path || ''}|${file.diff.slice(0, 120)}|${file.diff.length}`
}

function mergeReplacementCount(current: number | null, next: number | null): number | null {
  if (current === null && next === null) return null
  return (current || 0) + (next || 0)
}

function pushUniqueOperation(
  operations: NormalizedDiffPayload['operation'][],
  operation: NormalizedDiffPayload['operation']
): NormalizedDiffPayload['operation'][] {
  return operations.includes(operation) ? operations : [...operations, operation]
}

function emptyDiffStats(): UnifiedDiffStats {
  return { added: 0, removed: 0, hunks: 0, diffChars: 0 }
}

function buildFileDiffPreview(input: {
  id: string
  diff?: string | null
  operation: NormalizedDiffPayload['operation']
  replacements: number | null
  stats: UnifiedDiffStats
  evidenceSource?: 'filesystem' | 'console'
  command?: string | null
}): TurnReceiptFileDiffPreview | null {
  if (typeof input.diff !== 'string' || input.diff.trim().length === 0) return null
  return {
    id: input.id,
    diff: input.diff,
    operation: input.operation,
    replacements: input.replacements,
    stats: input.stats,
    evidenceSource: input.evidenceSource,
    command: input.command || null,
  }
}

function upsertFileChange(
  fileMap: Map<string, TurnReceiptFileAccumulator>,
  input: {
    path: string
    operation: NormalizedDiffPayload['operation']
    replacements: number | null
    stats: UnifiedDiffStats
    fingerprint: string
    diff?: string | null
    diffId?: string | null
    evidenceSource?: 'filesystem' | 'console'
    command?: string | null
  }
): void {
  const key = `path:${input.path.toLowerCase()}`
  const existing = fileMap.get(key)

  const diffPreview = buildFileDiffPreview({
    id: input.diffId || `${input.fingerprint}:diff`,
    diff: input.diff,
    operation: input.operation,
    replacements: input.replacements,
    stats: input.stats,
    evidenceSource: input.evidenceSource,
    command: input.command,
  })

  if (existing) {
    if (existing.diffFingerprints.has(input.fingerprint)) return
    existing.diffFingerprints.add(input.fingerprint)
    existing.operation = input.operation
    existing.operations = pushUniqueOperation(existing.operations, input.operation)
    existing.editPasses += 1
    existing.replacements = mergeReplacementCount(existing.replacements, input.replacements)
    existing.evidenceSource = existing.evidenceSource || input.evidenceSource || 'filesystem'
    existing.command = existing.command || input.command || null
    existing.stats = mergeUnifiedDiffStats([existing.stats, input.stats])
    if (diffPreview) existing.diffPreviews.push(diffPreview)
    return
  }

  fileMap.set(key, {
    id: `file:${input.path}`,
    path: input.path,
    operation: input.operation,
    operations: [input.operation],
    editPasses: 1,
    replacements: input.replacements,
    stats: input.stats,
    diffPreviews: diffPreview ? [diffPreview] : [],
    evidenceSource: input.evidenceSource || 'filesystem',
    command: input.command || null,
    diffFingerprints: new Set([input.fingerprint]),
  })
}

function readCommandText(args: Record<string, unknown> | undefined, payload: Record<string, unknown> | null): string | null {
  return (
    toText(args?.command) ||
    toText(args?.script_text) ||
    toText(payload?.command) ||
    toText(payload?.script_text) ||
    null
  )
}

function collectBlocks(values: unknown[] | null | undefined): TurnReceiptBlockLike[] {
  if (!Array.isArray(values)) return []
  const output: TurnReceiptBlockLike[] = []

  const visit = (value: unknown): void => {
    const block = asBlock(value)
    if (!block) return
    output.push(block)

    if (Array.isArray(block.slots)) {
      block.slots.forEach((slot) => {
        if (isRecord(slot) && Array.isArray(slot.blocks)) {
          slot.blocks.forEach(visit)
        }
      })
    }

    if (Array.isArray(block.blocks)) {
      block.blocks.forEach(visit)
    }
  }

  values.forEach(visit)
  return output
}

function isToolBlock(block: TurnReceiptBlockLike): boolean {
  const type = toText(block.type)?.toLowerCase() || ''
  if (TOOL_BLOCK_TYPES.has(type)) return true
  if (readToolName(block) !== 'tool' && ('result' in block || 'arguments' in block || 'toolArgs' in block)) return true
  return false
}

function isRunningStatus(statusText: string): boolean {
  return statusText === 'running' || statusText === 'generating' || statusText === 'pending' || statusText === 'in_progress'
}

function resolveStatus(
  block: TurnReceiptBlockLike,
  payload: Record<string, unknown> | null,
  options?: { finalized?: boolean }
): TurnReceiptStatus {
  const statusText = (toText(block.status) || toText(payload?.status) || '').toLowerCase()
  const errorText = toText(block.error) || toText(payload?.error) || toText(payload?.error_message)
  const commandSuccess = payload?.command_success
  const success = payload?.success ?? payload?.ok
  const exitCode = toNumber(payload?.exit_code) ?? toNumber(payload?.returncode)

  if (errorText) return 'failed'
  if (statusText === 'error' || statusText === 'failed' || statusText === 'failure') return 'failed'
  if (commandSuccess === false || success === false) return 'failed'
  if (exitCode !== null && exitCode !== 0) return 'failed'
  if (commandSuccess === true || success === true || exitCode === 0) return 'passed'
  if (statusText === 'completed' || statusText === 'complete' || statusText === 'done' || statusText === 'success') return 'passed'
  if (isRunningStatus(statusText) || block.completed === false) {
    return options?.finalized ? 'unknown' : 'running'
  }
  if (block.completed === true) return 'passed'
  return 'unknown'
}

function readCommand(args: Record<string, unknown> | undefined, payload: Record<string, unknown> | null): string | null {
  return (
    toText(args?.command) ||
    toText(args?.script_text) ||
    toText(args?.script) ||
    toText(payload?.command) ||
    toText(payload?.script_text) ||
    toText(payload?.script) ||
    null
  )
}

function summarizeCommand(command: string | null, fallback: string): string {
  if (!command) return fallback
  const firstLine = command.split('\n').map((part) => part.trim()).find(Boolean) || command.trim()
  if (firstLine.length <= 86) return firstLine
  return `${firstLine.slice(0, 83).trimEnd()}...`
}

function buildToolLabel(toolName: string, args: Record<string, unknown> | undefined, payload: Record<string, unknown> | null): string {
  const command = readCommand(args, payload)
  if (command) return summarizeCommand(command, toolName)

  const action = toText(args?.action) || toText(payload?.action) || toText(payload?.operation)
  const path = toText(args?.path) || toText(payload?.path) || toText(payload?.file_path)
  if (action && path) return `${toolName}:${action} ${path}`
  if (path) return `${toolName} ${path}`
  if (action) return `${toolName}:${action}`
  return toolName
}

function buildVerification(
  id: string,
  toolName: string,
  args: Record<string, unknown> | undefined,
  payload: Record<string, unknown> | null,
  status: TurnReceiptStatus
): TurnReceiptVerification | null {
  const command = readCommand(args, payload)
  const normalizedToolName = normalizeCommandRunnerToolName(toolName)
  if (!isCommandRunnerToolName(normalizedToolName)) return null
  if (!command || !VERIFICATION_COMMAND_PATTERN.test(command)) return null

  return {
    id,
    label: summarizeCommand(command, 'Verification'),
    status,
    exitCode: toNumber(payload?.exit_code) ?? toNumber(payload?.returncode),
    command,
  }
}

function collectDiffFiles(
  id: string,
  block: TurnReceiptBlockLike,
  fileMap: Map<string, TurnReceiptFileAccumulator>
): void {
  const normalized = normalizeDiffBlock({ result: block.result })
  if (!normalized.canonical || normalized.canonical.dry_run) return

  normalized.files.forEach((file: NormalizedDiffFile) => {
    const path = normalizeReceiptPath(file.path)
    if (!path) return

    const fingerprint = buildDiffFingerprint({ ...file, path })
    upsertFileChange(fileMap, {
      path,
      operation: normalized.operation,
      replacements: file.replacements,
      stats: file.stats,
      fingerprint,
      diff: file.diff,
      diffId: `${id}:${file.id}`,
      evidenceSource: 'filesystem',
      command: null,
    })
  })
}

function getShellDiffEvidence(payload: Record<string, unknown> | null): ShellDiffEvidence | null {
  const shellUi = isRecord(payload?.shell_ui) ? payload.shell_ui : null
  const evidence = isRecord(shellUi?.diff_evidence) ? (shellUi.diff_evidence as ShellDiffEvidence) : null
  return shellDiffEvidenceStats(evidence) ? evidence : null
}

function collectConsoleDiffEvidence(
  id: string,
  toolName: string,
  args: Record<string, unknown> | undefined,
  payload: Record<string, unknown> | null,
  fileMap: Map<string, TurnReceiptFileAccumulator>
): void {
  if (!isCommandRunnerToolName(normalizeCommandRunnerToolName(toolName))) return

  const command = readCommandText(args, payload)
  if (!command || !DIFF_COMMAND_PATTERN.test(command)) return

  const evidence = getShellDiffEvidence(payload)
  if (!evidence?.files?.length) return

  evidence.files.forEach((file, index) => {
    const stats = shellDiffEvidenceStats({ stats: file.stats })
    if (!stats) return
    const path = file.path || `console:${summarizeCommand(command, 'diff')}`
    const key = `console:${path.toLowerCase()}:${id}:${index}`
    if (fileMap.has(key)) return
    const fingerprint = `console-evidence|${id}|${index}|${path}|${stats.added}|${stats.removed}|${stats.hunks}`
    const preview = buildFileDiffPreview({
      id: `console-diff-preview:${id}:${index}`,
      diff: file.diff_preview,
      operation: 'edit_file',
      replacements: null,
      stats,
      evidenceSource: 'console',
      command: evidence.command || command,
    })
    fileMap.set(key, {
      id: `console-diff:${id}:${index}`,
      path,
      operation: 'edit_file',
      operations: ['edit_file'],
      editPasses: 1,
      replacements: null,
      stats,
      diffPreviews: preview ? [preview] : [],
      evidenceSource: 'console',
      command: evidence.command || command,
      diffFingerprints: new Set([fingerprint]),
    })
  })
}

function resolveCorpusPath(args: Record<string, unknown> | undefined, payload: Record<string, unknown> | null): string | null {
  const direct = toText(args?.path) || toText(args?.path_prefix) || toText(payload?.path) || toText(payload?.path_prefix)
  if (direct) return direct

  const paths = args?.paths || payload?.paths
  if (Array.isArray(paths) && paths.length > 0) {
    const first = paths[0]
    if (typeof first === 'string') return first
    if (isRecord(first)) return toText(first.path)
  }

  return null
}

function pushCorpusChange(
  id: string,
  toolName: string,
  args: Record<string, unknown> | undefined,
  payload: Record<string, unknown> | null,
  result: unknown,
  corpusChanges: TurnReceiptCorpusChange[],
  seen: Set<string>
): void {
  const action = resolveCorpusAction({
    toolName,
    argumentsValue: args,
    resultValue: result,
  })
  if (!action || !MUTATING_CORPUS_ACTIONS.has(action)) return

  const path = resolveCorpusPath(args, payload)
  const key = `${action}:${path || id}`
  if (seen.has(key)) return
  seen.add(key)
  corpusChanges.push({ id, action, path })
}

function savedMediaUrl(item: Record<string, unknown>, kind: TurnReceiptArtifact['kind']): string | null {
  const imageId = toText(item.image_id) || toText(item.imageId)
  const videoId = toText(item.video_id) || toText(item.videoId)
  const audioId = toText(item.audio_id) || toText(item.audioId)
  const assetId = toText(item.asset_id) || toText(item.assetId) || toText(item.id)

  if (kind === 'image' && (imageId || assetId)) return `/api/v1/image-search/assets/${encodeURIComponent(imageId || assetId || '')}`
  if (kind === 'video' && (videoId || assetId)) return `/api/v1/video-search/assets/${encodeURIComponent(videoId || assetId || '')}`
  if (kind === 'audio' && (audioId || assetId)) return `/api/v1/audio-search/assets/${encodeURIComponent(audioId || assetId || '')}`
  return null
}

function readMediaLabel(item: unknown, fallback: string, kind: TurnReceiptArtifact['kind']): { label: string; url?: string } {
  if (typeof item === 'string') {
    const label = item.split(/[\\/]/).filter(Boolean).pop() || fallback
    return { label, url: item }
  }
  if (!isRecord(item)) return { label: fallback }
  const url = savedMediaUrl(item, kind)
    || toText(item.url)
    || toText(item.asset_url)
    || toText(item.assetUrl)
    || toText(item.file_url)
    || toText(item.fileUrl)
    || toText(item.public_url)
    || toText(item.publicUrl)
    || toText(item.preview_url)
    || toText(item.previewUrl)
    || toText(item.path)
    || undefined
  const label = toText(item.name) || toText(item.filename) || toText(item.file_name) || toText(item.title) || (url ? (url.split(/[\\/]/).filter(Boolean).pop() || fallback) : fallback)
  return { label, url }
}

function pushMediaList(
  list: unknown,
  kind: TurnReceiptArtifact['kind'],
  artifacts: TurnReceiptArtifact[],
  seen: Set<string>,
  prefix: string,
  source: TurnReceiptArtifact['source'] = 'artifact'
): void {
  if (!Array.isArray(list)) return
  list.forEach((item, index) => {
    const { label, url } = readMediaLabel(item, `${kind} ${index + 1}`, kind)
    const key = `${kind}:${url || label}`
    if (seen.has(key)) return
    seen.add(key)
    artifacts.push({ id: `${prefix}-${kind}-${index}`, kind, label, url, source })
  })
}

function pushArtifactData(
  value: unknown,
  artifacts: TurnReceiptArtifact[],
  seen: Set<string>,
  prefix: string
): void {
  const data = parseJsonRecord(value)
  if (!data) return
  const url = toText(data.url) || toText(data.path) || toText(data.asset_url) || undefined
  const label = toText(data.title) || toText(data.name) || toText(data.filename) || toText(data.path) || 'artifact'
  const key = `artifact:${url || label}`
  if (seen.has(key)) return
  seen.add(key)
  artifacts.push({ id: `${prefix}-artifact`, kind: 'artifact', label, url, source: 'artifact' })
}

function collectArtifacts(
  block: TurnReceiptBlockLike,
  payload: Record<string, unknown> | null,
  artifacts: TurnReceiptArtifact[],
  seen: Set<string>,
  prefix: string
): void {
  pushMediaList(block.savedImages, 'image', artifacts, seen, prefix, 'gallery')
  pushMediaList(block.savedVideos, 'video', artifacts, seen, prefix, 'gallery')
  pushMediaList(block.savedAudios, 'audio', artifacts, seen, prefix, 'gallery')
  pushArtifactData(block.artifactData, artifacts, seen, prefix)

  pushMediaList(payload?.saved_images, 'image', artifacts, seen, `${prefix}-payload`, 'gallery')
  pushMediaList(payload?.saved_videos, 'video', artifacts, seen, `${prefix}-payload`, 'gallery')
  pushMediaList(payload?.saved_audios, 'audio', artifacts, seen, `${prefix}-payload`, 'gallery')
  pushMediaList(payload?.assets, 'asset', artifacts, seen, `${prefix}-payload`)
  pushArtifactData(payload?.artifact_data, artifacts, seen, `${prefix}-payload`)
}

function buildDiffSummary(fileMap: Map<string, TurnReceiptFileAccumulator>): TurnReceiptDiffSummary | null {
  const files = Array.from(fileMap.values()).map(({ diffFingerprints: _diffFingerprints, ...file }) => file)
  if (files.length === 0) return null

  const aggregate = mergeUnifiedDiffStats(files.map((file) => file.stats))
  const replacementValues = files
    .map((file) => file.replacements)
    .filter((value): value is number => value !== null)

  return {
    fileCount: files.length,
    editPassCount: files.reduce((sum, file) => sum + file.editPasses, 0),
    added: aggregate.added,
    removed: aggregate.removed,
    hunks: aggregate.hunks,
    diffChars: aggregate.diffChars,
    replacements: replacementValues.length > 0
      ? replacementValues.reduce((sum, value) => sum + value, 0)
      : null,
    files,
  }
}

export function buildTurnReceipt(input: BuildTurnReceiptInput): TurnReceiptModel | null {
  const blocks = collectBlocks(input.blocks)
  if (blocks.length === 0) return null

  const fileMap = new Map<string, TurnReceiptFileAccumulator>()
  const corpusChanges: TurnReceiptCorpusChange[] = []
  const artifacts: TurnReceiptArtifact[] = []
  const verifications: TurnReceiptVerification[] = []
  const toolRuns: TurnReceiptToolRun[] = []
  const seenCorpus = new Set<string>()
  const seenArtifacts = new Set<string>()
  const seenVerification = new Set<string>()

  blocks.forEach((block, index) => {
    if (!isToolBlock(block)) return

    const toolName = readToolName(block)
    const args = readArgs(block)
    const payload = unwrapPayload(block.result)
    const id = readCallIdentity(block, index)
    const status = resolveStatus(block, payload, { finalized: input.finalized })
    const label = buildToolLabel(toolName, args, payload)

    toolRuns.push({ id, toolName, label, status })
    collectDiffFiles(id, block, fileMap)
    collectConsoleDiffEvidence(id, toolName, args, payload, fileMap)
    pushCorpusChange(id, toolName, args, payload, block.result, corpusChanges, seenCorpus)
    collectArtifacts(block, payload, artifacts, seenArtifacts, id)

    const verification = buildVerification(id, toolName, args, payload, status)
    if (verification && !seenVerification.has(verification.id)) {
      seenVerification.add(verification.id)
      verifications.push(verification)
    }
  })

  const diff = buildDiffSummary(fileMap)
  const failedToolIds = new Set(toolRuns
    .filter((item) => item.status === 'failed')
    .map((item) => item.id))
  verifications.forEach((item) => {
    if (item.status === 'failed') failedToolIds.add(item.id)
  })
  const failures = failedToolIds.size

  const hasMeaningfulReceipt = Boolean(
    diff ||
    corpusChanges.length > 0 ||
    artifacts.length > 0 ||
    verifications.length > 0 ||
    toolRuns.length > 0
  )

  if (!hasMeaningfulReceipt) return null

  return {
    id: toText(input.metadata?.turn_id) || toText(input.metadata?.execution_id) || 'turn-receipt',
    diff,
    corpusChanges,
    artifacts,
    verifications,
    toolRuns,
    totals: {
      changedFiles: diff?.fileCount || 0,
      corpusChanges: corpusChanges.length,
      artifacts: artifacts.length,
      verifications: verifications.length,
      tools: toolRuns.length,
      failures,
    },
  }
}
