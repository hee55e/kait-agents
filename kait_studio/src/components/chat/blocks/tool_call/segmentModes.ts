export type ToolCallSegmentFamily = 'execution' | 'inspector' | 'mutator' | 'token'
export type ToolCallSegmentMode = 'whisper' | 'blueprint' | 'tactile' | 'signal' | 'terminal'
export type ToolCallSegmentPresetId = 'fluid_canvas' | 'quiet_notebook' | 'operator_blueprint' | 'studio_instrument' | 'raw_console'

export interface ToolCallSegmentModeMap {
  execution: ToolCallSegmentMode
  inspector: ToolCallSegmentMode
  mutator: ToolCallSegmentMode
  token: ToolCallSegmentMode
}

export interface ToolCallSegmentFamilyDefinition {
  id: ToolCallSegmentFamily
  label: string
  shortLabel: string
  description: string
  appliesTo: string
}

export interface ToolCallSegmentModeDefinition {
  id: ToolCallSegmentMode
  label: string
  description: string
}

export interface ToolCallSegmentPresetDefinition {
  id: ToolCallSegmentPresetId
  label: string
  description: string
  modes: ToolCallSegmentModeMap
}

export interface ToolCallSegmentChrome {
  indicator: 'line' | 'none'
  rootBaseClassName: string
  rootSurfaceClassName: string
  hoverClassName: string
  iconWrapClassName: string
  iconShellClassName: string
  iconGraphicClassName: string
  iconGraphicSize: number
  showStatusDot: boolean
  statusDotClassName: string
  statusDotIconSize: number
  labelClassName: string
  secondaryLabelClassName: string
  summaryClassName: string
  expandButtonBaseClassName: string
  expandButtonCollapsedClassName: string
  expandButtonExpandedClassName: string
  detailStackClassName: string
  panelClassName: string
  subtlePanelClassName: string
  interactiveChipClassName: string
  staticChipClassName: string
  badgeBaseClassName: string
  previewShellClassName: string
}

const TOOL_CALL_SEGMENT_MODE_SET = new Set<ToolCallSegmentMode>(['whisper', 'blueprint', 'tactile', 'signal', 'terminal'])
const LEGACY_MODE_ALIAS: Record<string, ToolCallSegmentMode> = {
  line: 'blueprint',
  minimal: 'whisper',
  orb: 'signal',
  pill: 'tactile',
}
const LEGACY_FAMILY_ALIAS: Record<string, ToolCallSegmentFamily> = {
  default: 'execution',
  filesystem: 'inspector',
  diff: 'mutator',
}

export function normalizeToolCallSegmentMode(value: unknown, fallback: ToolCallSegmentMode = 'whisper'): ToolCallSegmentMode {
  const normalized = String(value || '').trim().toLowerCase()
  if (TOOL_CALL_SEGMENT_MODE_SET.has(normalized as ToolCallSegmentMode)) {
    return normalized as ToolCallSegmentMode
  }
  return LEGACY_MODE_ALIAS[normalized] || fallback
}

export const DEFAULT_TOOL_CALL_SEGMENT_MODES: ToolCallSegmentModeMap = {
  execution: 'signal',
  inspector: 'whisper',
  mutator: 'tactile',
  token: 'whisper',
}

export function normalizeToolCallSegmentModes(value: unknown): ToolCallSegmentModeMap {
  const nextModes: ToolCallSegmentModeMap = { ...DEFAULT_TOOL_CALL_SEGMENT_MODES }
  const source = value && typeof value === 'object' ? (value as Record<string, unknown>) : {}

  Object.entries(source).forEach(([rawFamily, rawMode]) => {
    const family = LEGACY_FAMILY_ALIAS[rawFamily] || rawFamily
    if (family === 'execution' || family === 'inspector' || family === 'mutator' || family === 'token') {
      nextModes[family] = normalizeToolCallSegmentMode(rawMode, nextModes[family])
    }
  })

  return nextModes
}

export const TOOL_CALL_SEGMENT_FAMILIES: ToolCallSegmentFamilyDefinition[] = [
  {
    id: 'execution',
    label: 'Execution',
    shortLabel: 'Exec',
    description: 'Generic run results, utility outputs, and ordinary tool execution shells.',
    appliesTo: 'Default tool_call blocks, fetch-like results, lightweight utility runs.',
  },
  {
    id: 'inspector',
    label: 'Inspector',
    shortLabel: 'Inspect',
    description: 'Read, discovery, browse, and search surfaces that should feel observational and low-chrome.',
    appliesTo: 'Filesystem reads/lists/searches, discovery-like blocks, research summaries.',
  },
  {
    id: 'mutator',
    label: 'Mutator',
    shortLabel: 'Mutate',
    description: 'Write, edit, delete, diff, and structural change surfaces with sharper action emphasis.',
    appliesTo: 'Diffs, file writes, batch edits, destructive or state-changing operations.',
  },
  {
    id: 'token',
    label: 'Token',
    shortLabel: 'Token',
    description: 'Quiet administrative and meta surfaces that should stay slimmer than ordinary tool blocks.',
    appliesTo: 'Tool manager, profile/meta actions, compact control and configuration surfaces.',
  },
]

export const TOOL_CALL_SEGMENT_MODES: ToolCallSegmentModeDefinition[] = [
  {
    id: 'whisper',
    label: 'Whisper',
    description: 'Ultra-quiet note-like chrome. Best for calm canvas layouts and compact inspectors.',
  },
  {
    id: 'blueprint',
    label: 'Blueprint',
    description: 'Structural linework and schematic emphasis with low fill and strong ordering cues.',
  },
  {
    id: 'tactile',
    label: 'Tactile',
    description: 'Slightly denser instrument-like surfaces with restrained lift and crisp edges.',
  },
  {
    id: 'signal',
    label: 'Signal',
    description: 'Soft data-signal treatment with subtle tint and compact status emphasis.',
  },
  {
    id: 'terminal',
    label: 'Terminal',
    description: 'Raw square-edged operator style with monospaced, low-radius utility emphasis.',
  },
]

export const TOOL_CALL_SEGMENT_PRESETS: ToolCallSegmentPresetDefinition[] = [
  {
    id: 'fluid_canvas',
    label: 'Fluid Canvas',
    description: 'Default studio recommendation. Soft execution, quiet reads, sharper writes, and thin admin tokens.',
    modes: {
      execution: 'signal',
      inspector: 'whisper',
      mutator: 'tactile',
      token: 'whisper',
    },
  },
  {
    id: 'quiet_notebook',
    label: 'Quiet Notebook',
    description: 'The calmest reading surface. Everything leans editorial, compressed, and minimally framed.',
    modes: {
      execution: 'whisper',
      inspector: 'whisper',
      mutator: 'blueprint',
      token: 'whisper',
    },
  },
  {
    id: 'operator_blueprint',
    label: 'Operator Blueprint',
    description: 'For users who want structural guidance, linework, and highly explicit action boundaries.',
    modes: {
      execution: 'blueprint',
      inspector: 'blueprint',
      mutator: 'blueprint',
      token: 'whisper',
    },
  },
  {
    id: 'studio_instrument',
    label: 'Studio Instrument',
    description: 'A slightly more designed preset with clearer tactility for actions and a subtle signal feel for reads.',
    modes: {
      execution: 'signal',
      inspector: 'signal',
      mutator: 'tactile',
      token: 'whisper',
    },
  },
  {
    id: 'raw_console',
    label: 'Raw Console',
    description: 'Leans terminal/raw for operators who want hard edges and lower ornament.',
    modes: {
      execution: 'terminal',
      inspector: 'blueprint',
      mutator: 'terminal',
      token: 'blueprint',
    },
  },
]

const TIMELINE_RAIL_SEGMENT_CHROME: ToolCallSegmentChrome = {
  indicator: 'none',
  rootBaseClassName: 'group/tool box-border w-full max-w-full min-w-0 overflow-hidden rounded-md px-0 py-0.5 text-[var(--on-surface-control-muted)] transition-colors duration-150',
  rootSurfaceClassName: '',
  hoverClassName: 'hover:text-[var(--on-surface-control)]',
  iconWrapClassName: 'relative h-4 w-4 shrink-0',
  iconShellClassName: 'absolute inset-0 flex items-center justify-center overflow-hidden rounded-none bg-transparent',
  iconGraphicClassName: 'h-3 w-3',
  iconGraphicSize: 12,
  showStatusDot: false,
  statusDotClassName: 'hidden',
  statusDotIconSize: 6,
  labelClassName: 'min-w-0 max-w-full truncate text-[11px] font-normal text-current',
  secondaryLabelClassName: 'truncate text-[10px] text-[var(--on-surface-control-muted)]/70',
  summaryClassName: 'mt-0.5 min-w-0 max-w-full overflow-hidden break-words text-[10.5px] text-[var(--on-surface-control-muted)]/78',
  expandButtonBaseClassName: 'shrink-0 rounded p-0.5 text-[var(--on-surface-control-muted)] transition-colors duration-150',
  expandButtonCollapsedClassName: 'opacity-70 hover:text-[var(--on-surface-control)]',
  expandButtonExpandedClassName: 'text-[var(--on-surface-control)] opacity-100',
  detailStackClassName: 'mt-1 space-y-1',
  panelClassName: 'rounded-md bg-transparent px-2 py-1.5 text-[var(--on-surface-control-muted)] ring-1 ring-inset ring-[var(--tool-segment-panel-edge,var(--edge-hairline))]',
  subtlePanelClassName: 'rounded-md bg-transparent p-2 text-[var(--on-surface-control-muted)] ring-1 ring-inset ring-[var(--tool-segment-panel-edge,var(--edge-hairline))]',
  interactiveChipClassName: 'inline-flex min-w-0 max-w-full items-center gap-1 rounded-sm px-0 py-0 text-[10px] text-[var(--tool-segment-chip-fg,var(--on-surface-control-muted))] transition-colors duration-150 hover:text-[var(--on-surface-control)]',
  staticChipClassName: 'inline-flex min-w-0 max-w-full items-center gap-1 rounded-sm px-0 py-0 text-[10px] text-[var(--tool-segment-chip-fg,var(--on-surface-control-muted))]/80',
  badgeBaseClassName: 'inline-flex items-center rounded-sm px-0.5 py-0 font-mono text-[9px] leading-none',
  previewShellClassName: 'rounded-md bg-transparent p-2 text-[var(--on-surface-control-muted)] ring-1 ring-inset ring-[var(--tool-segment-panel-edge,var(--edge-hairline))]',
}

const SEGMENT_CHROME_REGISTRY: Record<ToolCallSegmentMode, ToolCallSegmentChrome> = {
  whisper: TIMELINE_RAIL_SEGMENT_CHROME,
  blueprint: TIMELINE_RAIL_SEGMENT_CHROME,
  tactile: TIMELINE_RAIL_SEGMENT_CHROME,
  signal: TIMELINE_RAIL_SEGMENT_CHROME,
  terminal: TIMELINE_RAIL_SEGMENT_CHROME,
}

export function resolveToolCallSegmentChrome(mode: ToolCallSegmentMode): ToolCallSegmentChrome {
  return SEGMENT_CHROME_REGISTRY[mode]
}

export function findToolCallSegmentPresetById(id: ToolCallSegmentPresetId): ToolCallSegmentPresetDefinition | null {
  return TOOL_CALL_SEGMENT_PRESETS.find((preset) => preset.id === id) || null
}

export function detectMatchingToolCallSegmentPreset(modes: ToolCallSegmentModeMap): ToolCallSegmentPresetId | null {
  const normalizedModes = normalizeToolCallSegmentModes(modes)
  const match = TOOL_CALL_SEGMENT_PRESETS.find((preset) => (
    preset.modes.execution === normalizedModes.execution &&
    preset.modes.inspector === normalizedModes.inspector &&
    preset.modes.mutator === normalizedModes.mutator &&
    preset.modes.token === normalizedModes.token
  ))
  return match?.id || null
}
