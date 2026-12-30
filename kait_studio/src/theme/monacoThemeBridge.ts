import type { editor } from 'monaco-editor'

import type { ResolvedDiffAppearance } from './diffAppearanceContract'

export interface MonacoDiffThemeDescriptor {
  id: string
  data: editor.IStandaloneThemeData
}

function hashString(input: string): string {
  let hash = 2166136261
  for (let index = 0; index < input.length; index += 1) {
    hash ^= input.charCodeAt(index)
    hash = Math.imul(hash, 16777619)
  }
  return (hash >>> 0).toString(36)
}

function clampByte(value: number): number {
  return Math.min(255, Math.max(0, Math.round(value)))
}

function clampAlpha(value: number): number {
  return Math.min(1, Math.max(0, value))
}

function toHexByte(value: number): string {
  return clampByte(value).toString(16).padStart(2, '0')
}

function parseRgbColorExpression(value: string): string | null {
  const match = value.match(/^rgba?\(([^)]+)\)$/i)
  if (!match) return null

  const parts = match[1]
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean)

  if (parts.length !== 3 && parts.length !== 4) return null

  const red = Number.parseFloat(parts[0])
  const green = Number.parseFloat(parts[1])
  const blue = Number.parseFloat(parts[2])
  const alpha = parts.length === 4 ? Number.parseFloat(parts[3]) : 1

  if (![red, green, blue, alpha].every(Number.isFinite)) return null

  return `#${toHexByte(red)}${toHexByte(green)}${toHexByte(blue)}${toHexByte(clampAlpha(alpha) * 255)}`
}

export function normalizeMonacoThemeColorValue(value: string): string {
  const trimmed = value.trim()
  if (!trimmed) return trimmed
  if (/^#(?:[\da-f]{3}|[\da-f]{4}|[\da-f]{6}|[\da-f]{8})$/i.test(trimmed)) {
    return trimmed
  }
  if (trimmed.toLowerCase() === 'transparent') {
    return '#00000000'
  }
  return parseRgbColorExpression(trimmed) ?? trimmed
}

function normalizeMonacoTokenForeground(value: string): string {
  const normalized = normalizeMonacoThemeColorValue(value)
  const hexMatch = /^#([\da-f]{3}|[\da-f]{4}|[\da-f]{6}|[\da-f]{8})$/i.exec(normalized)
  if (!hexMatch) return normalized.replace(/^#/, '')
  const hex = hexMatch[1]
  if (hex.length === 3 || hex.length === 4) {
    return hex
      .slice(0, 3)
      .split('')
      .map((channel) => channel + channel)
      .join('')
  }
  return hex.slice(0, 6)
}

export function buildMonacoDiffThemeRules(resolved: ResolvedDiffAppearance): editor.ITokenThemeRule[] {
  const syntax = resolved.ambient.codeSyntax
  const foreground = (color: string) => normalizeMonacoTokenForeground(color)

  return [
    { token: 'comment', foreground: foreground(syntax.comment), fontStyle: 'italic' },
    { token: 'keyword', foreground: foreground(syntax.keyword), fontStyle: 'bold' },
    { token: 'keyword.control', foreground: foreground(syntax.keyword), fontStyle: 'bold' },
    { token: 'keyword.operator', foreground: foreground(syntax.operator) },
    { token: 'storage', foreground: foreground(syntax.keyword), fontStyle: 'bold' },
    { token: 'storage.type', foreground: foreground(syntax.type) },
    { token: 'entity.name.function', foreground: foreground(syntax.function) },
    { token: 'support.function', foreground: foreground(syntax.function) },
    { token: 'entity.name.type', foreground: foreground(syntax.type) },
    { token: 'support.type', foreground: foreground(syntax.type) },
    { token: 'variable.other.property', foreground: foreground(syntax.property) },
    { token: 'support.variable.property', foreground: foreground(syntax.property) },
    { token: 'string', foreground: foreground(syntax.string) },
    { token: 'constant.numeric', foreground: foreground(syntax.number) },
    { token: 'constant.language', foreground: foreground(syntax.constant) },
    { token: 'constant.character', foreground: foreground(syntax.constant) },
    { token: 'delimiter', foreground: foreground(syntax.punctuation) },
    { token: 'operator', foreground: foreground(syntax.operator) },
    { token: 'tag', foreground: foreground(syntax.tag) },
    { token: 'entity.name.tag', foreground: foreground(syntax.tag) },
    { token: 'attribute.name', foreground: foreground(syntax.attribute) },
    { token: 'entity.other.attribute-name', foreground: foreground(syntax.attribute) },
  ]
}

export function buildMonacoDiffThemeColors(resolved: ResolvedDiffAppearance): Record<string, string> {
  const rawColors: Record<string, string> = {
    'editor.background': resolved.ambient.editorBackground,
    'editor.foreground': resolved.ambient.editorForeground,
    'editorLineNumber.foreground': resolved.ambient.editorMutedForeground,
    'editorLineNumber.activeForeground': resolved.ambient.editorForeground,
    'editorGutter.background': resolved.ambient.editorBackground,
    'editorOverviewRuler.border': resolved.ambient.panelBorder,
    'editorWidget.background': resolved.ambient.panelBackground,
    'editorWidget.border': resolved.ambient.panelBorder,
    'editorCursor.foreground': resolved.ambient.codeSyntax.function,
    'editorLineHighlightBackground': resolved.settings.unchangedRegionBackground,
    'editor.selectionBackground': resolved.settings.insertedTextBackground,
    'editor.inactiveSelectionBackground': resolved.settings.unchangedRegionBackground,
    'editorBracketHighlight.foreground1': resolved.ambient.codeSyntax.punctuation,
    'editorBracketHighlight.foreground2': resolved.ambient.codeSyntax.function,
    'editorBracketHighlight.foreground3': resolved.ambient.codeSyntax.type,
    'editorIndentGuide.background1': resolved.settings.unchangedRegionShadow,
    'editorIndentGuide.activeBackground1': resolved.ambient.codeSyntax.comment,
    'editorWhitespace.foreground': resolved.ambient.editorMutedForeground,
    'diffEditor.insertedTextBackground': resolved.settings.insertedTextBackground,
    'diffEditor.insertedTextBorder': resolved.settings.insertedTextBorder,
    'diffEditor.removedTextBackground': resolved.settings.removedTextBackground,
    'diffEditor.removedTextBorder': resolved.settings.removedTextBorder,
    'diffEditor.insertedLineBackground': resolved.settings.insertedLineBackground,
    'diffEditor.removedLineBackground': resolved.settings.removedLineBackground,
    'diffEditorGutter.insertedLineBackground': resolved.settings.gutterInsertedBackground,
    'diffEditorGutter.removedLineBackground': resolved.settings.gutterRemovedBackground,
    'diffEditorOverview.insertedForeground': resolved.settings.overviewInsertedForeground,
    'diffEditorOverview.removedForeground': resolved.settings.overviewRemovedForeground,
    'diffEditor.unchangedRegionBackground': resolved.settings.unchangedRegionBackground,
    'diffEditor.unchangedRegionForeground': resolved.settings.unchangedRegionForeground,
    'diffEditor.unchangedRegionShadow': resolved.settings.unchangedRegionShadow,
    'diffEditor.move.border': resolved.settings.movedBorder,
    'diffEditor.moveActive.border': resolved.settings.movedActiveBorder,
  }

  return Object.fromEntries(
    Object.entries(rawColors).map(([token, color]) => [token, normalizeMonacoThemeColorValue(color)])
  )
}

export function buildMonacoDiffThemeDescriptor(resolved: ResolvedDiffAppearance): MonacoDiffThemeDescriptor {
  const payload = JSON.stringify({
    theme: resolved.theme,
    colorStyle: resolved.colorStyle,
    settings: resolved.settings,
    ambient: resolved.ambient,
  })
  const base = resolved.settings.useHighContrastDiff
    ? (resolved.theme === 'light' ? 'hc-light' : 'hc-black')
    : (resolved.theme === 'light' ? 'vs' : 'vs-dark')

  return {
    id: `kait-diff-${resolved.theme}-${hashString(payload)}`,
    data: {
      base,
      inherit: true,
      rules: buildMonacoDiffThemeRules(resolved),
      colors: buildMonacoDiffThemeColors(resolved),
    },
  }
}

export function ensureMonacoDiffTheme(
  monaco: Pick<typeof import('monaco-editor'), 'editor'>,
  resolved: ResolvedDiffAppearance,
): MonacoDiffThemeDescriptor {
  const descriptor = buildMonacoDiffThemeDescriptor(resolved)
  monaco.editor.defineTheme(descriptor.id, descriptor.data)
  return descriptor
}
