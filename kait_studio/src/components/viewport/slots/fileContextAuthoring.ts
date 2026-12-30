import type { editor as MonacoEditorNS } from 'monaco-editor'
import type { BindingFocusElement, ViewportContextEnvelope } from '../../../api/client'
import {
  buildViewportContextEnvelope as buildSharedViewportContextEnvelope,
} from '../viewportContext'
import { getLanguageFromPath } from '../../../utils/languageMapping'

export { getLanguageFromPath } from '../../../utils/languageMapping'

export interface FileContextTarget {
  name: string
  path: string
}

export interface FileEditorRuntimeSnapshot {
  cursorLine: number
  cursorColumn: number
  lineCount: number
  selectionStartLine: number
  selectionStartColumn: number
  selectionEndLine: number
  selectionEndColumn: number
  selectedText: string
}

type FileEditorLike = Pick<
  MonacoEditorNS.IStandaloneCodeEditor,
  'getModel' | 'getPosition' | 'getSelection'
>

export const EMPTY_FILE_EDITOR_RUNTIME_SNAPSHOT: FileEditorRuntimeSnapshot = Object.freeze({
  cursorLine: 1,
  cursorColumn: 1,
  lineCount: 1,
  selectionStartLine: 1,
  selectionStartColumn: 1,
  selectionEndLine: 1,
  selectionEndColumn: 1,
  selectedText: '',
})

export function countTextLines(content: string): number {
  if (!content) return 1
  let lineCount = 1
  for (let index = 0; index < content.length; index += 1) {
    const code = content.charCodeAt(index)
    if (code === 10) {
      lineCount += 1
    } else if (code === 13) {
      lineCount += 1
      if (content.charCodeAt(index + 1) === 10) {
        index += 1
      }
    }
  }
  return lineCount
}

export function buildTextContentSignature(content: string): string {
  if (!content) return '0:0'

  let left = 2166136261 >>> 0
  let right = 2246822519 >>> 0
  for (let index = 0; index < content.length; index += 1) {
    const code = content.charCodeAt(index)
    left ^= code
    left = Math.imul(left, 16777619) >>> 0
    right ^= (code + (index & 0xff)) >>> 0
    right = Math.imul(right, 3266489917) >>> 0
  }
  return `${content.length}:${left.toString(36)}:${right.toString(36)}`
}

export function buildFileEditorRuntimeSnapshot(params: {
  content: string
  editor?: FileEditorLike | null
  previous?: FileEditorRuntimeSnapshot
}): FileEditorRuntimeSnapshot {
  const previous = params.previous ?? EMPTY_FILE_EDITOR_RUNTIME_SNAPSHOT
  const editor = params.editor
  if (!editor) {
    return {
      ...previous,
      lineCount: countTextLines(params.content),
      selectedText: '',
    }
  }

  const model = editor.getModel()
  const position = editor.getPosition()
  const selection = editor.getSelection()
  const lineCount = model?.getLineCount() ?? countTextLines(params.content)
  const selectedText = model && selection && !selection.isEmpty() ? model.getValueInRange(selection) : ''

  return {
    cursorLine: position?.lineNumber ?? 1,
    cursorColumn: position?.column ?? 1,
    lineCount,
    selectionStartLine: selection?.startLineNumber ?? position?.lineNumber ?? 1,
    selectionStartColumn: selection?.startColumn ?? position?.column ?? 1,
    selectionEndLine: selection?.endLineNumber ?? position?.lineNumber ?? 1,
    selectionEndColumn: selection?.endColumn ?? position?.column ?? 1,
    selectedText,
  }
}

interface FileAttachmentRow {
  attachment_id: string
  source_kind: 'file_snapshot' | 'file_selection'
  label: string
  enabled: boolean
  live: boolean
  removable: boolean
  attachment: Record<string, unknown> | null
}

function buildFileViewportId(ownerKey: string, filePath: string): string {
  return `file:${ownerKey}:${filePath}`
}

export function buildFileAttachmentRows(params: {
  selectedFile: FileContextTarget
  content: string
  savedContent: string | null
  runtime: FileEditorRuntimeSnapshot
  isDirty: boolean
  disabledAttachmentIds: string[]
}): FileAttachmentRow[] {
  const disabled = new Set(params.disabledAttachmentIds)
  const language = getLanguageFromPath(params.selectedFile.path)
  const rows: FileAttachmentRow[] = []

  const snapshotId = `file-snapshot:${params.selectedFile.path}`
  rows.push({
    attachment_id: snapshotId,
    source_kind: 'file_snapshot',
    label: `${params.selectedFile.name} snapshot`,
    enabled: !disabled.has(snapshotId),
    live: true,
    removable: false,
    attachment: buildTextAttachment(
      `${params.selectedFile.name}.snapshot.txt`,
      buildFileSnapshotText({
        filePath: params.selectedFile.path,
        language,
        content: params.content,
        runtime: params.runtime,
        isDirty: params.isDirty,
      })
    ),
  })

  const selectedText = params.runtime.selectedText.trim()
  if (selectedText.length > 0) {
    const selectionId = `file-selection:${params.selectedFile.path}:${params.runtime.selectionStartLine}:${params.runtime.selectionStartColumn}:${params.runtime.selectionEndLine}:${params.runtime.selectionEndColumn}`
    rows.push({
      attachment_id: selectionId,
      source_kind: 'file_selection',
      label: `${params.selectedFile.name} selection`,
      enabled: !disabled.has(selectionId),
      live: true,
      removable: false,
      attachment: buildTextAttachment(
        `${params.selectedFile.name}.selection.txt`,
        buildSelectionText(params.selectedFile.path, selectedText, params.runtime)
      ),
    })
  }

  return rows
}

export function buildFileViewportContextEnvelope(params: {
  ownerKey?: string
  aiId?: string
  selectedFile: FileContextTarget
  content: string
  savedContent: string | null
  runtime: FileEditorRuntimeSnapshot
  isDirty: boolean
  mode: 'ask' | 'replace' | 'append'
  attachmentRows: FileAttachmentRow[]
}): {
  viewportContext: ViewportContextEnvelope
  enabledAttachments: Array<Record<string, unknown>>
} {
  const language = getLanguageFromPath(params.selectedFile.path)
  const ownerKey = params.ownerKey || params.aiId || 'file-owner'
  const viewportId = buildFileViewportId(ownerKey, params.selectedFile.path)

  const stateWithMode = {
    generationMode: params.mode,
    file_path: params.selectedFile.path,
    file_name: params.selectedFile.name,
    language,
    is_dirty: params.isDirty,
    line_count: params.runtime.lineCount,
    cursor_line: params.runtime.cursorLine,
    cursor_column: params.runtime.cursorColumn,
    selection_start_line: params.runtime.selectionStartLine,
    selection_start_column: params.runtime.selectionStartColumn,
    selection_end_line: params.runtime.selectionEndLine,
    selection_end_column: params.runtime.selectionEndColumn,
    has_selection: params.runtime.selectedText.trim().length > 0,
    selected_text_preview: params.runtime.selectedText.slice(0, 400),
  }

  const focusElement: BindingFocusElement = {
    element_id: 'monaco-editor',
    element_type: 'monaco-editor',
    current_value: params.runtime.selectedText.slice(0, 400) || null,
    placeholder: params.selectedFile.path,
    attributes: {
      file_path: params.selectedFile.path,
      language,
      cursor_line: params.runtime.cursorLine,
      cursor_column: params.runtime.cursorColumn,
      has_selection: params.runtime.selectedText.trim().length > 0,
    },
  }

  return buildSharedViewportContextEnvelope({
    profile: params.mode === 'ask' ? 'ask' : 'fill',
    viewport: {
      session_id: viewportId,
      slot_type: 'file',
      viewport_id: viewportId,
    },
    focusElement,
    state: stateWithMode,
    attachmentRows: params.attachmentRows,
  })
}

export function applyGeneratedTextToFileContent(params: {
  content: string
  generatedText: string
  runtime: FileEditorRuntimeSnapshot
  mode: 'replace' | 'append'
}): string {
  const range = resolveSelectionOffsets(params.content, params.runtime)
  if (params.mode === 'append') {
    const insertAt = range?.end ?? params.content.length
    return `${params.content.slice(0, insertAt)}${params.generatedText}${params.content.slice(insertAt)}`
  }

  if (range && range.start < range.end) {
    return `${params.content.slice(0, range.start)}${params.generatedText}${params.content.slice(range.end)}`
  }
  return params.generatedText
}

function buildTextAttachment(filename: string, text: string): Record<string, unknown> {
  return {
    type: 'inline_data',
    mime_type: 'text/plain',
    content_base64: encodeBase64Utf8(text),
    filename,
  }
}

function buildFileSnapshotText(params: {
  filePath: string
  language: string
  content: string
  runtime: FileEditorRuntimeSnapshot
  isDirty: boolean
}): string {
  const lineWindow = getLineWindow(params.content, params.runtime.cursorLine, 8)
  return [
    `File Path: ${params.filePath}`,
    `Language: ${params.language}`,
    `Dirty: ${params.isDirty ? 'yes' : 'no'}`,
    `Cursor: ${params.runtime.cursorLine}:${params.runtime.cursorColumn}`,
    `Line Count: ${params.runtime.lineCount}`,
    '',
    '=== Cursor Window ===',
    lineWindow,
  ].join('\n')
}

function buildSelectionText(filePath: string, selectedText: string, runtime: FileEditorRuntimeSnapshot): string {
  return [
    `File Path: ${filePath}`,
    `Selection: ${runtime.selectionStartLine}:${runtime.selectionStartColumn}-${runtime.selectionEndLine}:${runtime.selectionEndColumn}`,
    '',
    selectedText,
  ].join('\n')
}

function getLineWindow(content: string, cursorLine: number, radius: number): string {
  if (!content) return ''

  const totalLineCount = countTextLines(content)
  const center = Math.max(1, Math.min(cursorLine || 1, totalLineCount))
  const startLine = Math.max(1, center - radius)
  const endLine = Math.min(totalLineCount, center + radius)
  const rows: string[] = []
  let currentLine = 1
  let lineStart = 0

  for (let index = 0; index <= content.length; index += 1) {
    const isEnd = index === content.length
    const code = isEnd ? 10 : content.charCodeAt(index)
    const isLineBreak = code === 10 || code === 13
    if (!isEnd && !isLineBreak) continue

    if (currentLine >= startLine && currentLine <= endLine) {
      rows.push(`${currentLine}: ${content.slice(lineStart, index)}`)
    }
    if (currentLine >= endLine) break

    if (!isEnd && code === 13 && content.charCodeAt(index + 1) === 10) {
      index += 1
    }
    currentLine += 1
    lineStart = index + 1
  }

  return rows.join('\n')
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

function resolveSelectionOffsets(content: string, runtime: FileEditorRuntimeSnapshot): { start: number; end: number } | null {
  const start = positionToOffset(content, runtime.selectionStartLine, runtime.selectionStartColumn)
  const end = positionToOffset(content, runtime.selectionEndLine, runtime.selectionEndColumn)
  if (start === null || end === null) return null
  return {
    start: Math.min(start, end),
    end: Math.max(start, end),
  }
}

function positionToOffset(content: string, line: number, column: number): number | null {
  if (line <= 0 || column <= 0) return 0
  if (!content) return 0

  const normalizedLine = Math.max(1, Math.min(line, countTextLines(content)))
  let currentLine = 1
  let lineStart = 0
  let lineEnd = content.length

  for (let index = 0; index <= content.length; index += 1) {
    const isEnd = index === content.length
    const code = isEnd ? 10 : content.charCodeAt(index)
    const isLineBreak = code === 10 || code === 13
    if (!isEnd && !isLineBreak) continue

    if (currentLine === normalizedLine) {
      lineEnd = index
      break
    }

    if (!isEnd && code === 13 && content.charCodeAt(index + 1) === 10) {
      index += 1
    }
    currentLine += 1
    lineStart = index + 1
  }

  const normalizedColumn = Math.max(1, Math.min(column, lineEnd - lineStart + 1))
  return lineStart + normalizedColumn - 1
}
