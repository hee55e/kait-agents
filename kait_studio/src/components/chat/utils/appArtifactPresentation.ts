/**
 * What a UI app tool call actually renders.
 *
 * `ui_app` / `visualize` are `tool_call` blocks, but when the action is `manage`
 * and the block carries renderable source they do not render a tool receipt —
 * they render a standalone artifact card (an iframe preview plus install/open
 * controls). That card is a result the Owner reads and acts on, not execution
 * detail, so the conversation must show it in place instead of collapsing it
 * into a trace group.
 *
 * This module is the single owner of that decision: `AppStyle` uses it to choose
 * between the card and the receipt, and the trace grouper uses it to keep the
 * card out of the collapsed run. Duplicating the rule in either place would let
 * the two drift into a card that is drawn inside a collapsed trace.
 */

import { projectLiveArguments, type LiveArgumentSpec } from './liveToolArguments'
import { readCompactToolEnvelope } from '../contracts/compactToolEnvelope'

const OMITTED_PAYLOAD_PATTERN = /^\[omitted\s+.+\(\d+\s+chars\)\]$/i
const INLINE_OMITTED_CHARS_PATTERN = /\.\.\.\s*\d+\s+chars omitted\s*\.\.\./i

export type AppAction =
  | 'list'
  | 'manage'
  | 'list_versions'
  | 'get_version'
  | 'restore_version'
  | 'export'
  | 'screenshot'
  | 'unknown'

export type AppResult = Record<string, unknown>

/** The subset of a tool-call block this decision reads. */
export interface AppArtifactBlockLike {
  toolName?: unknown
  result?: unknown
  arguments?: unknown
  artifactData?: unknown
  partialArguments?: unknown
  status?: unknown
  completed?: unknown
  isStreaming?: unknown
  /** Block carriers (BlockData, AssistantExecutionBlock) are open records. */
  [key: string]: unknown
}

/**
 * What a UI app tool's streaming arguments mean: the action decides which face
 * to show, title/type are identity, and `code` (falling back to `content`) is
 * the body being written. Decoding is shared (liveToolArguments.ts).
 */
export const APP_LIVE_ARGUMENT_SPEC: LiveArgumentSpec = {
  // Deliberately no `app_id`: identity that feeds viewport binding must come
  // from the canonical result, not from a draft.
  headerKeys: ['action', 'title', 'artifact_type', 'type'],
  bodyKeys: ['code', 'content'],
}

export function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

export function parseResult(value: unknown): AppResult {
  let parsed: unknown = value
  if (typeof value === 'string') {
    const text = value
    try {
      parsed = JSON.parse(text)
    } catch {
      // A folded tool result is persisted as the human-facing envelope
      // (`OK <tool>` plus `key: value` lines), not JSON. Decoding it keeps a
      // receipt to one honest line instead of echoing the whole payload —
      // including a `callable_schema` blob the Owner never asked to read.
      const envelope = readCompactToolEnvelope(text)
      return envelope ? envelope as AppResult : { message: text }
    }
  }

  const record = asRecord(parsed)
  if (!record) return {}
  const nested = asRecord(record.data)
  return nested ? { ...record, ...nested } : record
}

/** True while the provider is still streaming this tool call's arguments. */
export function isLiveAppStreaming(block: AppArtifactBlockLike): boolean {
  if (block.completed === true) return false
  if (block.isStreaming === true) return true
  const status = String(block.status || '').trim().toLowerCase()
  return status === 'generating' || status === 'running'
}

export function getRenderableAppSource(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined
  const trimmed = value.trim()
  if (
    !trimmed ||
    OMITTED_PAYLOAD_PATTERN.test(trimmed) ||
    INLINE_OMITTED_CHARS_PATTERN.test(value)
  ) return undefined
  return value
}

export function normalizeAppAction(value: unknown): AppAction {
  const action = String(value || '').trim().toLowerCase()
  if (action === 'list' || action === 'manage' || action === 'list_versions' || action === 'get_version' || action === 'restore_version' || action === 'export' || action === 'screenshot') {
    return action
  }
  return 'unknown'
}

export function resolveAppAction(
  block: AppArtifactBlockLike,
  args: Record<string, unknown>,
  result: AppResult,
  hasSource: boolean,
  liveAction?: string
): AppAction {
  const toolName = String(block.toolName || '').trim().toLowerCase()
  const explicitAction = normalizeAppAction(args.action || result.action || liveAction)
  if (explicitAction !== 'unknown') return explicitAction
  if (toolName === 'manage_app' || hasSource) return 'manage'
  return 'unknown'
}

export interface AppArtifactPresentation {
  action: AppAction
  /** Renderable source resolved from artifact data, result, or arguments. */
  source?: string
  /** Body text already streamed in, before the result exists. */
  liveBody?: string
  /** Whether anything renderable exists, including a raw omitted payload marker. */
  hasVisualSource: boolean
  /** Whether this block draws the standalone artifact card instead of a receipt. */
  rendersCard: boolean
}

/**
 * Resolve how a UI app tool call presents itself.
 *
 * `rendersCard` is the contract the trace grouper depends on: when it is true the
 * block owns a visible result card and must stay in the conversation.
 */
export function resolveAppArtifactPresentation(block: AppArtifactBlockLike): AppArtifactPresentation {
  const result = parseResult(block.result)
  const args = (asRecord(block.arguments) || {}) as Record<string, unknown>
  const artifactData = (asRecord(block.artifactData) || {}) as Record<string, unknown>

  const isLiveStreaming = isLiveAppStreaming(block)
  const liveArguments = isLiveStreaming
    ? projectLiveArguments(block.partialArguments, APP_LIVE_ARGUMENT_SPEC)
    : null
  const liveBody = liveArguments?.body?.text || undefined
  const liveAction = liveArguments?.header?.action

  const source =
    getRenderableAppSource(artifactData.content) ||
    getRenderableAppSource(result.code) ||
    getRenderableAppSource(args.code) ||
    getRenderableAppSource(args.content)

  // `hasSource` for action inference stays renderable-source-only: an omitted
  // payload marker must not promote an unknown action to `manage`.
  const action = resolveAppAction(block, args, result, Boolean(source || liveBody), liveAction)
  const hasVisualSource = Boolean(source || artifactData.content || liveBody)

  return {
    action,
    source,
    liveBody,
    hasVisualSource,
    rendersCard: action === 'manage' && hasVisualSource,
  }
}
