import type { ViewportContextEnvelope } from '../../../../api/client'
import type { ContentPart } from '../types'
import {
  asViewportContextRecord,
  coerceViewportContextEnvelope,
} from '../../../viewport/viewportContext'

type UnknownRecord = Record<string, unknown>

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

function asRecord(value: unknown): UnknownRecord | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as UnknownRecord
}

function readNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function truncate(value: string, maxLength: number): string {
  return value.length <= maxLength ? value : `${value.slice(0, maxLength - 1)}…`
}

function describeFocusElement(focusElement: UnknownRecord | null): string | null {
  if (!focusElement) return null

  const elementType = normalizeText(focusElement.element_type) || 'element'
  const elementId = normalizeText(focusElement.element_id)
  const placeholder = normalizeText(focusElement.placeholder)
  const attributes = asRecord(focusElement.attributes)
  const namedTarget = normalizeText(attributes?.name)
    || normalizeText(attributes?.label)
    || normalizeText(attributes?.['aria-label'])
    || placeholder

  let target = elementType
  if (elementId) {
    target = `${target}#${elementId}`
  } else if (namedTarget) {
    target = `${target} (${truncate(namedTarget, 40)})`
  }

  return `Focus: ${target}`
}

function buildBrowserSummary(state: UnknownRecord | null, focusElement: UnknownRecord | null): string[] {
  const segments: string[] = []
  const title = normalizeText(state?.page_title) || normalizeText(state?.title)
  const url = normalizeText(state?.url)
  const focus = describeFocusElement(focusElement)

  if (title) segments.push(`Title: ${truncate(title, 120)}`)
  if (url) segments.push(`URL: ${truncate(url, 160)}`)
  if (focus) segments.push(focus)
  return segments
}

function buildFileSummary(state: UnknownRecord | null): string[] {
  const segments: string[] = []
  const filePath = normalizeText(state?.file_path)
  const language = normalizeText(state?.language)
  const cursorLine = readNumber(state?.cursor_line)
  const cursorColumn = readNumber(state?.cursor_column)
  const hasSelection = state?.has_selection === true
  const selectionStartLine = readNumber(state?.selection_start_line)
  const selectionStartColumn = readNumber(state?.selection_start_column)
  const selectionEndLine = readNumber(state?.selection_end_line)
  const selectionEndColumn = readNumber(state?.selection_end_column)

  if (filePath) segments.push(`Path: ${truncate(filePath, 160)}`)
  if (language) segments.push(`Language: ${language}`)
  if (cursorLine !== null && cursorColumn !== null) {
    segments.push(`Cursor: ${cursorLine}:${cursorColumn}`)
  }
  if (
    hasSelection &&
    selectionStartLine !== null &&
    selectionStartColumn !== null &&
    selectionEndLine !== null &&
    selectionEndColumn !== null
  ) {
    segments.push(
      `Selection: ${selectionStartLine}:${selectionStartColumn}-${selectionEndLine}:${selectionEndColumn}`
    )
  }

  return segments
}

function buildTerminalSummary(state: UnknownRecord | null): string[] {
  const segments: string[] = []
  const cwd = normalizeText(state?.cwd)
  const shell = normalizeText(state?.shell)
  const status = normalizeText(state?.status)
  const exitCode = readNumber(state?.exit_code)

  if (cwd) segments.push(`CWD: ${truncate(cwd, 160)}`)
  if (shell) segments.push(`Shell: ${shell}`)
  if (status) segments.push(`Status: ${status}`)
  if (exitCode !== null) segments.push(`Exit: ${exitCode}`)
  return segments
}

function buildGenericSummary(
  envelope: Pick<ViewportContextEnvelope, 'viewport' | 'state' | 'focus_element'>
): string[] {
  const segments: string[] = []
  const sessionId = normalizeText(envelope.viewport?.session_id)
  const viewportId = normalizeText(envelope.viewport?.viewport_id)
  const state = asRecord(envelope.state)
  const focus = asRecord(envelope.focus_element)
  const focusSummary = describeFocusElement(focus)

  if (sessionId) segments.push(`Session: ${sessionId}`)
  if (viewportId && viewportId !== sessionId) segments.push(`Viewport: ${viewportId}`)

  if (focusSummary) segments.push(focusSummary)

  const statePreview = state
    ? Object.keys(state)
        .sort()
        .slice(0, 3)
        .map((key) => {
          const value = state[key]
          if (typeof value === 'string') return `${key}: ${truncate(value, 60)}`
          if (typeof value === 'number' || typeof value === 'boolean') return `${key}: ${String(value)}`
          return null
        })
        .filter((value): value is string => Boolean(value))
    : []

  segments.push(...statePreview)
  return segments
}

export function buildViewportContextSummaryPart(viewportContext: unknown): ContentPart | null {
  const envelope = coerceViewportContextEnvelope(viewportContext)
  if (!envelope) return null

  const slotType = normalizeText(envelope.viewport?.slot_type) || 'viewport'
  const state = asRecord(envelope.state)
  const focusElement = asViewportContextRecord(envelope.focus_element)

  const segments = slotType === 'browser'
    ? buildBrowserSummary(state, focusElement)
    : slotType === 'file'
      ? buildFileSummary(state)
      : slotType === 'terminal'
        ? buildTerminalSummary(state)
        : buildGenericSummary(envelope)

  const summary = segments.length > 0
    ? `Viewport context (${slotType}): ${segments.join('; ')}`
    : `Viewport context (${slotType})`

  return {
    type: 'text',
    text: summary,
  }
}
