import type { BindingFocusElement, ViewportContextEnvelope } from '../../../api/client'
import {
  buildViewportContextEnvelope as buildSharedViewportContextEnvelope,
} from '../viewportContext'

export interface TerminalRuntimeSnapshot {
  sessionId: string | null
  cwd: string
  shell: string
  cols: number
  rows: number
  status: string
  exitCode: number | null
  output: string
}

interface TerminalAttachmentRow {
  attachment_id: string
  source_kind: 'terminal_snapshot' | 'terminal_recent_output'
  label: string
  enabled: boolean
  live: boolean
  removable: boolean
  attachment: Record<string, unknown> | null
}

const OUTPUT_TAIL_CHARS = 4000

function buildTerminalViewportId(params: { instanceId?: string | null; sessionId?: string | null }): string {
  const base = params.sessionId || params.instanceId || 'terminal'
  return `terminal:${base}`
}

export function buildTerminalAttachmentRows(params: {
  snapshot: TerminalRuntimeSnapshot
  disabledAttachmentIds: string[]
}): TerminalAttachmentRow[] {
  const disabled = new Set(params.disabledAttachmentIds)
  const rows: TerminalAttachmentRow[] = []

  const snapshotId = `terminal-snapshot:${params.snapshot.sessionId || 'terminal'}`
  rows.push({
    attachment_id: snapshotId,
    source_kind: 'terminal_snapshot',
    label: 'Terminal snapshot',
    enabled: !disabled.has(snapshotId),
    live: true,
    removable: false,
    attachment: buildTextAttachment('terminal.snapshot.txt', buildTerminalSnapshotText(params.snapshot)),
  })

  const recentOutput = getOutputTail(params.snapshot.output)
  if (recentOutput.trim().length > 0) {
    const outputId = `terminal-output:${params.snapshot.sessionId || 'terminal'}`
    rows.push({
      attachment_id: outputId,
      source_kind: 'terminal_recent_output',
      label: 'Recent output',
      enabled: !disabled.has(outputId),
      live: true,
      removable: false,
      attachment: buildTextAttachment('terminal.output.txt', recentOutput),
    })
  }

  return rows
}

export function buildTerminalViewportContextEnvelope(params: {
  instanceId?: string | null
  snapshot: TerminalRuntimeSnapshot
  mode: 'ask' | 'send'
  attachmentRows: TerminalAttachmentRow[]
}): {
  viewportContext: ViewportContextEnvelope
  enabledAttachments: Array<Record<string, unknown>>
} {
  const viewportId = buildTerminalViewportId({ instanceId: params.instanceId, sessionId: params.snapshot.sessionId })

  const stateWithMode = {
    generationMode: params.mode,
    session_id: params.snapshot.sessionId,
    cwd: params.snapshot.cwd,
    shell: params.snapshot.shell,
    cols: params.snapshot.cols,
    rows: params.snapshot.rows,
    status: params.snapshot.status,
    exit_code: params.snapshot.exitCode,
    output_tail_preview: getOutputTail(params.snapshot.output).slice(0, 400),
  }

  const focusElement: BindingFocusElement = {
    element_id: 'terminal',
    element_type: 'terminal',
    current_value: getOutputTail(params.snapshot.output).slice(0, 400) || null,
    placeholder: params.snapshot.cwd,
    attributes: {
      cwd: params.snapshot.cwd,
      shell: params.snapshot.shell,
      status: params.snapshot.status,
      session_id: params.snapshot.sessionId,
    },
  }

  return buildSharedViewportContextEnvelope({
    profile: params.mode === 'ask' ? 'ask' : 'fill',
    viewport: {
      session_id: params.snapshot.sessionId || viewportId,
      slot_type: 'terminal',
      viewport_id: viewportId,
    },
    focusElement,
    state: stateWithMode,
    attachmentRows: params.attachmentRows,
  })
}

export function prepareGeneratedTerminalInput(text: string): string {
  const normalized = text.replace(/\r\n/g, '\n')
  return normalized.endsWith('\n') ? normalized : `${normalized}\n`
}

function getOutputTail(output: string): string {
  if (output.length <= OUTPUT_TAIL_CHARS) return output
  return output.slice(output.length - OUTPUT_TAIL_CHARS)
}

function buildTerminalSnapshotText(snapshot: TerminalRuntimeSnapshot): string {
  return [
    `Session: ${snapshot.sessionId || 'unknown'}`,
    `Shell: ${snapshot.shell || 'shell'}`,
    `CWD: ${snapshot.cwd || '~'}`,
    `Status: ${snapshot.status}`,
    `Size: ${snapshot.cols}x${snapshot.rows}`,
    `Exit: ${snapshot.exitCode ?? 'null'}`,
  ].join('\n')
}

function buildTextAttachment(filename: string, text: string): Record<string, unknown> {
  return {
    type: 'inline_data',
    mime_type: 'text/plain',
    content_base64: encodeBase64Utf8(text),
    filename,
  }
}

function encodeBase64Utf8(text: string): string {
  const encoder = new TextEncoder()
  const bytes = encoder.encode(text)
  let binary = ''
  for (const byte of bytes) {
    binary += String.fromCharCode(byte)
  }
  return btoa(binary)
}
