import {
  Activity,
  AppWindow,
  ArrowDownAZ,
  ArrowUpZA,
  Bot,
  Calendar,
  ChevronDown,
  ChevronRight,
  Clock,
  Cpu,
  Download,
  Filter,
  Flag,
  FolderKanban,
  FolderOpen,
  GalleryHorizontal,
  GitBranch,
  GitMerge,
  Globe,
  Hand,
  LayoutDashboard,
  Languages,
  Layers,
  Maximize2,
  MessageSquare,
  Monitor,
  Plug,
  Plus,
  Puzzle,
  RefreshCw,
  Search,
  Server,
  Settings,
  Sparkles,
  Spline,
  Star,
  Tag,
  Terminal,
  Upload,
  User,
  Workflow,
  Wrench,
  X,
  Zap,
  type LucideIcon,
} from 'lucide-react'
import { TEXTURE_VALUES, type TextureMode } from '../theme/themeContract'
import { CUPERTINO_CUSTOM_GLYPH_COMPONENTS } from './cupertinoMinimalGlyphs'

const ICON_GLYPH_COMPONENTS = {
  activity: Activity,
  app_window: AppWindow,
  arrow_down_az: ArrowDownAZ,
  arrow_up_za: ArrowUpZA,
  bot: Bot,
  calendar: Calendar,
  chevron_down: ChevronDown,
  chevron_right: ChevronRight,
  clock: Clock,
  cpu: Cpu,
  download: Download,
  filter: Filter,
  flag: Flag,
  folder_kanban: FolderKanban,
  folder_open: FolderOpen,
  gallery_horizontal: GalleryHorizontal,
  git_branch: GitBranch,
  git_merge: GitMerge,
  globe: Globe,
  hand: Hand,
  layout_dashboard: LayoutDashboard,
  languages: Languages,
  layers: Layers,
  maximize_2: Maximize2,
  message_square: MessageSquare,
  monitor: Monitor,
  plug: Plug,
  plus: Plus,
  puzzle: Puzzle,
  refresh_cw: RefreshCw,
  search: Search,
  server: Server,
  settings: Settings,
  sparkles: Sparkles,
  spline: Spline,
  star: Star,
  tag: Tag,
  terminal: Terminal,
  upload: Upload,
  user: User,
  workflow: Workflow,
  wrench: Wrench,
  x: X,
  zap: Zap,
} as const satisfies Record<string, LucideIcon>

export type IconGlyphId = keyof typeof ICON_GLYPH_COMPONENTS

const ICON_DEFAULT_GLYPHS = {
  'header.dashboard': 'layout_dashboard',
  'header.projects': 'folder_kanban',
  'header.ai_manager': 'maximize_2',
  'header.chat_mini': 'app_window',
  'header.workspace_layout': 'layout_dashboard',
  'header.panel_layout': 'layers',
  'header.properties': 'settings',
  'header.viewport': 'monitor',
  'header.trigger': 'zap',
  'header.debug': 'activity',
  'header.chat_panel': 'message_square',
  'header.mcp': 'server',
  'header.connectors': 'plug',
  'header.gallery': 'gallery_horizontal',
  'header.user': 'user',
  'activity.view.files': 'folder_open',
  'activity.view.ai': 'bot',
  'activity.view.aiSessions': 'clock',
  'activity.view.search': 'search',
  'activity.view.plugins': 'puzzle',
  'activity.view.skillsBoard': 'message_square',
  'activity.subscription.ai': 'bot',
  'activity.subscription.trigger': 'zap',
  'activity.subscription.delegation': 'git_branch',
  'activity.subscription.remove': 'x',
  'activity.action.locale': 'languages',
  'activity.action.settings': 'settings',
  'mainlayout.panel.properties': 'settings',
  'mainlayout.panel.chat': 'message_square',
  'mainlayout.panel.trigger': 'zap',
  'mainlayout.panel.debug': 'activity',
  'mainlayout.panel.mcp': 'server',
  'sidebar.header.import': 'upload',
  'sidebar.header.creator': 'sparkles',
  'sidebar.header.refresh': 'refresh_cw',
  'sidebar.header.search': 'search',
  'sidebar.sort.name_asc': 'arrow_down_az',
  'sidebar.sort.name_desc': 'arrow_up_za',
  'sidebar.sort.date_asc': 'clock',
  'sidebar.sort.date_desc': 'calendar',
  'sidebar.section.favorites': 'star',
  'sidebar.section.ai_instances': 'bot',
  'sidebar.section.processors': 'cpu',
  'sidebar.section.my_tools': 'plus',
  'sidebar.section.system_tools': 'wrench',
  'sidebar.section.logic_nodes': 'workflow',
  'sidebar.section.filters': 'filter',
  'sidebar.tree.expand': 'chevron_down',
  'sidebar.tree.collapse': 'chevron_right',
  'sidebar.tree.category': 'tag',
  'sidebar.item.ai': 'bot',
  'sidebar.item.processor': 'cpu',
  'sidebar.item.user_tool_custom': 'wrench',
  'sidebar.item.user_tool_mcp': 'plug',
  'sidebar.item.system_tool': 'wrench',
  'sidebar.item.filter': 'filter',
  'sidebar.group.custom': 'user',
  'sidebar.group.mcp': 'plug',
  'sidebar.logic.output': 'flag',
  'sidebar.logic.script': 'terminal',
  'sidebar.logic.hitl': 'hand',
  'sidebar.logic.merge': 'git_merge',
  'sidebar.logic.api': 'globe',
  'sidebar.logic.subgraph': 'layers',
  'sidebar.footer.loading': 'refresh_cw',
  'sidebar.export.close': 'x',
  'sidebar.export.download': 'download',
  'sidebar.export.recommended': 'sparkles',
  'graph.toolbar.edge_style': 'spline',
  'graph.toolbar.view_mode.workflow': 'workflow',
  'graph.toolbar.view_mode.signalflow': 'spline',
  'graph.toolbar.view_mode.cascade': 'layers',
  'graph.palette.processor': 'cpu',
  'graph.palette.llm': 'bot',
  'graph.palette.tool': 'wrench',
} as const satisfies Record<string, IconGlyphId>

export type IconSemanticId = keyof typeof ICON_DEFAULT_GLYPHS

export type IconOverrideMap = Partial<Record<IconSemanticId, IconGlyphId>>

export const CUPERTINO_MINIMAL_ICON_PRESET = {
  'header.dashboard': 'app_window',
  'header.projects': 'folder_kanban',
  'header.ai_manager': 'app_window',
  'header.chat_mini': 'message_square',
  'header.workspace_layout': 'workflow',
  'header.panel_layout': 'layers',
  'header.properties': 'settings',
  'header.viewport': 'app_window',
  'header.trigger': 'sparkles',
  'header.debug': 'monitor',
  'header.chat_panel': 'app_window',
  'header.mcp': 'plug',
  'header.connectors': 'settings',
  'header.gallery': 'gallery_horizontal',
  'header.user': 'user',
  'activity.view.files': 'folder_open',
  'activity.view.ai': 'sparkles',
  'activity.view.aiSessions': 'clock',
  'activity.view.search': 'search',
  'activity.view.plugins': 'plug',
  'activity.view.skillsBoard': 'message_square',
  'activity.subscription.ai': 'sparkles',
  'activity.subscription.trigger': 'zap',
  'activity.subscription.delegation': 'workflow',
  'activity.subscription.remove': 'x',
  'activity.action.locale': 'languages',
  'activity.action.settings': 'settings',
  'mainlayout.panel.properties': 'settings',
  'mainlayout.panel.chat': 'message_square',
  'mainlayout.panel.trigger': 'zap',
  'mainlayout.panel.debug': 'activity',
  'mainlayout.panel.mcp': 'server',
  'sidebar.header.import': 'upload',
  'sidebar.header.creator': 'sparkles',
  'sidebar.header.refresh': 'refresh_cw',
  'sidebar.header.search': 'search',
  'sidebar.sort.name_asc': 'arrow_down_az',
  'sidebar.sort.name_desc': 'arrow_up_za',
  'sidebar.sort.date_asc': 'clock',
  'sidebar.sort.date_desc': 'calendar',
  'sidebar.section.favorites': 'star',
  'sidebar.section.ai_instances': 'sparkles',
  'sidebar.section.processors': 'layers',
  'sidebar.section.my_tools': 'plus',
  'sidebar.section.system_tools': 'settings',
  'sidebar.section.logic_nodes': 'workflow',
  'sidebar.section.filters': 'filter',
  'sidebar.tree.expand': 'chevron_down',
  'sidebar.tree.collapse': 'chevron_right',
  'sidebar.tree.category': 'folder_open',
  'sidebar.item.ai': 'sparkles',
  'sidebar.item.processor': 'layers',
  'sidebar.item.user_tool_custom': 'wrench',
  'sidebar.item.user_tool_mcp': 'plug',
  'sidebar.item.system_tool': 'settings',
  'sidebar.item.filter': 'filter',
  'sidebar.group.custom': 'user',
  'sidebar.group.mcp': 'server',
  'sidebar.logic.output': 'flag',
  'sidebar.logic.script': 'terminal',
  'sidebar.logic.hitl': 'hand',
  'sidebar.logic.merge': 'git_merge',
  'sidebar.logic.api': 'globe',
  'sidebar.logic.subgraph': 'spline',
  'sidebar.footer.loading': 'refresh_cw',
  'sidebar.export.close': 'x',
  'sidebar.export.download': 'download',
  'sidebar.export.recommended': 'star',
  'graph.toolbar.edge_style': 'gallery_horizontal',
  'graph.toolbar.view_mode.workflow': 'app_window',
  'graph.toolbar.view_mode.signalflow': 'monitor',
  'graph.toolbar.view_mode.cascade': 'layers',
  'graph.palette.processor': 'layers',
  'graph.palette.llm': 'sparkles',
  'graph.palette.tool': 'settings',
} as const satisfies Record<IconSemanticId, IconGlyphId>

export type TextureIconPresetBase = TextureMode | 'default'

export interface TextureIconPresetDefinition {
  extends?: TextureIconPresetBase
  overrides?: Partial<Record<IconSemanticId, IconGlyphId>>
}

export function defineTextureIconPreset(
  base: TextureIconPresetBase = 'default',
  overrides: Partial<Record<IconSemanticId, IconGlyphId>> = {}
): TextureIconPresetDefinition {
  return { extends: base, overrides }
}

/**
 * 텍스처 아이콘 프리셋 정의.
 * - `extends: 'cupertino'` 로 설정하면 Cupertino Minimal 아이콘 세트를 상속할 수 있다.
 * - 현재는 기존 동작 보존을 위해 대부분 `default` 기반으로 유지한다.
 */
export const TEXTURE_ICON_PRESET_DEFINITIONS: Readonly<Partial<Record<TextureMode, TextureIconPresetDefinition>>> = {
  cupertino: defineTextureIconPreset('default', CUPERTINO_MINIMAL_ICON_PRESET),
}

function resolveTextureIconPreset(
  texture: TextureMode,
  cache: Map<TextureMode, Partial<Record<IconSemanticId, IconGlyphId>>>,
  visiting: Set<TextureMode>
): Partial<Record<IconSemanticId, IconGlyphId>> {
  const cached = cache.get(texture)
  if (cached) return cached
  if (visiting.has(texture)) return {}

  visiting.add(texture)
  const definition = TEXTURE_ICON_PRESET_DEFINITIONS[texture]
  const base = definition?.extends
  const inheritedPreset =
    base && base !== 'default'
      ? resolveTextureIconPreset(base, cache, visiting)
      : {}

  const resolvedPreset: Partial<Record<IconSemanticId, IconGlyphId>> = {
    ...inheritedPreset,
    ...(definition?.overrides ?? {}),
  }

  visiting.delete(texture)
  cache.set(texture, resolvedPreset)
  return resolvedPreset
}

const TEXTURE_ICON_PRESETS: Readonly<Partial<Record<TextureMode, Partial<Record<IconSemanticId, IconGlyphId>>>>> = (() => {
  const cache = new Map<TextureMode, Partial<Record<IconSemanticId, IconGlyphId>>>()
  const visiting = new Set<TextureMode>()
  const presets: Partial<Record<TextureMode, Partial<Record<IconSemanticId, IconGlyphId>>>> = {}

  for (const texture of TEXTURE_VALUES) {
    presets[texture] = resolveTextureIconPreset(texture, cache, visiting)
  }

  return Object.freeze(presets)
})()

const ICON_CYCLE_OPTIONS: Partial<Record<IconSemanticId, readonly IconGlyphId[]>> = {
  'header.ai_manager': ['maximize_2', 'workflow', 'monitor'],
  'header.chat_mini': ['app_window', 'gallery_horizontal', 'monitor'],
  'header.properties': ['settings', 'workflow', 'spline'],
  'header.viewport': ['monitor', 'spline', 'terminal', 'workflow'],
}

const ICON_GLYPH_SET = new Set<IconGlyphId>(Object.keys(ICON_GLYPH_COMPONENTS) as IconGlyphId[])
const ICON_SEMANTIC_SET = new Set<IconSemanticId>(Object.keys(ICON_DEFAULT_GLYPHS) as IconSemanticId[])

export const ICON_GLYPH_IDS: readonly IconGlyphId[] = Object.freeze([...ICON_GLYPH_SET])
export const ICON_SEMANTIC_IDS: readonly IconSemanticId[] = Object.freeze([...ICON_SEMANTIC_SET])

export function isIconGlyphId(value: unknown): value is IconGlyphId {
  return typeof value === 'string' && ICON_GLYPH_SET.has(value as IconGlyphId)
}

export function isIconSemanticId(value: unknown): value is IconSemanticId {
  return typeof value === 'string' && ICON_SEMANTIC_SET.has(value as IconSemanticId)
}

export function sanitizeIconOverrideMap(value: unknown): IconOverrideMap {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
  const source = value as Record<string, unknown>
  const sanitized: IconOverrideMap = {}

  for (const [key, glyph] of Object.entries(source)) {
    if (!isIconSemanticId(key)) continue
    if (!isIconGlyphId(glyph)) continue
    sanitized[key] = glyph
  }

  return sanitized
}

export function resolveSemanticIconGlyph(
  semanticId: IconSemanticId,
  texture: TextureMode,
  overrides: IconOverrideMap = {}
): IconGlyphId {
  const overrideGlyph = overrides[semanticId]
  if (overrideGlyph) return overrideGlyph

  const textureGlyph = TEXTURE_ICON_PRESETS[texture]?.[semanticId]
  if (textureGlyph) return textureGlyph

  return ICON_DEFAULT_GLYPHS[semanticId]
}

export function resolveSemanticIconComponent(
  semanticId: IconSemanticId,
  texture: TextureMode,
  overrides: IconOverrideMap = {}
): LucideIcon {
  const glyph = resolveSemanticIconGlyph(semanticId, texture, overrides)
  if (texture === 'cupertino') {
    const customGlyphs = CUPERTINO_CUSTOM_GLYPH_COMPONENTS as Partial<Record<IconGlyphId, LucideIcon>>
    const customIcon = customGlyphs[glyph]
    if (customIcon) return customIcon
  }
  return ICON_GLYPH_COMPONENTS[glyph]
}

export function getNextSemanticIconGlyph(
  semanticId: IconSemanticId,
  currentGlyph: IconGlyphId
): IconGlyphId {
  const sequence = ICON_CYCLE_OPTIONS[semanticId]
  if (!sequence || sequence.length === 0) return currentGlyph
  const index = sequence.indexOf(currentGlyph)
  if (index < 0) return sequence[0]
  return sequence[(index + 1) % sequence.length]
}
