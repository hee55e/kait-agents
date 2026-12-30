import clsx from 'clsx'
import {
  Bot,
  ChevronDown,
  ChevronRight,
  Cpu,
  Database,
  Edit3,
  Filter,
  GripVertical,
  Loader2,
  Plus,
  Save,
  Settings,
  Trash2,
  Wrench,
  X,
  Sparkles,
  Zap,
  LayoutTemplate,
  Grid,
  Box,
  Layers,
  MessageSquare,
  Search,
  CheckCircle2,
  AlertCircle,
  HelpCircle,
  Clock,
  Code,
  Globe,
  Hand,
  GitMerge,
  Terminal,
  Route
} from 'lucide-react'
import React, { useEffect, useState, useCallback, useRef, useMemo, type CSSProperties, type ChangeEvent, type DragEvent, type ElementType } from 'react'
import ConnectorPresetCreationPicker from '../connectors/ConnectorPresetCreationPicker'
import { readProcessorPresetDraft, applyProcessorPresetConfig } from '../connectors/shared/connectorPresetProcessor'
import type { ConnectorPresetSnapshot } from '../connectors/shared/connectorPresetDraft'
import apiClient, { type ProcessorTypeInfo, type TemplateCatalogEntry, type TemplateFamily, type UTCPToolCategoryTreeNode } from '../../api/client'
import type { ProcessorUnit } from '../../api/aiCore.contract'

import type { ProcessorAgentProfileConfig } from '../../api/agents.contract'
import { loadGroupedFiltersCached } from '../../resources/groupedFilterResource'
import { loadToolDiscoveryCached } from '../../resources/toolDiscoveryResource'
import {
  loadAvailableSkillsCached,
  type AvailableSkillCatalogItem,
  type AvailableSkillCatalogLimitation,
  type AvailableSkillWorkDomainCatalogFacet,
} from '../../resources/skillDiscoveryResource'
import useStore from '../../stores/useStore'

import type { ConnectorProfileUseSiteContext } from '../../stores/uiStore'
import ToolSelector from '../properties/fields/ToolSelector'
import ProcessorSkillsPanel from './ProcessorSkillsPanel'

import ProcessorSubagentsPanel from './ProcessorSubagentsPanel'
import ProcessorConfigPresetsPanel from './ProcessorConfigPresetsPanel'
import SystemOneConfigEditor, { assertSystemOneConfigForSave } from './SystemOneConfigEditor'
import { SYSTEM_ONE_DEFAULT_CONFIG } from './systemOneConfig'
import { SchemaConfigField, RawConfigEditor } from './ProcessorSchemaFields'
import CompactionSummaryModelField, { type CompactionSummaryBinding } from '../properties/sections/CompactionSummaryModelField'
import {
  Field,
  toReadableLabel,
  CALM_CONTROL_FIELD_CLASSNAME,
  CALM_CONTROL_SELECT_CLASSNAME,
  CALM_CONTROL_TEXTAREA_CLASSNAME,
} from './ProcessorEditorField'

import { Modal } from '../ui/Modal'
import CommittedIntegerInput from '../ui/CommittedIntegerInput'
import Tooltip from '../ui/Tooltip'
import { useTranslation, type UseTranslationReturn, type TranslationKey } from '../../locales'
import {
  duplicateOAuthProfileIds,
  formatOAuthProfileLabel,
  formatOAuthProfileOptionLabel,
} from '../../utils/oauthProfilePresentation'
import { STUDIO_SHORTCUTS } from '../../features/shortcuts/registry'
import { formatShortcutLabel, useKeyboardShortcut } from '../../hooks/useKeyboardShortcut'
import { resolveModelCompatWarning } from '../../utils/modelCompatWarnings'
import RawJsonConfigEditor, { buildRawJsonConfigEditorLabels } from '../common/RawJsonConfigEditor'
import MarkdownStudio from '../common/MarkdownStudio'
import ExpandedEditorModal, { ExpandEditorButton } from '../common/ExpandedEditorModal'
import { getThemedToolIconStyle, isThemedToolIconUrl, ThemedToolIcon } from '../common/ThemedToolIcon'
import { providerEditorTheme } from '../common/providerBranding'
import {
  hasConfiguredProviderOptionValue,
  matchesProviderConfigCondition,
  replaceLlmProviderConfig,
  resolveProviderNestedConfigEffectiveValue,
} from '../common/providerConfigOptionStorage'
import {
  applyProcessorConfigOptionValue,
  applySchemaDefaults,
  buildSchemaView,
  canonicalizeProcessorForSave,
  getProcessorTypeValue,
  normalizeConfigSchema,
  readProcessorConfigOptionValue,
  patchProcessorSkillBindingConfig,
  patchProcessorSkillBindingsBulkConfig,
  patchOAuthAccountRoutingStrategy,
  patchOAuthSelectedProfile,
  type OAuthAccountRoutingStrategy,
  type ProcessorConfigSchema,
} from './processorEditorConfig'
import { buildFilterConfigBindingMap } from './filterConfigBinding'
import { PromptVariableAuthoring, PromptVariableSettings, type PromptVariablePolicy } from './PromptVariables'
import {
  completeProviderOAuthFlow,
  startProviderOAuthFlow,
  subscribeProviderOAuthDevicePolling,
  subscribeProviderOAuthRefresh,
  useProviderOAuthProfileLoadLifecycle,
  type ProviderOAuthRefreshEvent,
} from '../../services/providerOAuthFlow'

/**
 * Type Definitions
 */
interface ProcessorEditorProps {
  processorId?: string

  connectorProfileUseSiteContext?: ConnectorProfileUseSiteContext | null
  onClose?: () => void
  onSave?: (result: ProcessorData) => void
}

interface LLMProviderConfig {
  provider?: string
  model?: string
  api_key?: string
  api_key_env?: string
  auth_mode?: string
  oauth_profile_id?: string
  oauth_account_policy?: {
    strategy: OAuthAccountRoutingStrategy
    profiles?: Array<{ profile_id: string; enabled?: boolean; priority?: number }>
    session_affinity?: boolean
    anchor_profile_id?: string
  }
  base_url?: string
  temperature?: number
  max_tokens?: number
  top_p?: number
  top_k?: number
  thinking_budget_tokens?: number
  input_token_limit?: number
  max_input_tokens?: number
  context_window?: number
  reasoning?: Record<string, unknown>
  [key: string]: unknown
}

interface ProcessorConfig {
  llm_provider?: LLMProviderConfig
  system_prompt?: string
  prompt_variables?: PromptVariablePolicy
  tool_name?: string
  tool_args?: Record<string, unknown>
  error_handling?: string
  max_retries?: number
  timeout?: number | null
  method?: string
  url?: string
  headers?: Record<string, string>
  params?: Record<string, string>
  body?: unknown
  body_template?: string
  auth_type?: string
  api_key?: string
  api_key_env?: string
  retry?: number
  streaming_enabled?: boolean
  enable_tool_recursion?: boolean
  max_iterations?: number
  supports_vision?: boolean
  [key: string]: unknown
}

type ToolVisualTone = 'search' | 'action' | 'system'
const CALM_PANEL_FIELD_CLASSNAME =
  'calm-focus-field w-full bg-ide-panel border border-ide-border rounded px-3 py-2 text-sm text-ide-text focus:outline-none'

const TOOL_TONE_STYLES: Record<
  ToolVisualTone,
  {
    border: string
    hoverBorder: string
    badgeBorder: string
    badgeBg: string
    iconTone: string
  }
> = {
  search: {
    border: 'border-[var(--status-info-border)]/70',
    hoverBorder: 'hover:border-[var(--status-info-border)]',
    badgeBorder: 'border-[var(--status-info-border)]/65',
    badgeBg: 'bg-[var(--status-info-surface)]/70',
    iconTone: 'text-[var(--status-info-text)]',
  },
  action: {
    border: 'border-[var(--status-success-border)]/70',
    hoverBorder: 'hover:border-[var(--status-success-border)]',
    badgeBorder: 'border-[var(--status-success-border)]/65',
    badgeBg: 'bg-[var(--status-success-surface)]/70',
    iconTone: 'text-[var(--status-success-text)]',
  },
  system: {
    border: 'border-zinc-400/24',
    hoverBorder: 'hover:border-zinc-300/45',
    badgeBorder: 'border-zinc-300/25',
    badgeBg: 'bg-zinc-400/10',
    iconTone: 'text-ide-muted',
  },
}

const MODAL_SECTION_VISIBILITY_STYLE: CSSProperties = {
  contentVisibility: 'auto',
  containIntrinsicSize: '1px 560px',
}

const MODAL_SIDE_SECTION_VISIBILITY_STYLE: CSSProperties = {
  contentVisibility: 'auto',
  containIntrinsicSize: '1px 320px',
}

interface ProcessorData {
  processor_id?: string
  name: string
  description: string
  processor_type: string
  config: ProcessorConfig
  perception_config: Record<string, unknown>
  perception_pipeline: string[]
  allowed_tools: string[]
}

interface ProcessorTypeMeta extends ProcessorTypeInfo {
  type: string
  type_name: string
  label: string
  display_name: string
  deprecated?: boolean
  deprecated_by?: string
  config_schema?: ProcessorConfigSchema
  icon?: string
}

interface FilterInfo {
  filter_id: string
  name: string
  filter_type?: string
  output_type: string
  description?: string
  filter_variant?: 'base' | 'custom' | 'sandbox' | 'plugin' | 'unknown' | string
  filter_scope?: 'system' | 'user' | string
  is_system_filter?: boolean
  manifest?: {
    processor_config_key?: string
    processor_config_key_aliases?: unknown
    [key: string]: unknown
  }
}

interface GroupedFilters {
  [outputType: string]: FilterInfo[]
}

interface ToolDefinition {
  name: string
  display_name?: string
  description?: string
  category?: string
  subcategory?: string
  category_path?: string
  categoryPath?: string
  source?: 'utcp' | 'custom' | 'mcp'
  icon_url?: string
  tags?: string[]
  isMcpTool?: boolean
  connectorId?: string | null
  connectorDisplayName?: string
  connectorIconUrl?: string
  tool_provider?: {
    provider_type?: string
    config?: {
      mcpServers?: Record<string, unknown>
    }
  }
  metadata?: {
    connector_id?: string
    connector_display_name?: string
    connector_icon_url?: string
    server?: string
  }
}

interface UserToolResult {
  name: string
  display_name?: string
  description?: string
  category?: string
  subcategory?: string
  tags?: string[]
  definition?: ToolDefinition
}

interface ProviderInfo {
  provider: string
  display_name: string
}

interface ModelInfo {
  id: string
  display_name: string
  description?: string
  supports?: string[]
  context_window?: number
}

interface NativeTool {
  type?: string
  name?: string
  display_name?: string
  description?: string
  applies_to_models?: string[]
  applies_to_capabilities?: string[]
  compatibility?: {
    status?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
    warning?: string | null
    warning_i18n_key?: string | null
  }
}

interface ConfigOption {
  key: string
  type: string
  label: string
  description?: string
  helper?: string
  default?: unknown
  options?: Array<string | { value: string; label: string }>
  min?: number
  max?: number
  step?: number
  placeholder?: string
  applies_to_models?: string[]
  applies_to_capabilities?: string[]
  applies_to_auth_modes?: string[]
  storage_scope?: 'root' | string
  activation_requirement?: {
    when?: { field: string; value: unknown }
    any_of: string[]
    message: string
  }
  nested_options?: ConfigOption[]
  visible_when?: {
    field: string
    value?: unknown
    values?: unknown[]
  }
  compatibility?: {
    status?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
    warning?: string | null
    warning_i18n_key?: string | null
  }
}

interface AuthMethod {
  id: string
  label?: string
  kind?: string
}

interface OAuthProfile {
  display_name?: string | null
  enabled?: boolean
  priority?: number
  status?: string
  reauth_required?: boolean
  error_code?: string | null
  id: string
  label: string
  account_id?: string | null
  provider_email?: string | null
  project_id?: string | null
  expires_at?: number | null
  expired?: boolean
}

interface ProviderSchema {
  provider?: string
  auth_mode?: string | null
  display_name?: string
  supported_models?: ModelInfo[]
  config_options?: ConfigOption[]
  native_tools?: NativeTool[]
  auth_methods?: AuthMethod[]
  auth_default?: string
  model_verification?: {
    selected_model?: string | null
    matched_model_id?: string | null
    status?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
    verified?: boolean
    warning?: string | null
    warning_i18n_key?: string | null
  }
  tool_categories?: {
    native_tools?: {
      exclusive?: boolean
    }
    [key: string]: unknown
  }
}

interface StoreState {
  processors: ProcessorData[]
  setProcessors: (processors: ProcessorData[]) => void
  refreshProcessors: () => void
  nodes: Array<{ id: string; data?: { processorId?: string } }>
  updateNode: (nodeId: string, data: Record<string, unknown>) => void
  openFilterBrowser: (
    mode: string,
    callback: (filterIds: string[], configs: Record<string, unknown>, selectedTools?: string[]) => void,
    processorId?: string
  ) => void
  initFilterSelection: (filterIds: string[], configs: Record<string, unknown>, initialTools?: string[]) => void
  openConnectorsModal: (options?: {
    mode?: 'manage' | 'processor_tool_binding'
    processorId?: string | null
    processorName?: string | null
    connectorProfileUseSiteContext?: ConnectorProfileUseSiteContext | null
    callback?: (tools: string[], presetDraft?: ConnectorPresetSnapshot) => void
    presetDraft?: ConnectorPresetSnapshot
  }) => void
  initToolSelection: (tools: string[]) => void
}

const PROCESSOR_TEMPLATE_FAMILIES: TemplateFamily[] = ['llm_config', 'context_filter_combo', 'tool_combo']

type ProcessorTemplateApplyResult = {
  message: string
  warnings: string[]
}

function readTemplateStringArray(payload: Record<string, unknown>, key: string): string[] {
  const raw = payload[key]
  if (!Array.isArray(raw)) return []
  const seen = new Set<string>()
  const result: string[] = []
  for (const item of raw) {
    if (typeof item !== 'string') continue
    const value = item.trim()
    if (!value || seen.has(value)) continue
    seen.add(value)
    result.push(value)
  }
  return result
}

function readTemplateObject(payload: Record<string, unknown>, key: string): Record<string, unknown> {
  const raw = payload[key]
  return raw && typeof raw === 'object' && !Array.isArray(raw) ? { ...(raw as Record<string, unknown>) } : {}
}

function mergeTemplateLlmConfig(payload: Record<string, unknown>): ProcessorConfig {
  const nestedConfig = readTemplateObject(payload, 'config')
  const { config: _templateNestedConfig, ...rootConfig } = payload
  void _templateNestedConfig
  return {
    ...rootConfig,
    ...nestedConfig,
  } as ProcessorConfig
}

function resolveFilterRefsToIds(filterRefs: string[], groupedFilters: GroupedFilters): { ids: string[]; missing: string[] } {
  const byRef = new Map<string, string>()
  for (const filters of Object.values(groupedFilters)) {
    for (const filter of filters) {
      const candidates = [filter.filter_id, filter.filter_type, filter.name]
      for (const candidate of candidates) {
        const normalized = String(candidate || '').trim()
        if (normalized && !byRef.has(normalized)) {
          byRef.set(normalized, filter.filter_id)
        }
      }
    }
  }

  const ids: string[] = []
  const missing: string[] = []
  const seen = new Set<string>()
  for (const ref of filterRefs) {
    const resolved = byRef.get(ref)
    if (!resolved) {
      missing.push(ref)
      continue
    }
    if (seen.has(resolved)) continue
    seen.add(resolved)
    ids.push(resolved)
  }
  return { ids, missing }
}

function applyTemplateToProcessorDraft(
  current: ProcessorData,
  template: TemplateCatalogEntry,
  groupedFilters: GroupedFilters,
): { processor: ProcessorData; warnings: string[]; appliedFields: string[] } {
  const payload = template.payload || {}
  const warnings: string[] = []

  if (template.family === 'llm_config') {
    const nextConfig = mergeTemplateLlmConfig(payload)
    return {
      processor: {
        ...current,
        processor_type: 'llm',
        config: {
          ...current.config,
          ...nextConfig,
        },
      },
      warnings,
      appliedFields: ['config'],
    }
  }

  if (template.family === 'context_filter_combo') {
    const filterRefs = readTemplateStringArray(payload, 'filter_refs')
    const { ids, missing } = resolveFilterRefsToIds(filterRefs, groupedFilters)
    if (missing.length > 0) {
      warnings.push(`Missing filters: ${missing.join(', ')}`)
    }
    const configPatch = readTemplateObject(payload, 'perception_config_patch')
    const filterOverrides = readTemplateObject(payload, 'filter_overrides')
    if (Object.keys(filterOverrides).length > 0) {
      configPatch.filter_configs = {
        ...(readTemplateObject(configPatch, 'filter_configs')),
        ...filterOverrides,
      }
    }
    return {
      processor: {
        ...current,
        perception_pipeline: ids,
        perception_config: {
          ...current.perception_config,
          ...configPatch,
        },
      },
      warnings,
      appliedFields: ['perception_pipeline', 'perception_config'],
    }
  }

  if (template.family === 'tool_combo') {
    const toolRefs = readTemplateStringArray(payload, 'tool_refs')
    return {
      processor: {
        ...current,
        allowed_tools: toolRefs,
      },
      warnings,
      appliedFields: ['allowed_tools'],
    }
  }

  return {
    processor: current,
    warnings: [`Unsupported processor template family: ${template.family}`],
    appliedFields: [],
  }
}

interface PartConfig {
  labelKey?: TranslationKey
  shortLabelKey?: TranslationKey
  color: string
  bgColor: string
  borderColor: string
  singleton: boolean
  icon?: ElementType
}

interface FilterWithIndex {
  filterId: string
  filter: FilterInfo | null
  originalIndex: number
}

interface PerceptionPipelineViewProps {
  pipeline: string[]
  getFilterInfo: (filterId: string) => FilterInfo | null
  onRemove: (filterId: string) => void
  onMoveFilter: (fromIndex: number, toIndex: number) => void
  onReorderPipeline: (newPipeline: string[]) => void
}

interface DynamicConfigFieldProps {
  option: ConfigOption
  value: unknown
  onChange: (value: unknown) => void
  selectedModel?: string
  supportedModels?: ModelInfo[]
  selectedAuthMode?: string
  modelVerificationStatus?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
  t: UseTranslationReturn['t']
}

function sanitizeConnectorDisplayName(candidate: string | undefined, fallback: string): string {
  const raw = typeof candidate === 'string' ? candidate.trim() : ''
  if (!raw) return fallback
  if (raw.toLowerCase().startsWith('data:image/')) return fallback
  return raw
}

function sanitizeToolDisplayName(candidate: string | undefined, fallback: string): string {
  const raw = typeof candidate === 'string' ? candidate.trim() : ''
  if (!raw) return fallback
  if (raw.toLowerCase().startsWith('data:image/')) return fallback
  return raw
}

interface NestedConfigFieldProps {
  option: ConfigOption
  value: Record<string, unknown> | undefined
  onChange: (value: Record<string, unknown>) => void
  selectedModel?: string
  supportedModels?: ModelInfo[]
  selectedAuthMode?: string
  modelVerificationStatus?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
  t: UseTranslationReturn['t']
}

interface DragState {
  type: 'filter' | null
  data: { filterId: string; part: string } | null
}

interface DropTarget {
  type: 'filter'
  filterId: string
  part: string
}

// ContextBuilder output-lane settings.
const PART_CONFIG: Record<string, PartConfig> = {
  system_prompt_parts: {
    labelKey: 'processorEditor.parts.system',
    shortLabelKey: 'processorEditor.parts.systemShort',
    color: 'text-ide-accent',
    bgColor: 'bg-[var(--accent-palette-tag-bg)]',
    borderColor: 'border-[var(--accent-palette-tag-border)]',
    singleton: false,
    icon: Settings,
  },
  history_parts: {
    labelKey: 'processorEditor.parts.history',
    shortLabelKey: 'processorEditor.parts.historyShort',
    color: 'text-[var(--status-info-text)]',
    bgColor: 'bg-[var(--status-info-surface)]',
    borderColor: 'border-[var(--status-info-border)]',
    singleton: true,
    icon: Clock,
  },
  pre_input_context_parts: {
    labelKey: 'processorEditor.parts.preInputContext',
    shortLabelKey: 'processorEditor.parts.preInputContextShort',
    color: 'text-sky-400',
    bgColor: 'bg-sky-500/10',
    borderColor: 'border-sky-500/30',
    singleton: false,
    icon: Layers,
  },
  user_prompt_parts: {
    labelKey: 'processorEditor.parts.userPrompt',
    shortLabelKey: 'processorEditor.parts.userPromptShort',
    color: 'text-[var(--status-warning-text)]',
    bgColor: 'bg-[var(--status-warning-surface)]',
    borderColor: 'border-[var(--status-warning-border)]',
    singleton: true,
    icon: MessageSquare,
  },
  late_context_parts: {
    labelKey: 'processorEditor.parts.lateContext',
    shortLabelKey: 'processorEditor.parts.lateContextShort',
    color: 'text-[var(--status-success-text)]',
    bgColor: 'bg-[var(--status-success-surface)]',
    borderColor: 'border-[var(--status-success-border)]',
    singleton: false,
    icon: Sparkles,
  },
}

const PART_ORDER = [
  'system_prompt_parts',
  'history_parts',
  'pre_input_context_parts',
  'user_prompt_parts',
  'late_context_parts',
]
const DEFAULT_LLM_FILTER_ORDER = [
  'time',
  'ai_profile',
  'corpus',
  'system_prompt',
  'chat_history',
  'user_prompt',
] as const
type DefaultLlmFilterType = (typeof DEFAULT_LLM_FILTER_ORDER)[number]
const DEFAULT_LLM_FILTER_NAME_MAP: Record<DefaultLlmFilterType, string> = {
  time: 'Time Filter',
  ai_profile: 'AI Profile Filter',
  corpus: 'Corpus Filter',
  system_prompt: 'System Prompt Filter',
  chat_history: 'Chat History Filter',
  user_prompt: 'User Prompt Filter',
}

function normalizeFilterMeta(value: unknown): string {
  return String(value ?? '').trim().toLowerCase()
}

function scoreDefaultFilterCandidate(
  filter: FilterInfo,
  expectedType: DefaultLlmFilterType,
): number {
  let score = 0
  const normalizedName = normalizeFilterMeta(filter.name)
  const normalizedType = normalizeFilterMeta(filter.filter_type)
  const normalizedVariant = normalizeFilterMeta(filter.filter_variant)
  const normalizedScope = normalizeFilterMeta(filter.filter_scope)
  const expectedName = normalizeFilterMeta(DEFAULT_LLM_FILTER_NAME_MAP[expectedType])

  if (normalizedType === expectedType) score += 100
  if (normalizedName === expectedName) score += 50
  if (normalizedScope === 'system') score += 30
  if (filter.is_system_filter) score += 20
  if (normalizedVariant === 'base') score += 10

  return score
}

function resolveDefaultLlmPipeline(groupedFilters: GroupedFilters): string[] {
  const allFilters = Object.values(groupedFilters).flat()
  if (!allFilters.length) return []

  const selectedFilterIds: string[] = []
  const usedFilterIds = new Set<string>()

  for (const expectedType of DEFAULT_LLM_FILTER_ORDER) {
    const candidates = allFilters
      .filter((filter) => {
        if (!filter?.filter_id) return false
        const normalizedType = normalizeFilterMeta(filter.filter_type)
        const normalizedName = normalizeFilterMeta(filter.name)
        const expectedName = normalizeFilterMeta(DEFAULT_LLM_FILTER_NAME_MAP[expectedType])
        return normalizedType === expectedType || normalizedName === expectedName
      })
      .sort((a, b) => {
        const scoreDiff =
          scoreDefaultFilterCandidate(b, expectedType) -
          scoreDefaultFilterCandidate(a, expectedType)
        if (scoreDiff !== 0) return scoreDiff
        return String(a.filter_id).localeCompare(String(b.filter_id))
      })

    const selected = candidates.find((candidate) => !usedFilterIds.has(candidate.filter_id))
    if (!selected) continue

    usedFilterIds.add(selected.filter_id)
    selectedFilterIds.push(selected.filter_id)
  }

  return selectedFilterIds
}

function normalizeProcessorTypeInfo(raw: ProcessorTypeInfo): ProcessorTypeMeta {
  const canonicalType = typeof raw.type === 'string' && raw.type.trim()
    ? raw.type.trim()
    : (typeof raw.type_name === 'string' ? raw.type_name.trim() : '')
  const backendTypeName = typeof raw.type_name === 'string' && raw.type_name.trim()
    ? raw.type_name.trim()
    : canonicalType
  const displayName = typeof raw.display_name === 'string' && raw.display_name.trim()
    ? raw.display_name.trim()
    : (typeof raw.label === 'string' && raw.label.trim() ? raw.label.trim() : backendTypeName)

  return {
    ...raw,
    type: canonicalType,
    type_name: backendTypeName,
    label: displayName,
    display_name: displayName,
    deprecated: Boolean((raw as { deprecated?: boolean }).deprecated),
    deprecated_by: (raw as { deprecated_by?: string }).deprecated_by,
    config_schema: (raw as { config_schema?: ProcessorConfigSchema }).config_schema,
    icon: (raw as { icon?: string }).icon,
  }
}

// --- Icons & Helpers ---
const PROCESSOR_ICON_MAP: Record<string, ElementType> = {
  bot: Bot,
  cpu: Cpu,
  wrench: Wrench,
  globe: Globe,
  database: Database,
  terminal: Terminal,
  workflow: GitMerge,
  gitmerge: GitMerge,
  zap: Zap,
  code: Code,
  route: Route,
}

function getProcessorTypeIcon(typeInfo: ProcessorTypeMeta | null, fallbackType?: string): ElementType {
  if (typeInfo?.icon) {
    const iconKey = typeInfo.icon.toLowerCase()
    if (PROCESSOR_ICON_MAP[iconKey]) {
      return PROCESSOR_ICON_MAP[iconKey]
    }
  }

  switch ((fallbackType || typeInfo?.type || '').toLowerCase()) {
    case 'llm':
      return Bot
    case 'utcp':
    case 'tool':
      return Wrench
    case 'corpus':
      return Layers
    case 'http':
    case 'api':
      return Globe
    case 'code':
    case 'script':
      return Code
    case 'system_one':
      return Route
    default:
      return Cpu
  }
}

function getCanonicalProcessorTypeLabel(processorType: string): string {
  switch ((processorType || '').trim().toLowerCase()) {
    case 'llm':
      return 'LLM'
    case 'utcp':
      return 'UTCP'
    case 'corpus':
      return 'Corpus'
    case 'http':
      return 'HTTP'
    case 'code':
      return 'Code'
    case 'system_one':
      return 'System One'
    default:
      return toReadableLabel(processorType || 'processor')
  }
}

function getProcessorTypeOptionLabel(typeInfo: Pick<ProcessorTypeMeta, 'type' | 'type_name' | 'display_name' | 'label'>): string {
  const canonicalType = getProcessorTypeValue(typeInfo).trim().toLowerCase()
  const catalogLabel = (typeInfo.display_name || typeInfo.label || '').trim()

  switch (canonicalType) {
    case 'llm':
      return 'LLM (AI Model)'
    case 'utcp':
      return 'UTCP Processor'
    case 'corpus':
      return 'Corpus Processor'
    case 'http':
      return 'HTTP Processor'
    case 'code':
      return 'Code Processor'
    case 'system_one':
      return 'System One'
    default:
      return catalogLabel || getCanonicalProcessorTypeLabel(canonicalType)
  }
}

// --- Light Toggle Component ---
const LightToggle = ({ checked, onChange, label, subLabel, glowColor = 'green' }: {
  checked: boolean
  onChange: (checked: boolean) => void
  label: string
  subLabel?: string
  glowColor?: 'green' | 'blue' | 'purple' | 'amber' | 'red'
}) => {
  const getGlowClass = () => {
    switch (glowColor) {
      case 'green': return 'bg-[var(--status-success-text)] border-[var(--status-success-border)]'
      case 'blue': return 'bg-[var(--status-info-text)] border-[var(--status-info-border)]'
      case 'purple': return 'bg-ide-accent border-ide-accent'
      case 'amber': return 'bg-[var(--status-warning-text)] border-[var(--status-warning-border)]'
      case 'red': return 'bg-[var(--status-danger-text)] border-[var(--status-danger-border)]'
      default: return 'bg-[var(--status-success-text)] border-[var(--status-success-border)]'
    }
  }

  const getCheckClass = () => {
    switch (glowColor) {
      case 'green': return 'text-[var(--status-success-text)]'
      case 'blue': return 'text-[var(--status-info-text)]'
      case 'purple': return 'text-ide-accent'
      case 'amber': return 'text-[var(--status-warning-text)]'
      case 'red': return 'text-[var(--status-danger-text)]'
      default: return 'text-[var(--status-success-text)]'
    }
  }

  return (
    <div
      onClick={() => onChange(!checked)}
      className={clsx(
        "cursor-pointer rounded-lg p-3 transition-all duration-300 border flex items-center justify-between gap-3 group",
        checked
          ? clsx("bg-ide-surface border-ide-border", "hover:brightness-110")
          : "bg-ide-panel border-ide-border/70 hover:bg-ide-surface"
      )}
    >
      <div className="flex min-w-0 items-center gap-3">
        {/* The Light Indicator */}
        <div className={clsx(
          "w-4 h-4 shrink-0 rounded-full transition-all duration-500 border",
          checked
            ? getGlowClass()
            : "bg-ide-bg border-ide-border opacity-50"
        )} />

        <div className="min-w-0 flex flex-col">
          <span className={clsx(
            "text-sm font-medium transition-colors break-words",
            checked ? "text-ide-text" : "text-ide-muted"
          )}>
            {label}
          </span>
          {subLabel && (
            <span className="text-xs text-ide-muted opacity-80 break-words">{subLabel}</span>
          )}
        </div>
      </div>

      {/* Optional: Check mark or visual indicator on right */}
      {checked && (
        <CheckCircle2 size={16} className={clsx("opacity-50", getCheckClass())} />
      )}
    </div>
  )
}


/**
 * Processor Editor
 *
 * ProcessorUnit Create/Edit
 * - 기본 Info (name, description, processor_type)
 * - LLM Config (provider, model, temperature 등)
 * - Context Filter 조립 (perception_pipeline)
 * - Allowed Tools Settings
 */
function ProcessorEditor({ processorId, connectorProfileUseSiteContext, onClose, onSave }: ProcessorEditorProps) {
  const { t } = useTranslation()
  const rawJsonLabels = useMemo(() => buildRawJsonConfigEditorLabels(t), [t])
  const saveShortcutLabel = useMemo(() => formatShortcutLabel(STUDIO_SHORTCUTS.SAVE_ACTIVE_EDITOR), [])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)

  const [connectorPresetPending, setConnectorPresetPending] = useState(false)
  const creationPresetBase = useRef<{ tool_exposure_policy?: unknown } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [systemOneDraftValid, setSystemOneDraftValid] = useState(true)

  const storeActions = useMemo(() => {
    const state = useStore.getState() as unknown as StoreState
    return {
      setProcessors: state.setProcessors,
      updateNode: state.updateNode,
      openFilterBrowser: state.openFilterBrowser,
      initFilterSelection: state.initFilterSelection,
      openConnectorsModal: (state as any).openConnectorsModal,
      initToolSelection: state.initToolSelection,
      refreshProcessors: state.refreshProcessors,
    }
  }, [])

  // Processor 데이터
  const [processor, setProcessor] = useState<ProcessorData>({
    name: '',
    description: '',
    processor_type: 'llm',
    config: {},
    perception_config: {},
    perception_pipeline: [],
    allowed_tools: [],
  })
  const processorConfigRef = useRef<ProcessorConfig>(processor.config)

  useEffect(() => {
    processorConfigRef.current = processor.config || {}
  }, [processor.config])

  // 사용 가능한 필터 (그룹별)
  const [groupedFilters, setGroupedFilters] = useState<GroupedFilters>({})
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({
    system_prompt_parts: true,
    history_parts: true,
    pre_input_context_parts: true,
    user_prompt_parts: true,
    late_context_parts: true,
  })

  // 사용 가능한 도구 목록
  const [availableTools, setAvailableTools] = useState<ToolDefinition[]>([])
  const [toolCategoryTree, setToolCategoryTree] = useState<UTCPToolCategoryTreeNode[]>([])

  // 사용 가능한 Skill 목록 (first pass: DB UserSkill rows via adapter)
  const [availableSkills, setAvailableSkills] = useState<AvailableSkillCatalogItem[]>([])
  const [skillCatalogLimitations, setSkillCatalogLimitations] = useState<AvailableSkillCatalogLimitation[]>([])
  const [skillWorkDomains, setSkillWorkDomains] = useState<AvailableSkillWorkDomainCatalogFacet[] | null>(null)
  const [skillsLoading, setSkillsLoading] = useState(false)
  const [skillsError, setSkillsError] = useState<string | null>(null)
  const [skillsStatusMessage, setSkillsStatusMessage] = useState<string | null>(null)
  const [pendingSkillName, setPendingSkillName] = useState<string | null>(null)
  const [pendingSkillNames, setPendingSkillNames] = useState<string[]>([])
  const [bulkSkillBindingPending, setBulkSkillBindingPending] = useState(false)

  // Template Catalog 상태
  const [processorTemplates, setProcessorTemplates] = useState<TemplateCatalogEntry[]>([])
  const [templateCatalogLoading, setTemplateCatalogLoading] = useState(false)
  const [templateCatalogMessage, setTemplateCatalogMessage] = useState<ProcessorTemplateApplyResult | null>(null)
  const [applyingTemplateId, setApplyingTemplateId] = useState<string | null>(null)

  // Provider 관련 상태
  const [providers, setProviders] = useState<ProviderInfo[]>([])
  const [processorTypes, setProcessorTypes] = useState<ProcessorTypeMeta[]>([])
  const [providerSchema, setProviderSchema] = useState<ProviderSchema | null>(null)
  const [loadingSchema, setLoadingSchema] = useState(false)
  const [useCustomModel, setUseCustomModel] = useState(false)
  const [selectedSchemaMode, setSelectedSchemaMode] = useState<number | null>(null)

  // OAuth 관련 상태
  const [oauthLoading, setOauthLoading] = useState(false)
  const [oauthError, setOauthError] = useState<string | null>(null)
  const [oauthAuthUrl, setOauthAuthUrl] = useState<string | null>(null)
  const [manualOAuthState, setManualOAuthState] = useState<string | null>(null)
  const [manualRedirectUrl, setManualRedirectUrl] = useState('')
  const [oauthProfiles, setOauthProfiles] = useState<OAuthProfile[]>([])
  const [pendingProfileId, setPendingProfileId] = useState<string | null>(null)
  const defaultLlmPipelineAppliedRef = useRef(false)
  const [deviceFlow, setDeviceFlow] = useState<{
    state: string
    verification_uri?: string
    verification_uri_complete?: string
    user_code?: string
    interval?: number
    expires_at?: number
  } | null>(null)

  // 섹션 확장 상태
  const [expandedSections, setExpandedSections] = useState<Record<string, boolean>>({
    basic: true,
    config: true,
    filters: true,
    tools: false,
    nativeTools: false,
    toolRecursion: false
  })
  const [systemPromptExpanded, setSystemPromptExpanded] = useState(false)
  const systemPromptRef = useRef<HTMLTextAreaElement>(null)
  const expandedSystemPromptRef = useRef<HTMLTextAreaElement>(null)
  const [descriptionExpanded, setDescriptionExpanded] = useState(false)

  // Theme
  const { providerDisplay, providerClass, ProviderIcon, bgGradient, activeBorder, accentColor, glowShadow } = useMemo(() =>
    providerEditorTheme(processor.config?.provider as string | undefined),
    [processor.config?.provider]
  )

  const authMethods = providerSchema?.auth_methods || []
  const authDefault = providerSchema?.auth_default || authMethods[0]?.id
  const authMode = (processor.config?.auth_mode as string) || authDefault || ''
  const isOAuthMode = authMethods.some(
    (method) => (method.kind === 'oauth' || method.kind === 'device_code') && method.id === authMode
  )
  const currentProfileId = processor.config?.oauth_profile_id as string | undefined
  const { loadProfiles: loadOAuthProfiles } = useProviderOAuthProfileLoadLifecycle({
    provider: providerSchema?.provider,
    authMode,
    enabled: isOAuthMode,
    ownerKey: processorId,
  })

  const selectedProcessorTypeMeta = useMemo(() => {
    const currentType = processor.processor_type.trim()
    const matched = processorTypes.find((typeInfo) => getProcessorTypeValue(typeInfo) === currentType)
    if (matched) {
      return matched
    }
    if (!currentType) {
      return null
    }
    const canonicalLabel = getCanonicalProcessorTypeLabel(currentType)
    return {
      type: currentType,
      type_name: currentType,
      label: canonicalLabel,
      display_name: canonicalLabel,
      description: `${canonicalLabel} processor`,
      category: 'runtime',
      icon:
        currentType === 'llm'
          ? 'bot'
          : currentType === 'utcp'
            ? 'wrench'
            : currentType === 'corpus'
              ? 'database'
              : currentType === 'system_one'
                ? 'route'
                : 'cpu',
    } satisfies ProcessorTypeMeta
  }, [processorTypes, processor.processor_type])

  const visibleProcessorTypes = useMemo(() => {
    const currentType = processor.processor_type.trim()
    const filtered = processorTypes.filter((typeInfo) => !typeInfo.deprecated || getProcessorTypeValue(typeInfo) === currentType)
    if (!currentType) {
      return filtered
    }
    const hasCurrentType = filtered.some((typeInfo) => getProcessorTypeValue(typeInfo) === currentType)
    if (hasCurrentType || !selectedProcessorTypeMeta) {
      return filtered
    }
    return [selectedProcessorTypeMeta, ...filtered]
  }, [processorTypes, processor.processor_type, selectedProcessorTypeMeta])

  const selectedConfigSchema = useMemo(
    () => normalizeConfigSchema(selectedProcessorTypeMeta?.config_schema),
    [selectedProcessorTypeMeta],
  )

  const schemaView = useMemo(
    () => buildSchemaView(selectedConfigSchema, processor.config, selectedSchemaMode),
    [selectedConfigSchema, processor.config, selectedSchemaMode],
  )

  const filterInfoById = useMemo(() => {
    const next = new Map<string, FilterInfo>()
    for (const group of Object.values(groupedFilters)) {
      for (const filter of group) {
        if (filter?.filter_id) {
          next.set(filter.filter_id, filter)
        }
      }
    }
    return next
  }, [groupedFilters])

  const availableToolIndex = useMemo(() => {
    const byName = new Map<string, ToolDefinition>()
    const byDataImage = new Map<string, ToolDefinition>()

    for (const tool of availableTools) {
      if (tool?.name && !byName.has(tool.name)) {
        byName.set(tool.name, tool)
      }
      if (typeof tool?.icon_url === 'string' && tool.icon_url.startsWith('data:image/') && !byDataImage.has(tool.icon_url)) {
        byDataImage.set(tool.icon_url, tool)
      }
    }

    return { byName, byDataImage }
  }, [availableTools])

  const resolveToolDefinition = useCallback((toolName: string) => {
    const normalized = (toolName || '').trim()
    if (!normalized) return undefined
    if (normalized.toLowerCase().startsWith('data:image/')) {
      return availableToolIndex.byDataImage.get(normalized)
    }
    return availableToolIndex.byName.get(normalized)
  }, [availableToolIndex])

  // Helper to get tool icon
  const getToolIcon = useCallback((toolName: string, iconSize = 12) => {
    const normalized = (toolName || '').trim()
    const tool = resolveToolDefinition(normalized)
    const iconClassName = iconSize >= 14 ? 'w-4 h-4' : 'w-3 h-3'
    const fallbackTextClassName = iconSize >= 14 ? 'text-sm' : 'text-xs'
    const fallbackWrenchSize = iconSize
    // If it's a known native tool/MCP tool with icon_url, use it
    if (tool?.icon_url) {
      if (isThemedToolIconUrl(tool.icon_url)) {
        return <ThemedToolIcon iconUrl={tool.icon_url} className={iconClassName} style={getThemedToolIconStyle(tool.icon_url)} />
      }
      if (tool.icon_url.startsWith('data:image/')) {
        return <img src={tool.icon_url} alt={tool.display_name || tool.name || 'tool'} className={clsx(iconClassName, 'object-contain rounded-sm')} />
      }
      if (tool.icon_url.startsWith('http') || tool.icon_url.startsWith('/')) {
        return (
          <img
            src={tool.icon_url}
            alt={toolName}
            className={clsx(iconClassName, 'object-contain')}
            onError={(e) => { (e.target as HTMLImageElement).style.display = 'none' }}
          />
        )
      }
      if (tool.icon_url.match(/\p{Emoji}/u) || tool.icon_url.length <= 2) {
        return <span className={clsx(fallbackTextClassName, 'leading-none grayscale-0')}>{tool.icon_url}</span>
      }
    }
    return <Wrench size={fallbackWrenchSize} className="opacity-50" />
  }, [resolveToolDefinition])

  const inferToolVisualTone = useCallback((toolName: string, tool?: ToolDefinition): ToolVisualTone => {
    if (tool?.isMcpTool || toolName.toLowerCase().includes('mcp')) {
      return 'system'
    }

    const category = ((tool?.category || '') as string).toLowerCase()
    const tags = (tool?.tags || []).map((tag) => String(tag).toLowerCase())

    if (category.includes('search') || tags.includes('search')) return 'search'
    if (category.includes('system') || tags.includes('system')) return 'system'
    if (category.includes('action') || tags.includes('action')) return 'action'
    return 'action'
  }, [])

  const getToolTileMeta = useCallback(
    (toolName: string) => {
      const normalized = (toolName || '').trim()
      const normalizedLower = normalized.toLowerCase()
      const matchedTool = resolveToolDefinition(normalized)

      const toolLabel = sanitizeToolDisplayName(
        matchedTool?.display_name || matchedTool?.name || normalized,
        normalizedLower.startsWith('data:image/') ? 'MCP Tool' : (normalized || 'Tool')
      )
      const tone = inferToolVisualTone(normalized, matchedTool)
      const toneStyle = TOOL_TONE_STYLES[tone]

      return {
        iconNode: getToolIcon(toolName, 14),
        tone,
        toneStyle,
        label: toolLabel,
        description: sanitizeToolDisplayName(matchedTool?.description || t('processorEditor.toolMetadataUnavailable'), toolLabel),
      }
    },
    [getToolIcon, inferToolVisualTone, resolveToolDefinition, t]
  )

  const compactAllowedToolTiles = useMemo(
    () =>
      (processor.allowed_tools || []).map((toolName) => ({
        toolName,
        ...getToolTileMeta(toolName),
      })),
    [getToolTileMeta, processor.allowed_tools]
  )

  // 데이터 로드
  useEffect(() => {
    loadData()
  }, [processorId])

  useEffect(() => {
    let cancelled = false
    setTemplateCatalogLoading(true)
    Promise.all(
      PROCESSOR_TEMPLATE_FAMILIES.map((family) =>
        apiClient.listTemplateFamily(family, { scope: 'all', status: 'active' }).catch(() => [] as TemplateCatalogEntry[])
      )
    )
      .then((groups) => {
        if (cancelled) return
        setProcessorTemplates(groups.flat())
      })
      .finally(() => {
        if (!cancelled) setTemplateCatalogLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    defaultLlmPipelineAppliedRef.current = false
  }, [processorId])

  useEffect(() => {
    setSelectedSchemaMode(null)
  }, [processor.processor_type])

  useEffect(() => {
    if (loading) return
    if (defaultLlmPipelineAppliedRef.current) return
    if (processor.processor_type !== 'llm') return

    if (processor.perception_pipeline.length > 0) {
      defaultLlmPipelineAppliedRef.current = true
      return
    }

    if (Object.keys(groupedFilters).length === 0) return

    const defaultPipeline = resolveDefaultLlmPipeline(groupedFilters)
    defaultLlmPipelineAppliedRef.current = true
    if (!defaultPipeline.length) return

    setProcessor((prev) => {
      if (prev.processor_type !== 'llm' || prev.perception_pipeline.length > 0) {
        return prev
      }
      return { ...prev, perception_pipeline: defaultPipeline }
    })
  }, [loading, groupedFilters, processor.processor_type, processor.perception_pipeline.length])

  const loadData = async () => {
    setLoading(true)
    setError(null)
    setSkillsError(null)
    setSkillsStatusMessage(null)

    try {
      // Editor data and catalogs are independent. Start the edit payload immediately so
      // a slow discovery/catalog request cannot delay the actual processor read.
      setSkillsLoading(true)
      const processorRequest = processorId
        ? apiClient.getProcessor(processorId)
        : Promise.resolve(null)
      const [
        { utcpTools, userTools: userToolsResult, categoryTree },
        filters,
        providersResult,
        typesResult,
        skillCatalogResult,
        proc,
      ] = await Promise.all([
        loadToolDiscoveryCached().catch(() => ({ utcpTools: [], userTools: [], categoryTree: [] })),
        loadGroupedFiltersCached().catch(() => ({})),
        apiClient.listProviders().catch(() => ({ providers: [] })),
        apiClient.listProcessorTypes().catch(() => []),
        loadAvailableSkillsCached(),
        processorRequest,
      ])

      setGroupedFilters(filters as unknown as GroupedFilters)
      setAvailableSkills(skillCatalogResult.skills || [])
      setSkillCatalogLimitations(skillCatalogResult.limitations || [])
      setSkillWorkDomains(skillCatalogResult.workDomains)
      if (skillCatalogResult.stale && skillCatalogResult.revalidating) {
        setSkillsStatusMessage('Updating Skill catalog…')
        loadAvailableSkillsCached({ force: true })
          .then((freshCatalog) => {
            setAvailableSkills(freshCatalog.skills || [])
            setSkillCatalogLimitations(freshCatalog.limitations || [])
            setSkillWorkDomains(freshCatalog.workDomains)
            setSkillsStatusMessage(null)
          })
          .catch((revalidateError) => {
            console.warn('[ProcessorEditor] Skill catalog revalidation failed:', revalidateError)
            setSkillsStatusMessage(null)
            setSkillsError(t('processorEditor.errors.catalogRefresh'))
          })
          .finally(() => setSkillsLoading(false))
      }

      // UTCP 도구와 사용자 도구 병합
      const staticTools = ((utcpTools as any).tools || utcpTools || []) as ToolDefinition[]
      const userTools: ToolDefinition[] = ((userToolsResult || []) as UserToolResult[]).map((t) => {
        const def = t.definition || {}
        const isMcp = t.category === 'mcp' || (def as any).tool_provider?.provider_type === 'mcp'
        const metadata = (def as any).metadata || {}

        // MCP 커넥터 ID 추출
        let connectorId: string | null = null

        if (isMcp) {
          connectorId = metadata.connector_id || null
          if (!connectorId && metadata.server) {
            connectorId = metadata.server
          }
          if (!connectorId) {
            const mcpServers = (def as any).tool_provider?.config?.mcpServers
            if (mcpServers && typeof mcpServers === 'object') {
              const serverNames = Object.keys(mcpServers)
              if (serverNames.length > 0) {
                connectorId = serverNames[0]
              }
            }
          }
          if (!connectorId && t.name) {
            const match = t.name.match(/^(?:mcp_)?([^_]+)_/)
            if (match) {
              connectorId = match[1]
            }
          }
          connectorId = connectorId || 'unknown-server'
        }

        const connectorDisplayName = isMcp
          ? sanitizeConnectorDisplayName(
            metadata.connector_display_name || t.display_name || undefined,
            connectorId || 'MCP Server'
          )
          : undefined
        const connectorIconUrl = isMcp
          ? (metadata.connector_icon_url || (def as any).icon_url || undefined)
          : undefined

        return {
          ...def,
          name: t.name,
          display_name: t.display_name || t.name,
          description: t.description,
          category: isMcp ? 'mcp' : (t.category || 'custom'),
          subcategory: isMcp ? `mcp/${connectorId}` : t.subcategory,
          category_path: isMcp ? `mcp/${connectorId}` : ((def as any).category_path || (t as any).category_path),
          source: isMcp ? 'mcp' : 'custom',
          isMcpTool: isMcp,
          connectorId: isMcp ? connectorId : null,
          connectorDisplayName,
          connectorIconUrl,
          icon_url: isMcp ? (connectorIconUrl || (def as any).icon_url || '🔌') : ((def as any).icon_url || '🔧'),
          tags: [...(t.tags || []), ...(isMcp ? ['mcp'] : [])],
        }
      })
      setAvailableTools([...staticTools, ...userTools])
      setToolCategoryTree(Array.isArray(categoryTree) ? categoryTree : [])
      setProviders((providersResult as any).providers || providersResult || [])
      const normalizedTypes = ((typesResult || []) as ProcessorTypeInfo[]).map(normalizeProcessorTypeInfo)
      normalizedTypes.sort((a, b) => a.display_name.localeCompare(b.display_name))
      setProcessorTypes(normalizedTypes)

      // 기존 프로세서 로드 (Edit 모드)
      if (processorId && proc) {
        // ✅ FLAT 구조 유지 (config.provider, config.model)
        // 레거시 llm_provider가 있으면 FLAT으로 마이그레이션
        let config: ProcessorConfig = proc.config || {}
        if (proc.processor_type === 'llm' && config.llm_provider) {
          const llmProvider = config.llm_provider as LLMProviderConfig
          // llm_provider를 FLAT으로 펼침 (root level 우선)
          const flattenedConfig: ProcessorConfig = { ...config }
          if (!flattenedConfig.provider && llmProvider.provider) flattenedConfig.provider = llmProvider.provider
          if (!flattenedConfig.model && llmProvider.model) flattenedConfig.model = llmProvider.model
          if (!flattenedConfig.api_key && llmProvider.api_key) flattenedConfig.api_key = llmProvider.api_key
          if (!flattenedConfig.api_key_env && llmProvider.api_key_env) flattenedConfig.api_key_env = llmProvider.api_key_env
          if (!flattenedConfig.base_url && llmProvider.base_url) flattenedConfig.base_url = llmProvider.base_url
          if (!flattenedConfig.temperature && llmProvider.temperature) flattenedConfig.temperature = llmProvider.temperature
          if (!flattenedConfig.max_tokens && llmProvider.max_tokens) flattenedConfig.max_tokens = llmProvider.max_tokens
          if (!flattenedConfig.top_p && llmProvider.top_p) flattenedConfig.top_p = llmProvider.top_p
          if (!flattenedConfig.top_k && llmProvider.top_k) flattenedConfig.top_k = llmProvider.top_k
          if (!flattenedConfig.reasoning && llmProvider.reasoning) flattenedConfig.reasoning = llmProvider.reasoning
          // llm_provider 제거
          delete flattenedConfig.llm_provider
          config = flattenedConfig
        }

        // 🔄 allowed_tools 동기화
        // MCP connector tools have two names:
        // - display/provider-native name (metadata.original_tool_name / target_tool_name)
        // - canonical UTCP/UserTool name (t.name) that must be persisted in allowed_tools.
        const allToolNames = new Set([...staticTools, ...userTools].map(t => t.name))
        const toolAliasToCanonical = new Map<string, string>()
        for (const tool of userTools) {
          if (!tool?.name) continue
          const def = tool as unknown as Record<string, unknown>
          const metadata = (def.metadata && typeof def.metadata === 'object') ? def.metadata as Record<string, unknown> : {}
          const provider = (def.tool_provider && typeof def.tool_provider === 'object') ? def.tool_provider as Record<string, unknown> : {}
          const providerConfig = (provider.config && typeof provider.config === 'object') ? provider.config as Record<string, unknown> : {}
          const aliases = [
            metadata.original_tool_name,
            metadata.original_name,
            providerConfig.target_tool_name,
            providerConfig.tool_name,
          ]
          for (const alias of aliases) {
            if (typeof alias === 'string' && alias.trim() && !allToolNames.has(alias.trim())) {
              toolAliasToCanonical.set(alias.trim(), tool.name)
            }
          }
        }
        const seenAllowedTools = new Set<string>()
        const validAllowedTools = (proc.allowed_tools || []).flatMap((toolName: string) => {
          const canonicalToolName = toolAliasToCanonical.get(toolName) || toolName
          const exists = allToolNames.has(canonicalToolName)
          if (!exists) {
            console.warn(`[ProcessorEditor] Tool '${toolName}'() no longer exists and was removed`)
            return []
          }
          if (seenAllowedTools.has(canonicalToolName)) {
            return []
          }
          seenAllowedTools.add(canonicalToolName)
          return [canonicalToolName]
        })

        setProcessor({
          processor_id: proc.processor_id || processorId,
          name: proc.name || '',
          description: proc.description || '',
          processor_type: proc.processor_type || 'llm',
          config: config,
          perception_config: proc.perception_config || {},
          perception_pipeline: proc.perception_pipeline || [],
          allowed_tools: validAllowedTools,
        })
      }
    } catch (err) {
      console.error('Failed to load data:', err)
      setError(t('processorEditor.errors.load'))
    } finally {
      setLoading(false)
      setSkillsLoading(false)
    }
  }

  const loadProviderSchema = async (provider: string) => {
    setLoadingSchema(true)
    try {
      const currentModel = (
        ((processor.config?.model as string) || '').trim() ||
        ((processor.config?.model_override as string) || '').trim() ||
        undefined
      )
      const currentAuthMode =
        typeof processor.config?.auth_mode === 'string' && processor.config.auth_mode.trim()
          ? processor.config.auth_mode.trim()
          : null
      const schema = await apiClient.getProviderSchema(provider, currentModel, currentAuthMode)
      setProviderSchema(schema as unknown as ProviderSchema)

      if (currentModel && schema?.supported_models) {
        const modelExists = ((schema.supported_models || []) as unknown as ModelInfo[]).some((m) => m.id === currentModel)
        if (!modelExists) {
          setUseCustomModel(true)
        }
      }
    } catch (err) {
      console.error('Failed to load provider schema:', err)
      setProviderSchema(null)
    } finally {
      setLoadingSchema(false)
    }
  }

  // Provider 또는 Model 변경 시 스키마 재로드
  useEffect(() => {
    const provider = processor.config?.provider as string | undefined

    if (processor.processor_type === 'llm' && provider) {
      loadProviderSchema(provider)
    } else {
      setProviderSchema(null)
      setUseCustomModel(false)
    }
  }, [processor.processor_type, processor.config?.provider, processor.config?.model, processor.config?.model_override, processor.config?.auth_mode])

  useEffect(() => {
    if (!providerSchema?.supported_models || providerSchema.supported_models.length === 0) {
      return
    }
    const currentModel = (
      ((processor.config?.model as string) || '').trim() ||
      ((processor.config?.model_override as string) || '').trim()
    )
    if (!currentModel) {
      return
    }
    const modelExists = providerSchema.supported_models.some((modelInfo) => modelInfo.id === currentModel)
    setUseCustomModel(!modelExists)
  }, [providerSchema?.supported_models, processor.config?.model, processor.config?.model_override])

  // 필드 업데이트
  const handleChange = useCallback((field: keyof ProcessorData, value: unknown) => {
    setProcessor((prev) => ({ ...prev, [field]: value }))
  }, [])

  const handleProcessorTypeChange = useCallback((nextType: string) => {
    const nextTypeInfo = processorTypes.find((typeInfo) => getProcessorTypeValue(typeInfo) === nextType) || null
    const nextSchema = normalizeConfigSchema(nextTypeInfo?.config_schema)

    setProcessor((prev) => ({
      ...prev,
      processor_type: nextType,
      config: nextType === 'system_one'
        ? structuredClone(SYSTEM_ONE_DEFAULT_CONFIG) as unknown as ProcessorConfig
        : applySchemaDefaults(prev.config, nextSchema),
      allowed_tools: nextType === 'system_one' ? [] : prev.allowed_tools,
      perception_pipeline: nextType === 'system_one' ? [] : prev.perception_pipeline,
      perception_config: nextType === 'system_one' ? {} : prev.perception_config,
    }))
  }, [processorTypes])

  // Config 필드 업데이트
  const handleConfigChange = useCallback((field: string, value: unknown) => {
    setProcessor((prev) => ({
      ...prev,
      config: { ...prev.config, [field]: value },
    }))
  }, [])

  const handleConfigOptionChange = useCallback((option: ConfigOption, value: unknown) => {
    setProcessor((prev) => ({
      ...prev,
      config: applyProcessorConfigOptionValue(prev.config, option, value),
    }))
  }, [])

  // LLM Provider 필드 업데이트 (FLAT 구조: config.provider, config.model 등)
  const handleLLMProviderChange = useCallback((field: string, value: unknown) => {
    setProcessor((prev) => ({
      ...prev,
      config: {
        ...prev.config,
        [field]: value,
      },
    }))
  }, [])

  useEffect(() => {
    if (processor.processor_type !== 'llm') return
    const model = ((processor.config?.model as string) || '').trim()
    const legacyOverride = ((processor.config?.model_override as string) || '').trim()
    if (model || !legacyOverride) return
    setProcessor((prev) => ({
      ...prev,
      config: {
        ...prev.config,
        model: legacyOverride,
        model_override: undefined,
      },
    }))
  }, [processor.processor_type, processor.config?.model, processor.config?.model_override])

  const handleProviderSelect = useCallback((nextProvider: string) => {
    const previousOwnedKeys = (providerSchema?.config_options || [])
      .map((option) => option.key)
      .filter((key): key is string => typeof key === 'string' && key.length > 0)
    setProcessor((prev) => ({
      ...prev,
      config: replaceLlmProviderConfig(prev.config, nextProvider, { previousOwnedKeys }),
    }))
    setUseCustomModel(false)
  }, [providerSchema?.config_options])

  const resolveProfileId = useCallback((profiles: OAuthProfile[], preferredId?: string | null) => {
    const selectableProfiles = profiles.filter((profile) => profile.enabled !== false && !profile.reauth_required)
    if (!selectableProfiles.length) return null
    if (preferredId && selectableProfiles.some((p) => p.id === preferredId)) {
      return preferredId
    }
    const defaultProfile = selectableProfiles.find((p) => p.id === 'default')
    return defaultProfile?.id || selectableProfiles[0].id
  }, [])

  const applyProfiles = useCallback((profiles: OAuthProfile[], preferredId?: string | null, currentId?: string | null) => {
    setOauthProfiles(profiles)
    const resolvedId = resolveProfileId(profiles, preferredId ?? currentId ?? null)
    setProcessor((prev) => ({
      ...prev,
      config: patchOAuthSelectedProfile(prev.config, resolvedId || undefined, profiles),
    }))
  }, [resolveProfileId])

  const applyProfilesRef = useRef(applyProfiles)
  useEffect(() => {
    applyProfilesRef.current = applyProfiles
  }, [applyProfiles])

  useEffect(() => {
    if (providerSchema?.provider && authDefault && !processor.config?.auth_mode) {
      handleConfigChange('auth_mode', authDefault)
    }
  }, [providerSchema?.provider, authDefault])

  useEffect(() => {
    if (!isOAuthMode) {
      setManualOAuthState(null)
      setManualRedirectUrl('')
      setDeviceFlow(null)
      setOauthLoading(false)
      setOauthAuthUrl(null)
      setOauthProfiles([])
      setPendingProfileId(null)
      setOauthError(null)
    }
  }, [isOAuthMode])

  useEffect(() => {
    let cancelled = false
    const fetchProfiles = async () => {
      if (!providerSchema?.provider || !isOAuthMode) {
        setOauthProfiles([])
        return
      }
      await loadOAuthProfiles({
        onProfiles: (profiles) => {
          if (!cancelled) {
            applyProfilesRef.current(profiles as OAuthProfile[], pendingProfileId, currentProfileId ?? null)
          }
        },
        onError: () => {
          if (!cancelled) {
            setOauthProfiles([])
          }
        },
      })
    }
    fetchProfiles()
    return () => { cancelled = true }
  }, [providerSchema?.provider, authMode, isOAuthMode, pendingProfileId, currentProfileId, loadOAuthProfiles])

  useEffect(() => {
    if (!deviceFlow || !providerSchema?.provider) return
    return subscribeProviderOAuthDevicePolling({
      provider: providerSchema.provider,
      flow: deviceFlow,
      onSuccess: () => {
        setDeviceFlow(null)
        setOauthLoading(false)
      },
      onError: (message) => {
        setDeviceFlow(null)
        setOauthLoading(false)
        setOauthError(message)
        setPendingProfileId(null)
      },
    })
  }, [deviceFlow?.state, providerSchema?.provider])

  useEffect(() => {
    return subscribeProviderOAuthRefresh((event: ProviderOAuthRefreshEvent) => {
      const provider = providerSchema?.provider
      if (!provider || (event.provider && event.provider !== provider)) return
      if (event.status === 'error') {
        setDeviceFlow(null)
        setOauthLoading(false)
        setOauthError(event.message || t('settings.providers.errors.oauth'))
        setPendingProfileId(null)
        return
      }
      setOauthError(null)
      void loadOAuthProfiles({
        onProfiles: (profiles) => {
          applyProfilesRef.current(profiles as OAuthProfile[], pendingProfileId, currentProfileId ?? null)
          setPendingProfileId(null)
          setOauthLoading(false)
          setManualOAuthState(null)
          setManualRedirectUrl('')
        },
        onError: () => {
          setOauthLoading(false)
          setOauthError(t('processorEditor.errors.oauthRefresh'))
        },
      })
    })
  }, [providerSchema?.provider, authMode, pendingProfileId, currentProfileId, loadOAuthProfiles, t])

  const handleOAuthConnect = async () => {
    if (deviceFlow?.state) {
      try {
        await apiClient.cancelProviderOAuth(providerSchema?.provider || '', deviceFlow.state)
      } catch {
        // Best-effort replacement of a pending login.
      }
      setDeviceFlow(null)
    }
    if (!providerSchema?.provider) return
    setOauthError(null)
    setOauthLoading(true)
    try {
      const start = await startProviderOAuthFlow({
        provider: providerSchema.provider,
        profileId: null,
        authMode: authMode || null,
        intent: oauthProfiles.length > 0 ? 'add' : 'connect',
      })
      const returnedProfileId = start.profile_id
      setPendingProfileId(returnedProfileId || null)
      const authUrl = (start as any).authorization_url
      if (authUrl) {
        setOauthAuthUrl(authUrl)
        const popup = window.open(authUrl, `oauth_${providerSchema.provider}`, 'width=520,height=720')
        if (!popup) {
          setOauthError(t('processorEditor.errors.popupBlocked'))
          setOauthLoading(false)
        }
        setManualOAuthState((start as any).state || null)
        setManualRedirectUrl('')
        return
      }
      const verificationUri = (start as any).verification_uri_complete || (start as any).verification_uri
      if (verificationUri) {
        setOauthAuthUrl(verificationUri)
        const popup = window.open(verificationUri, `oauth_${providerSchema.provider}`, 'width=520,height=720')
        if (!popup) {
          setOauthError(t('processorEditor.errors.popupBlocked'))
          setOauthLoading(false)
        }
      }
      setDeviceFlow({
        state: (start as any).state,
        verification_uri: (start as any).verification_uri,
        verification_uri_complete: (start as any).verification_uri_complete,
        user_code: (start as any).user_code,
        interval: (start as any).interval,
        expires_at: (start as any).expires_at,
      })
    } catch (e) {
      setOauthLoading(false)
      setPendingProfileId(null)
      setOauthError(t('processorEditor.errors.oauthStart'))
    }
  }

  const handleOAuthComplete = async () => {
    if (!providerSchema?.provider || !manualOAuthState || !manualRedirectUrl.trim()) return
    setOauthError(null)
    setOauthLoading(true)
    try {
      await completeProviderOAuthFlow(providerSchema.provider, manualOAuthState, manualRedirectUrl.trim())
      await loadOAuthProfiles({
        onProfiles: (profiles) => {
          applyProfilesRef.current(profiles as OAuthProfile[], pendingProfileId, currentProfileId ?? null)
          setPendingProfileId(null)
          setManualOAuthState(null)
          setManualRedirectUrl('')
          setOauthLoading(false)
        },
        onError: () => {
          setOauthLoading(false)
          setPendingProfileId(null)
          setOauthError(t('processorEditor.errors.oauthRefresh'))
        },
      })
    } catch (e) {
      setOauthLoading(false)
      setPendingProfileId(null)
      setOauthError(t('processorEditor.errors.oauthComplete'))
    }
  }

  // 필터 Add
  const handleAddFilter = useCallback((filter: FilterInfo) => {
    const filterId = filter.filter_id
    setProcessor((prev) => {
      if (prev.perception_pipeline.includes(filterId)) return prev
      return {
        ...prev,
        perception_pipeline: [...prev.perception_pipeline, filterId],
      }
    })
  }, [])

  // 필터 제거
  const handleRemoveFilter = useCallback((filterId: string) => {
    setProcessor((prev) => ({
      ...prev,
      perception_pipeline: prev.perception_pipeline.filter((id) => id !== filterId),
    }))
  }, [])

  // 필터 순서 변경
  const handleMoveFilter = useCallback((fromIndex: number, toIndex: number) => {
    setProcessor((prev) => {
      const newPipeline = [...prev.perception_pipeline]
      const [moved] = newPipeline.splice(fromIndex, 1)
      newPipeline.splice(toIndex, 0, moved)
      return { ...prev, perception_pipeline: newPipeline }
    })
  }, [])

  // 파이프라인 전체 재정렬
  const handleReorderPipeline = useCallback((newPipeline: string[]) => {
    setProcessor((prev) => ({ ...prev, perception_pipeline: newPipeline }))
  }, [])

  const refreshSkillCatalog = useCallback(async (options: { force?: boolean } = {}) => {
    setSkillsLoading(true)
    setSkillsError(null)
    try {
      const catalog = await loadAvailableSkillsCached({ force: options.force })
      setAvailableSkills(catalog.skills || [])
      setSkillCatalogLimitations(catalog.limitations || [])
      setSkillWorkDomains(catalog.workDomains)
    } catch (err) {
      console.error('Failed to load skills:', err)
      setSkillsError(t('processorEditor.errors.skillsRefresh'))
    } finally {
      setSkillsLoading(false)
    }
  }, [t])

  const handleToggleSkillBinding = useCallback(async (skillName: string, enabled: boolean) => {
    if (!processorId) {
      setSkillsError(t('processorEditor.saveBeforeSkills'))
      return
    }

    setPendingSkillName(skillName)
    setSkillsError(null)

    const previousConfig = processorConfigRef.current || {}
    setProcessor((prev) => {
      const nextConfig = patchProcessorSkillBindingConfig(prev.config || {}, skillName, enabled)
      processorConfigRef.current = nextConfig
      return {
        ...prev,
        config: nextConfig,
      }
    })

    try {
      const binding = await apiClient.setProcessorSkillBinding(skillName, processorId, enabled)
      const nextConfig = patchProcessorSkillBindingConfig(previousConfig, skillName, enabled, binding.skills)

      setProcessor((prev) => {
        const confirmedConfig = patchProcessorSkillBindingConfig(prev.config || {}, skillName, enabled, binding.skills)
        processorConfigRef.current = confirmedConfig
        return {
          ...prev,
          config: confirmedConfig,
        }
      })

      const currentStore = useStore.getState() as unknown as StoreState
      storeActions.setProcessors(
        currentStore.processors.map((item) =>
          item.processor_id === processorId
            ? {
              ...item,
              config: nextConfig,
            }
            : item
        )
      )
    } catch (err) {
      console.error('Failed to update skill binding:', err)
      processorConfigRef.current = previousConfig
      setProcessor((prev) => ({ ...prev, config: previousConfig }))
      const apiError = err as { response?: { data?: { detail?: string } }; message?: string }
      setSkillsError(apiError.response?.data?.detail || apiError.message || t('processorEditor.errors.skillBinding'))
    } finally {
      setPendingSkillName(null)
    }
  }, [processorId, storeActions, t])

  const handleBulkToggleSkillBindings = useCallback(async (
    skillNames: string[],
    mode: 'enable' | 'disable' | 'replace',
  ) => {
    if (!processorId) {
      setSkillsError(t('processorEditor.saveBeforeSkills'))
      return
    }
    const normalizedNames = Array.from(new Set(skillNames.map((name) => String(name || '').trim()).filter(Boolean)))
    const previousConfig = processorConfigRef.current || {}
    setPendingSkillNames(normalizedNames)
    setBulkSkillBindingPending(true)
    setSkillsError(null)

    setProcessor((prev) => {
      const nextConfig = patchProcessorSkillBindingsBulkConfig(prev.config || {}, normalizedNames, mode)
      processorConfigRef.current = nextConfig
      return { ...prev, config: nextConfig }
    })

    try {
      const binding = await apiClient.setProcessorSkillBindingsBulk(processorId, normalizedNames, mode)
      const confirmedConfig = patchProcessorSkillBindingsBulkConfig(previousConfig, normalizedNames, mode, binding.skills)
      processorConfigRef.current = confirmedConfig
      setProcessor((prev) => ({ ...prev, config: patchProcessorSkillBindingsBulkConfig(prev.config || {}, normalizedNames, mode, binding.skills) }))
      const currentStore = useStore.getState() as unknown as StoreState
      storeActions.setProcessors(
        currentStore.processors.map((item) => item.processor_id === processorId ? { ...item, config: confirmedConfig } : item),
      )
    } catch (err) {
      console.error('Failed to update bulk skill bindings:', err)
      processorConfigRef.current = previousConfig
      setProcessor((prev) => ({ ...prev, config: previousConfig }))
      const apiError = err as { response?: { data?: { detail?: string } }; message?: string }
      setSkillsError(apiError.response?.data?.detail || apiError.message || t('processorEditor.errors.skillBindings'))
    } finally {
      setPendingSkillNames([])
      setBulkSkillBindingPending(false)
    }
  }, [processorId, storeActions, t])

  const handleRefreshSkillCatalog = useCallback(() => {
    void refreshSkillCatalog({ force: true })
  }, [refreshSkillCatalog])

  const handleAgentProfileChange = useCallback((agents: ProcessorAgentProfileConfig) => {
    setProcessor((prev) => {
      const nextConfig = { ...prev.config, agents }
      processorConfigRef.current = nextConfig
      return { ...prev, config: nextConfig }
    })

    if (processorId) {
      const currentStore = useStore.getState() as unknown as StoreState
      storeActions.setProcessors(
        currentStore.processors.map((item) =>
          item.processor_id === processorId
            ? { ...item, config: { ...(item.config || {}), agents } }
            : item
        ),
      )
    }
  }, [processorId, storeActions])

  const handleOpenToolBrowser = useCallback(() => {
    storeActions.initToolSelection(processor.allowed_tools || [])
    storeActions.openConnectorsModal({
      mode: 'processor_tool_binding',
      processorId,
      processorName: processor.name || null,
      connectorProfileUseSiteContext,
      presetDraft: readProcessorPresetDraft(processor.allowed_tools || [], processor.config, { editorDraft: true }),
      callback: (selectedTools: string[], presetDraft?: ConnectorPresetSnapshot) => {
        setProcessor((prev) => ({
          ...prev,
          allowed_tools: Array.isArray(selectedTools) ? selectedTools : prev.allowed_tools,
          config: presetDraft ? applyProcessorPresetConfig(prev.config, presetDraft) : prev.config,
        }))
      },
    })
  }, [connectorProfileUseSiteContext, processor.allowed_tools, processor.config, processor.name, processorId, storeActions])

  const handleOpenSystemOneConnectors = useCallback(() => {
    storeActions.openConnectorsModal({ mode: 'manage' })
  }, [storeActions])

  const handleOpenFilterSelector = useCallback(() => {
    const filterConfigBindings = buildFilterConfigBindingMap(groupedFilters)
    const extractedConfigs: Record<string, unknown> = {}
    const processorConfig = (processor as any)?.config || {}

    Object.entries(filterConfigBindings).forEach(([filterType, binding]) => {
      const candidateKeys = [binding.primaryKey, ...binding.aliases]
      const matchedKey = candidateKeys.find(
        (key) => Object.prototype.hasOwnProperty.call(processorConfig, key) && processorConfig[key] != null
      )
      if (matchedKey) {
        extractedConfigs[filterType] = processorConfig[matchedKey]
      }
    })

    storeActions.initFilterSelection(processor.perception_pipeline, extractedConfigs, processor.allowed_tools || [])
    storeActions.openFilterBrowser('select', (selectedFilterIds, filterConfigs, selectedTools) => {
      const updatedConfig = { ...(processor as any)?.config }
      Object.entries(filterConfigs).forEach(([filterType, cfg]) => {
        const binding = filterConfigBindings[filterType]
        const fallbackKey = filterType ? `${filterType}_filter` : ''
        const configKey = binding?.primaryKey || fallbackKey
        if (configKey) {
          updatedConfig[configKey] = cfg
        }
      })
      setProcessor((prev) => ({
        ...prev,
        perception_pipeline: selectedFilterIds,
        config: updatedConfig,
        allowed_tools: Array.isArray(selectedTools) ? selectedTools : prev.allowed_tools,
      }))
    }, processorId)
  }, [groupedFilters, processor, processorId, storeActions])

  const handleApplyProcessorTemplate = useCallback(async (template: TemplateCatalogEntry) => {
    setApplyingTemplateId(template.template_id)
    setTemplateCatalogMessage(null)
    try {
      const { processor: nextProcessor, warnings, appliedFields } = applyTemplateToProcessorDraft(
        processor,
        template,
        groupedFilters,
      )
      setProcessor(nextProcessor)
      setTemplateCatalogMessage({
        message: `${template.name} applied to ${appliedFields.length > 0 ? appliedFields.join(', ') : 'draft'}. Save to persist.`,
        warnings,
      })
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Failed to apply template.'
      setTemplateCatalogMessage({ message, warnings: [] })
    } finally {
      setApplyingTemplateId(null)
    }
  }, [groupedFilters, processor])

  const handleConfigPresetActivated = useCallback((activatedProcessor: ProcessorUnit) => {
    const activatedConfig = (activatedProcessor.config || {}) as ProcessorConfig
    processorConfigRef.current = activatedConfig
    setProcessor((prev) => ({
      ...prev,
      config: activatedConfig,
    }))

    const activatedId = activatedProcessor.processor_id || activatedProcessor.id || processorId
    if (activatedId) {
      const currentStore = useStore.getState() as unknown as StoreState
      storeActions.setProcessors(
        currentStore.processors.map((item) =>
          item.processor_id === activatedId
            ? ({
              ...item,
              ...activatedProcessor,
              processor_id: activatedId,
              config: activatedConfig,
            } as ProcessorData)
            : item
        )
      )
      storeActions.refreshProcessors()
    }
  }, [processorId, storeActions])

  // Save
  const handleSave = async () => {
    if (connectorPresetPending && !processorId && processor.processor_type === 'llm') return
    if (!processor.name.trim()) {
      setError(t('processorEditor.errors.nameRequired'))
      return
    }

    if (processor.processor_type === 'llm') {
      if (!processor.config?.provider) {
        setError(t('processorEditor.errors.providerRequired'))
        return
      }
      if (!(processor.config?.model as string)?.trim()) {
        setError(t('processorEditor.errors.modelRequired'))
        return
      }
    }

    let processorForSave = processor
    if (processor.processor_type === 'system_one') {
      if (!systemOneDraftValid) {
        setError(t('processorEditor.systemOne.pendingDraft'))
        return
      }
      try {
        const config = assertSystemOneConfigForSave(processor.config)
        processorForSave = {
          ...processor,
          config: config as unknown as ProcessorConfig,
          allowed_tools: [],
          perception_pipeline: [],
          perception_config: {},
        }
      } catch {
        setError(t('processorEditor.systemOne.validationTitle'))
        return
      }
    }

    setSaving(true)
    setError(null)

    try {
      const payload: ProcessorData = canonicalizeProcessorForSave(processorForSave, processorTypes)
      const currentStore = useStore.getState() as unknown as StoreState
      const currentProcessors = currentStore.processors
      const currentNodes = currentStore.nodes

      let result: ProcessorData
      if (processorId) {
        result = await apiClient.updateProcessor(processorId, payload) as ProcessorData
        storeActions.setProcessors(
          currentProcessors.map((p) =>
            p.processor_id === processorId ? result : p
          )
        )
        currentNodes.forEach((node) => {
          if (node.data?.processorId === processorId) {
            storeActions.updateNode(node.id, { label: result.name })
          }
        })
      } else {
        result = await apiClient.createProcessor(payload) as ProcessorData
        storeActions.setProcessors([...currentProcessors, result])
      }

      storeActions.refreshProcessors()
      onSave?.(result)
      onClose?.()
    } catch (err) {
      console.error('Failed to save processor:', err)
      const apiError = err as { response?: { data?: { detail?: string } }; message?: string }
      setError(t('processorEditor.errors.save', { message: apiError.response?.data?.detail || apiError.message || '' }))
    } finally {
      setSaving(false)
    }
  }

  useKeyboardShortcut({
    shortcut: STUDIO_SHORTCUTS.SAVE_ACTIVE_EDITOR,
    onTrigger: () => handleSave(),
    enabled: !loading && !saving,
    target: typeof document !== 'undefined' ? document : null,
    preventDefault: true,
    stopPropagation: false,
    capture: true,
  })

  // 필터 Info 조회
  const getFilterInfo = useCallback(
    (filterId: string): FilterInfo | null => filterInfoById.get(filterId) || null,
    [filterInfoById]
  )

  // 섹션 토글
  const toggleSection = (section: string) => {
    setExpandedSections((prev) => ({ ...prev, [section]: !prev[section] }))
  }

  // 그룹 토글
  const toggleGroup = (group: string) => {
    setExpandedGroups((prev) => ({ ...prev, [group]: !prev[group] }))
  }

  const resolvedProfileId = resolveProfileId(oauthProfiles, currentProfileId ?? null)
  const duplicateOAuthProfileIdSet = useMemo(() => duplicateOAuthProfileIds(oauthProfiles), [oauthProfiles])
  const activeProfile = resolvedProfileId
    ? oauthProfiles.find((profile) => profile.id === resolvedProfileId)
    : undefined
  const authModeOption = providerSchema?.config_options?.find((opt) => opt.key === 'auth_mode')
  const configOptions = (providerSchema?.config_options || []).filter(
    (opt) => opt.key !== 'auth_mode' && opt.key !== 'model_override'
  )
  const supportedModels = providerSchema?.supported_models || []
  const hasSupportedModels = supportedModels.length > 0
  const currentModel = (
    ((processor.config?.model as string) || '').trim() ||
    ((processor.config?.model_override as string) || '').trim()
  )
  const currentModelInList = currentModel
    ? supportedModels.some((modelInfo) => modelInfo.id === currentModel)
    : false
  // The separate-summary-model toggle is a token_settings option (storage_scope:
  // root), so it is stored flat on the processor config — the same place the
  // compaction interpreter reads it. The binding editor has to mount in this
  // surface as well: rendering the toggle without it promised provider/model/
  // capacity controls that were unreachable here.
  const summaryModelEnabled = processor.config?.compaction_summary_model_enabled === true
  const rawSummaryBinding = processor.config?.compaction_summary_llm
  const summaryBinding: CompactionSummaryBinding | undefined =
    rawSummaryBinding && typeof rawSummaryBinding === 'object' && !Array.isArray(rawSummaryBinding)
      ? (rawSummaryBinding as CompactionSummaryBinding)
      : undefined
  const modelVerificationStatus = providerSchema?.model_verification?.status || (currentModel && !currentModelInList ? 'unverified' : 'unspecified')
  const modelVerificationWarning = resolveModelCompatWarning(
    t,
    providerSchema?.model_verification?.warning,
    providerSchema?.model_verification?.warning_i18n_key
  )
  const isUnverifiedModel = modelVerificationStatus === 'unverified'
  const handleSelectModelFromList = useCallback(() => {
    if (currentModel && hasSupportedModels && !currentModelInList) {
      handleLLMProviderChange('model', '')
    }
    setUseCustomModel(false)
  }, [currentModel, hasSupportedModels, currentModelInList, handleLLMProviderChange])
  const handleSelectCustomModelInput = useCallback(() => {
    setUseCustomModel(true)
  }, [])
  const isXaiOAuthProvider = ['grok', 'xai', 'xai-oauth'].includes(String(providerSchema?.provider || '').toLowerCase())
  const oauthAuthPageHint = isXaiOAuthProvider
    ? t('modelCompat.oauthAuthPageXaiHint')
    : t('modelCompat.oauthAuthPageHint')
  const oauthManualPasteHint = isXaiOAuthProvider
    ? t('modelCompat.oauthPasteXaiManualCodeHint')
    : t('modelCompat.oauthPasteCodeOrRedirectHint')
  const redirectPlaceholder = (() => {
    const provider = providerSchema?.provider
    if (isXaiOAuthProvider) {
      return t('processorEditor.oauthRedirectPlaceholder', { url: 'http://127.0.0.1:56121/callback?code=...' })
    }
    if (provider === 'openai' || provider === 'openai-codex') {
      return t('processorEditor.oauthRedirectPlaceholder', { url: 'http://127.0.0.1:1455/auth/callback?code=...' })
    }
    if (provider === 'google-gemini-cli') {
      return t('processorEditor.oauthRedirectPlaceholder', { url: 'http://localhost:8085/oauth2callback?code=...' })
    }
    if (provider === 'antigravity') {
      return t('processorEditor.oauthRedirectPlaceholder', { url: 'http://localhost:51121/oauth-callback?code=...' })
    }
    return t('processorEditor.oauthRedirectPlaceholder', { url: 'http://127.0.0.1:1455/auth/callback?code=...' })
  })()

  const processorTemplateGroups = useMemo(() => {
    const labelByFamily: Record<TemplateFamily, string> = {
      llm_config: t('processorEditor.templateFamilies.llmConfig'),
      context_filter_combo: t('processorEditor.templateFamilies.contextStack'),
      tool_combo: t('processorEditor.templateFamilies.toolCombo'),
      ai_blueprint: t('processorEditor.templateFamilies.aiBlueprint'),
      ai_profile: t('processorEditor.templateFamilies.aiProfile'),
      corpus_bundle: t('processorEditor.templateFamilies.corpusBundle'),
      trigger: t('processorEditor.templateFamilies.trigger'),
    }
    return PROCESSOR_TEMPLATE_FAMILIES
      .map((family) => ({
        family,
        label: labelByFamily[family],
        templates: processorTemplates.filter((template) => template.family === family),
      }))
      .filter((group) => group.templates.length > 0)
  }, [processorTemplates, t])

  if (loading) {
    return (
      <Modal
        open={true}
        onClose={onClose}
        closeOnOverlay={false}
        closeOnEsc={false}
        size="sm"
      >
        <div className="p-8 text-center">
          <Loader2 className="loading-spinner text-ide-accent mx-auto" size={32} />
          <p className="text-ide-muted mt-4">{t('common.loading')}</p>
        </div>
      </Modal>
    )
  }

  // --- Render Helpers ---
  const renderProviderBadge = () => (
    <div className={clsx("label-surface surface-outline flex max-w-full items-center gap-2 rounded-full px-3 py-1.5 shadow-none",
      providerClass
    )}>
      {ProviderIcon && <ProviderIcon size={16} />}
      <span className="truncate text-xs font-bold uppercase tracking-wider">{providerDisplay || 'Unknown Provider'}</span>
    </div>
  )

  const renderProcessorTypeTag = () => {
    const canonicalType = processor.processor_type
    const TypeIcon = getProcessorTypeIcon(selectedProcessorTypeMeta, canonicalType)
    const typeLabel = getCanonicalProcessorTypeLabel(canonicalType)
    const catalogLabel = selectedProcessorTypeMeta?.display_name?.trim()
    const title = catalogLabel && catalogLabel.toLowerCase() !== typeLabel.toLowerCase()
      ? `${typeLabel} · catalog: ${catalogLabel}`
      : typeLabel

    return (
      <div title={title} className="label-surface surface-outline flex max-w-full items-center gap-1.5 rounded-full px-2 py-0.5 text-[10px] font-medium uppercase text-ide-muted">
        <TypeIcon size={12} />
        <span className="truncate">{typeLabel}</span>
      </div>
    )
  }

  return (
    <Modal
      open={true}
      onClose={onClose}
      closeOnOverlay={false}
      closeOnEsc={false}
      size="full"
      mobileLayout="fullscreen"
      className="modal-solid w-full !max-w-[1400px] flex flex-col p-0 bg-ide-bg overflow-hidden"
    >
      {/* --- Mobile Header: Compact App Bar --- */}
      <div className="border-b border-ide-border/70 px-4 py-3 lg:hidden">
        <div className="flex items-start gap-3">
          <div className={clsx("mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-ide-border/70 bg-ide-surface", providerClass)}>
            {ProviderIcon ? <ProviderIcon size={20} /> : <Cpu size={20} />}
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex items-start gap-2">
              <h2 className="min-w-0 flex-1 break-words text-[15px] font-semibold leading-5 text-ide-text">
                {processor.name || t('processorEditor.newProcessor')}
              </h2>
              <button
                onClick={onClose}
                className="-mr-1 rounded-lg p-2 text-ide-muted transition-colors hover:bg-ide-surface hover:text-ide-text"
                aria-label={t('processorEditor.closeEditor')}
              >
                <X size={18} />
              </button>
            </div>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              {renderProcessorTypeTag()}
              {processor.processor_type === 'llm' && renderProviderBadge()}
            </div>
          </div>
        </div>
      </div>

      {/* --- Desktop Header: Identity & Actions --- */}
      <div className={clsx("relative hidden shrink-0 overflow-hidden bg-gradient-to-r p-4 sm:p-6 lg:flex lg:p-7 lg:flex-col lg:gap-4 xl:flex-row xl:items-center xl:justify-between", bgGradient)}>
        <div className="absolute inset-0 bg-grid-white/[0.02] bg-[length:20px_20px]" />

        <div className="relative z-10 flex min-w-0 flex-1 items-start gap-3 sm:items-center sm:gap-5 lg:gap-6">
          <div className={clsx("flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border border-white/10 bg-ide-surface sm:h-12 sm:w-12", providerClass)}>
            {ProviderIcon ? <ProviderIcon size={32} /> : <Cpu size={32} />}
          </div>

          <div className="min-w-0 flex flex-1 flex-col gap-1">
            <div className="flex flex-wrap items-center gap-2 sm:gap-3">
              <h2 className="min-w-0 break-words text-xl font-bold text-ide-text tracking-tight sm:text-2xl">
                {processor.name || t('processorEditor.newProcessor')}
              </h2>
              {renderProcessorTypeTag()}
            </div>
            <div className="flex min-w-0 items-center gap-3 text-sm text-ide-muted">
              <span className="block max-w-full truncate opacity-80 sm:max-w-[400px]">
                {processor.description || t('processorEditor.noDescription')}
              </span>
            </div>
          </div>
        </div>

        <div className="relative z-10 grid w-full grid-cols-1 gap-2 sm:flex sm:w-auto sm:flex-wrap sm:items-center sm:gap-3 xl:justify-end">
          {processor.processor_type === 'llm' && renderProviderBadge()}
          <div className="mx-2 hidden h-8 w-px bg-ide-border xl:block" />
          <button
            onClick={handleSave}
            disabled={saving || (connectorPresetPending && !processorId && processor.processor_type === 'llm')}
            className={clsx(
              "w-full justify-center px-4 py-2.5 rounded-lg flex items-center gap-2 font-medium transition-all active:scale-95 sm:w-auto sm:px-5",
              saving ? "bg-ide-surface text-ide-muted cursor-wait" : "bg-ide-accent text-white hover:brightness-110",
              glowShadow
            )}
            title={t('processorEditor.saveShortcut', { shortcut: saveShortcutLabel })}
          >
            {saving ? <Loader2 size={18} className="animate-spin" /> : <Save size={18} />}
            {saving ? t('processorEditor.saving') : t('processorEditor.saveProcessor')}
          </button>
          <button
            onClick={onClose}
            className="justify-self-start p-2.5 rounded-lg hover:bg-ide-surface text-ide-muted hover:text-ide-text transition-colors sm:justify-self-auto"
          >
            <X size={20} />
          </button>
        </div>
      </div>

      {error && (
        <div className="shrink-0 border-b border-[var(--status-danger-border)] bg-[var(--status-danger-surface)] px-4 py-3 text-sm text-[var(--status-danger-text)]">
          {error}
        </div>
      )}

      {/* --- Main Editor Layout --- */}
      <div className="flex-1 min-h-0 overflow-y-auto lg:overflow-hidden">
        <div className="min-h-full flex flex-col xl:h-full xl:flex-row">

          {/* LEFT: Configuration Hub (Scrollable) */}
          <div className="flex-1 min-w-0 overflow-visible bg-ide-bg p-4 sm:p-6 lg:overflow-y-auto lg:p-8">
            <div className="grid grid-cols-1 gap-8 max-w-4xl mx-auto">

              {(templateCatalogLoading || processorTemplateGroups.length > 0 || templateCatalogMessage) && (
                <div className="settings-glass-section rounded-2xl overflow-hidden shadow-none" style={MODAL_SECTION_VISIBILITY_STYLE}>
                  <div className="label-surface settings-strip px-6 py-4 flex min-w-0 flex-wrap items-center justify-between gap-3">
                    <div className="flex min-w-0 items-center gap-2">
                      <LayoutTemplate size={16} className="text-ide-accent" />
                      <div className="min-w-0">
                        <span className="block truncate text-sm font-semibold uppercase tracking-wider text-ide-text">{t('processorEditor.templateCatalog')}</span>
                        <span className="block truncate text-2xs text-ide-muted">{t('processorEditor.templateDescription')}</span>
                      </div>
                    </div>
                    {templateCatalogLoading && (
                      <span className="inline-flex items-center gap-1.5 text-xs text-ide-muted">
                        <Loader2 size={12} className="animate-spin" /> Loading
                      </span>
                    )}
                  </div>

                  <div className="space-y-4 p-4 sm:p-5">
                    {processorTemplateGroups.length === 0 && templateCatalogLoading && (
                      <div className="text-xs text-ide-muted">{t('processorEditor.loadingTemplates')}</div>
                    )}

                    {processorTemplateGroups.map((group) => (
                      <div key={group.family} className="space-y-2">
                        <div className="flex items-center justify-between gap-3">
                          <div className="text-[10px] font-bold uppercase tracking-wider text-ide-muted">{group.label}</div>
                          <div className="text-[10px]">{group.templates.length}</div>
                        </div>
                        <div className="flex flex-wrap gap-2">
                          {group.templates.map((template) => (
                            <button
                              key={template.template_id}
                              type="button"
                              onClick={() => void handleApplyProcessorTemplate(template)}
                              disabled={Boolean(applyingTemplateId)}
                              className="group inline-flex max-w-full items-center gap-2 rounded-full bg-ide-control-bg px-3 py-1.5 text-xs font-medium text-ide-text transition-colors hover:bg-ide-hover disabled:cursor-wait disabled:opacity-60"
                              title={template.description || template.name}
                            >
                              {applyingTemplateId === template.template_id ? (
                                <Loader2 size={12} className="shrink-0 animate-spin text-ide-accent" />
                              ) : (
                                <Sparkles size={12} className="shrink-0" />
                              )}
                              <span className="truncate">{template.name}</span>
                              <span className="rounded-full px-1.5 py-0.5 text-[9px] uppercase tracking-wide text-ide-muted">
                                {template.scope}
                              </span>
                            </button>
                          ))}
                        </div>
                      </div>
                    ))}

                    {templateCatalogMessage && (
                      <div className="rounded-xl px-3 py-2 text-xs text-ide-text">
                        <div>{templateCatalogMessage.message}</div>
                        {templateCatalogMessage.warnings.length > 0 && (
                          <div className="mt-1 text-[var(--status-warning-text)]">
                            {templateCatalogMessage.warnings.join(' · ')}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {!processorId && processor.processor_type === 'llm' && (
                <ConnectorPresetCreationPicker
                  onPendingChange={setConnectorPresetPending}
                  canInitialize={() => !processorConfigRef.current.connector_preset_configs && !(processor.allowed_tools || []).length}
                  onChange={(snapshot) => {
                    const base = creationPresetBase.current ?? { tool_exposure_policy: processorConfigRef.current.tool_exposure_policy }
                    creationPresetBase.current = base
                    setProcessor(prev => {
                      const { tool_exposure_policy: _previousPreset, ...config } = prev.config
                      return { ...prev,
                        allowed_tools: snapshot?.allowed_tools || [],
                        config: applyProcessorPresetConfig(base.tool_exposure_policy === undefined ? config : { ...config, ...base },
                          snapshot || { allowed_tools: [], connector_settings: {} }),
                      }
                    })
                  }}
                />
              )}
              {processorId && (
                <ProcessorConfigPresetsPanel
                  processorId={processorId}
                  config={(processor.config || {}) as Record<string, unknown>}
                  onActivated={handleConfigPresetActivated}
                />
              )}

              {/* 1. Core Config Card */}
              <div className="settings-glass-section rounded-2xl overflow-hidden group shadow-none" style={MODAL_SECTION_VISIBILITY_STYLE}>
                <div className="label-surface settings-strip px-6 py-4 flex items-center gap-2">
                  <Settings size={16} className={clsx("group-hover:scale-110 transition-transform", providerClass)} />
                  <span className="font-semibold text-sm text-ide-text uppercase tracking-wider">{t('processorEditor.coreConfiguration')}</span>
                </div>

                <div className="grid grid-cols-1 gap-4 p-4 sm:gap-6 sm:p-6 md:grid-cols-2">
                  <div className="col-span-2 md:col-span-1">
                    <Field label={t('processorEditor.name')}>
                      <input
                        type="text"
                        value={processor.name}
                        onChange={(e: ChangeEvent<HTMLInputElement>) => handleChange('name', e.target.value)}
                        placeholder={t('processorEditor.namePlaceholder')}
                        className={CALM_CONTROL_FIELD_CLASSNAME}
                      />
                    </Field>
                  </div>
                  <div className="col-span-2 md:col-span-1">
                    <Field label={t('processorEditor.type')}>
                      <div className="relative">
                        <select
                          value={processor.processor_type}
                          onChange={(e: ChangeEvent<HTMLSelectElement>) => handleProcessorTypeChange(e.target.value)}
                          className={CALM_CONTROL_SELECT_CLASSNAME}
                        >
                          {visibleProcessorTypes.length > 0 ? (
                            visibleProcessorTypes.map((typeInfo) => {
                              const typeValue = getProcessorTypeValue(typeInfo)
                              const typeLabel = getProcessorTypeOptionLabel(typeInfo)
                              return (
                                <option key={typeValue} value={typeValue}>
                                  {typeLabel}
                                  {typeInfo.deprecated ? t('processorEditor.deprecatedSuffix') : ''}
                                </option>
                              )
                            })
                          ) : (
                            <option value={processor.processor_type}>{processor.processor_type || 'llm'}</option>
                          )}
                        </select>
                        <ChevronDown size={16} className="absolute right-3 top-1/2 -translate-y-1/2 text-ide-muted pointer-events-none" />
                      </div>
                      {selectedProcessorTypeMeta?.deprecated && selectedProcessorTypeMeta.deprecated_by && (
                        <p className="text-xs text-[var(--status-warning-text)] mt-2">
                          {t('processorEditor.deprecatedMigration', { type: selectedProcessorTypeMeta.deprecated_by })}</p>
                      )}
                    </Field>
                  </div>
                  <div className="col-span-2">
                    <Field
                      label={t('processorEditor.description')}
                      action={(
                        <ExpandEditorButton
                          onClick={() => setDescriptionExpanded(true)}
                          title={t('common.expandEditor')}
                        />
                      )}
                    >
                      <textarea
                        value={processor.description || ''}
                        onChange={(e: ChangeEvent<HTMLTextAreaElement>) => handleChange('description', e.target.value)}
                        placeholder={t('processorEditor.descriptionPlaceholder')}
                        rows={2}
                        className={CALM_CONTROL_TEXTAREA_CLASSNAME}
                      />
                    </Field>
                  </div>
                </div>
              </div>

              {/* 2. Provider Specific Config */}
              {processor.processor_type === 'llm' && (
                <div
                  className={clsx("settings-glass-section rounded-2xl overflow-hidden relative shadow-none", activeBorder)}
                  style={MODAL_SECTION_VISIBILITY_STYLE}
                >
                  <div className={clsx("absolute top-0 right-0 p-4 opacity-5 pointer-events-none")}>
                    {ProviderIcon && <ProviderIcon size={120} />}
                  </div>

                  <div className="label-surface settings-strip px-6 py-4 flex min-w-0 flex-wrap items-center justify-between gap-3">
                    <div className="flex items-center gap-2">
                      <Bot size={16} className={clsx(providerClass)} />
                      <span className="font-semibold text-sm text-ide-text uppercase tracking-wider">{t('processorEditor.llmEngine')}</span>
                    </div>
                    <div className="label-surface surface-outline max-w-full truncate rounded px-2 py-0.5 text-xs text-ide-muted">
                      {(processor.config?.model as string) || 'No Model Selected'}
                    </div>
                  </div>

                  <div className="p-6 space-y-6 relative z-10">
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
                      <Field label={t('processorEditor.provider')}>
                        <div className="relative">
                          <select
                            value={(processor.config?.provider as string) || ''}
                            onChange={(e: ChangeEvent<HTMLSelectElement>) => handleProviderSelect(e.target.value)}
                            className={`${CALM_CONTROL_SELECT_CLASSNAME} pl-10`}
                          >
                            <option value="">{t('processorEditor.selectProvider')}</option>
                            {providers.map((p) => (
                              <option key={p.provider} value={p.provider}>
                                {p.display_name}
                              </option>
                            ))}
                          </select>
                          <div className="absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted pointer-events-none">
                            {ProviderIcon ? <ProviderIcon size={16} /> : <Bot size={16} />}
                          </div>
                          <ChevronDown size={14} className="absolute right-3 top-1/2 -translate-y-1/2 text-ide-muted pointer-events-none" />
                        </div>
                      </Field>

                      {authModeOption && (
                        <DynamicConfigField
                          option={authModeOption}
                          value={processor.config?.[authModeOption.key]}
                          onChange={(val) => handleConfigChange(authModeOption.key, val)}
                          selectedModel={currentModel}
                          supportedModels={providerSchema?.supported_models}
                          selectedAuthMode={authMode}
                          modelVerificationStatus={modelVerificationStatus}
                          t={t}
                        />
                      )}

                      <Field label={t('processorEditor.model')}>
                        {hasSupportedModels && (
                          <div className="mb-2 inline-flex rounded-md border border-ide-border bg-ide-bg p-0.5">
                            <button
                              type="button"
                              onClick={handleSelectModelFromList}
                              className={clsx(
                                'px-2 py-1 text-xs rounded transition-colors',
                                !useCustomModel ? 'bg-ide-control-bg text-ide-text' : 'text-ide-muted hover:text-ide-text'
                              )}
                            >
                              {t('modelCompat.listSelect')}
                            </button>
                            <button
                              type="button"
                              onClick={handleSelectCustomModelInput}
                              className={clsx(
                                'px-2 py-1 text-xs rounded transition-colors',
                                useCustomModel ? 'bg-ide-control-bg text-ide-text' : 'text-ide-muted hover:text-ide-text'
                              )}
                            >
                              {t('modelCompat.customInput')}
                            </button>
                          </div>
                        )}
                        {/* ... Config code for Model (simplified for bento) ... */}
                        {!useCustomModel && hasSupportedModels ? (
                          <div className="relative">
                            <select
                              value={(processor.config?.model as string) || ''}
                              onChange={(e: ChangeEvent<HTMLSelectElement>) => handleLLMProviderChange('model', e.target.value)}
                              className={CALM_CONTROL_SELECT_CLASSNAME}
                            >
                              <option value="">{t('nodeConfigModal.llm.selectModel')}</option>
                              {(providerSchema?.supported_models || []).map((m) => (
                                <option key={m.id} value={m.id}>
                                  {m.display_name}
                                </option>
                              ))}
                            </select>
                            <ChevronDown size={14} className="absolute right-3 top-1/2 -translate-y-1/2 text-ide-muted pointer-events-none" />
                          </div>
                        ) : (
                          <input
                            type="text"
                            value={(processor.config?.model as string) || ''}
                            onChange={(e: ChangeEvent<HTMLInputElement>) => handleLLMProviderChange('model', e.target.value)}
                            placeholder="gpt-4, claude-3-opus..."
                            className={CALM_CONTROL_FIELD_CLASSNAME}
                          />
                        )}
                        {modelVerificationStatus === 'verified' && currentModel && (
                          <div className="mt-1 text-2xs text-[var(--status-success-text)]">
                            {t('modelCompat.manifestVerifiedModel')}
                          </div>
                        )}
                        {modelVerificationStatus === 'unverified' && currentModel && (
                          <div className="mt-1 text-2xs text-[var(--status-warning-text)]">
                            {modelVerificationWarning || t('modelCompat.customModelUnverifiedAdvancedFallback')}
                          </div>
                        )}
                      </Field>
                    </div>

                    {providerSchema?.provider && isOAuthMode && (
                      <div className="space-y-3 pt-4 border-t border-ide-border/50">
                        <Field label={t('processorEditor.oauthAccount')} helper={t('processorEditor.oauthStorageHint')}>
                          <div className="space-y-2">
                            <div className="flex items-center gap-2">
                              <button
                                type="button"
                                className="btn-primary-sm px-3"
                                disabled={oauthLoading}
                                onClick={handleOAuthConnect}
                              >
                                {oauthLoading ? <Loader2 size={12} className="animate-spin" /> : (oauthProfiles.length ? t('settings.providers.addAccount') : t('processorEditor.connectOAuth'))}
                              </button>
                              {activeProfile && !activeProfile.expired && (
                                <span className="text-xs text-ide-muted">{t('settings.providers.status.connected')}</span>
                              )}
                              {activeProfile?.expired && (
                                <span className="text-xs text-[var(--status-danger-text)]">{t('settings.providers.status.expired')}</span>
                              )}
                            </div>

                            {oauthAuthUrl && (
                              <div className="text-xs text-ide-muted">
                                <div className="mb-1">{oauthAuthPageHint}</div>
                                <a
                                  href={oauthAuthUrl}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="text-xs text-ide-accent underline break-all"
                                >
                                  {oauthAuthUrl}
                                </a>
                              </div>
                            )}

                            {oauthProfiles.length > 0 && (
                              <>
                                <div>
                                  <div className="mb-1 text-xs text-ide-muted">{t('processorEditor.selectAccount')}</div>
                                  <select
                                    value={resolvedProfileId || ''}
                                    onChange={(e: ChangeEvent<HTMLSelectElement>) => {
                                      const profileId = e.target.value
                                      setProcessor((prev) => ({
                                        ...prev,
                                        config: patchOAuthSelectedProfile(prev.config, profileId, oauthProfiles),
                                      }))
                                    }}
                                    className="calm-focus-field w-full bg-ide-control-bg border border-ide-border rounded-lg px-2 py-1.5 text-xs text-ide-text focus:outline-none"
                                  >
                                    {oauthProfiles.map((profile) => (
                                      <option key={profile.id} value={profile.id} disabled={profile.enabled === false || profile.reauth_required}>
                                        {formatOAuthProfileOptionLabel(profile, duplicateOAuthProfileIdSet)}
                                      </option>
                                    ))}
                                  </select>
                                </div>

                                <div>
                                  <div className="mb-1 text-xs text-ide-muted">{t('processorEditor.accountRouting')}</div>
                                  <select
                                    value={((processor.config?.oauth_account_policy as any)?.strategy as string) || 'fixed'}
                                    onChange={(e: ChangeEvent<HTMLSelectElement>) => {
                                      const strategy = e.target.value as OAuthAccountRoutingStrategy
                                      setProcessor((prev) => ({
                                        ...prev,
                                        config: patchOAuthAccountRoutingStrategy(prev.config, strategy, oauthProfiles),
                                      }))
                                    }}
                                    className="calm-focus-field w-full bg-ide-control-bg border border-ide-border rounded-lg px-2 py-1.5 text-xs text-ide-text focus:outline-none"
                                  >
                                    <option value="fixed">{t('processorEditor.routing.fixed')}</option>
                                    <option value="fill_first">{t('processorEditor.routing.fillFirst')}</option>
                                    <option value="round_robin">{t('processorEditor.routing.roundRobin')}</option>
                                    <option value="sticky_failover">{t('processorEditor.routing.stickyFailover')}</option>
                                  </select>
                                  <div className="mt-1 text-[10px] text-ide-muted">
                                    {((processor.config?.oauth_account_policy as LLMProviderConfig['oauth_account_policy'])?.strategy === 'sticky_failover')
                                      ? t('processorEditor.routing.stickyHint')
                                      : t('processorEditor.routing.automaticHint')}
                                  </div>
                                </div>

                                <div className="space-y-1 text-xs text-ide-muted">
                                  {oauthProfiles.map((profile) => (
                                    <div key={profile.id} className="flex items-center justify-between gap-2">
                                      <div className="flex-1 min-w-0">
                                        <span className="block break-all text-ide-text">{formatOAuthProfileLabel(profile, duplicateOAuthProfileIdSet)}</span>
                                        {(profile.enabled === false || profile.reauth_required) && (
                                          <span className="mt-0.5 block text-[10px] text-[var(--status-danger-text)]">{profile.enabled === false ? t('settings.providers.status.disabled') : t('settings.providers.status.reauthRequired')}</span>
                                        )}
                                        {profile.project_id && (
                                          <span className="mt-0.5 block break-all text-[10px] text-ide-muted">{t('processorEditor.projectId', { id: profile.project_id })}</span>
                                        )}
                                      </div>
                                      <button
                                        type="button"
                                        className="text-xs text-[var(--status-danger-text)]"
                                        onClick={async () => {
                                          try {
                                            await apiClient.disconnectProviderOAuth(providerSchema.provider!, profile.id, authMode || null)
                                            await loadOAuthProfiles({
                                              onProfiles: (profiles) => {
                                                applyProfilesRef.current(profiles as OAuthProfile[], null, currentProfileId ?? null)
                                                setPendingProfileId(null)
                                              },
                                              onError: () => setOauthError(t('processorEditor.errors.oauthDisconnect')),
                                            })
                                          } catch {
                                            setOauthError(t('processorEditor.errors.oauthDisconnect'))
                                          }
                                        }}
                                      >
                                        {t('modelCompat.remove')}</button>
                                    </div>
                                  ))}
                                </div>
                              </>
                            )}

                            {deviceFlow?.user_code && (
                              <div className="text-xs text-ide-muted">
                                <div>{t('modelCompat.oauthAuthCodeLabel')}: <span className="font-mono text-ide-text">{deviceFlow.user_code}</span></div>
                                <div className="mt-1">{t('processorEditor.oauthConnectHint')}</div>
                                <button
                                  type="button"
                                  className="mt-2 text-xs text-[var(--status-danger-text)]"
                                  onClick={async () => {
                                    try {
                                      await apiClient.cancelProviderOAuth(providerSchema.provider!, deviceFlow.state)
                                    } finally {
                                      setDeviceFlow(null)
                                      setOauthLoading(false)
                                      setPendingProfileId(null)
                                    }
                                  }}
                                >
                                  {t('processorEditor.cancelSignIn')}
                                </button>
                              </div>
                            )}

                            {manualOAuthState && (
                              <div className="text-xs text-ide-muted">
                                <div className="mb-1">{oauthManualPasteHint}</div>
                                <div className="flex items-center gap-2">
                                  <input
                                    type="text"
                                    value={manualRedirectUrl}
                                    onChange={(e) => setManualRedirectUrl(e.target.value)}
                                    placeholder={redirectPlaceholder}
                                    className="flex-1 bg-ide-control-bg border border-ide-border rounded px-2 py-1 text-xs text-ide-text"
                                  />
                                  <button
                                    type="button"
                                    className="btn-primary-sm px-2"
                                    disabled={oauthLoading || !manualRedirectUrl.trim()}
                                    onClick={handleOAuthComplete}
                                  >
                                    Done
                                  </button>
                                </div>
                              </div>
                            )}

                            {oauthError && (
                              <div className="text-xs text-[var(--status-danger-text)]">{oauthError}</div>
                            )}
                          </div>
                        </Field>
                      </div>
                    )}

                    {/* Dynamic Options in a grid */}
                    <div className="space-y-4 pt-4 border-t border-ide-border/50">
                      <Field
                        label={t('processorEditor.systemPrompt')}
                        action={(
                          <ExpandEditorButton
                            onClick={() => setSystemPromptExpanded(true)}
                            title={t('common.expandEditor')}
                          />
                        )}
                      >
                        <textarea
                          ref={systemPromptRef}
                          value={(processor.config?.system_prompt as string) || ''}
                          onChange={(e: ChangeEvent<HTMLTextAreaElement>) => handleConfigChange('system_prompt', e.target.value)}
                          placeholder={t('processorEditor.systemPromptPlaceholder')}
                          rows={4}
                          className={`${CALM_CONTROL_TEXTAREA_CLASSNAME} resize-y min-h-[100px]`}
                        />
                        <PromptVariableAuthoring value={processor.config?.system_prompt || ''} policy={processor.config?.prompt_variables} inputRef={systemPromptRef} onChange={value => handleConfigChange('system_prompt', value)} />
                      </Field>
                    </div>

                    {configOptions.length > 0 && (
                      <div className="space-y-4 pt-4 border-t border-ide-border/50">
                        <h4 className="text-xs font-semibold text-ide-muted uppercase tracking-wider mb-3">{t('processorEditor.parameters')}</h4>
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                          {configOptions.map((option) => (
                            <DynamicConfigField
                              key={option.key}
                              option={option}
                              value={readProcessorConfigOptionValue(processor.config, option)}
                              onChange={(val) => handleConfigOptionChange(option, val)}
                              selectedModel={currentModel}
                              supportedModels={providerSchema?.supported_models}
                              selectedAuthMode={authMode}
                              modelVerificationStatus={modelVerificationStatus}
                              t={t}
                            />
                          ))}
                        </div>
                        {summaryModelEnabled && (
                          <CompactionSummaryModelField
                            value={summaryBinding}
                            onChange={(next) => handleConfigChange('compaction_summary_llm', next)}
                            providers={providers}
                            mainProvider={String(processor.config?.provider || '')}
                            mainModel={currentModel}
                          />
                        )}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {processor.processor_type === 'system_one' && (
                <div className="settings-glass-section rounded-2xl p-6 pb-10 shadow-none" style={MODAL_SECTION_VISIBILITY_STYLE}>
                  <SystemOneConfigEditor
                    value={processor.config as Record<string, unknown>}
                    onChange={(nextConfig) => setProcessor((prev) => ({ ...prev, config: nextConfig as ProcessorConfig }))}
                    onOpenConnectors={handleOpenSystemOneConnectors}
                    onValidityChange={setSystemOneDraftValid}
                  />
                </div>
              )}

              {/* Manifest-driven specific configuration (non-LLM) */}
              {processor.processor_type !== 'llm' && processor.processor_type !== 'system_one' && (
                <div className="settings-glass-section rounded-2xl p-6 pb-10 shadow-none" style={MODAL_SECTION_VISIBILITY_STYLE}>
                  <div className="flex items-center gap-2 mb-4 text-ide-muted">
                    <Settings size={16} />
                    <span className="font-semibold text-sm uppercase">{t('processorEditor.specificConfiguration')}</span>
                  </div>

                  {schemaView.modes.length > 1 && (
                    <div className="mb-4">
                      <Field label={t('processorEditor.configurationMode')} helper={t('processorEditor.configurationModeHint')}>
                        <select
                          value={schemaView.activeModeIndex ?? 0}
                          onChange={(e: ChangeEvent<HTMLSelectElement>) => setSelectedSchemaMode(parseInt(e.target.value, 10))}
                          className={CALM_CONTROL_FIELD_CLASSNAME}
                        >
                          {schemaView.modes.map((mode) => (
                            <option key={mode.index} value={mode.index}>
                              {mode.label}
                            </option>
                          ))}
                        </select>
                      </Field>
                    </div>
                  )}

                  {schemaView.propertyOrder.length > 0 ? (
                    <div className="space-y-4">
                      {schemaView.propertyOrder.map((fieldKey) => {
                        const fieldSchema = schemaView.properties[fieldKey]
                        if (!fieldSchema) return null

                        return (
                          <SchemaConfigField
                            key={fieldKey}
                            fieldKey={fieldKey}
                            schema={fieldSchema}
                            required={schemaView.required.includes(fieldKey)}
                            value={processor.config?.[fieldKey]}
                            onChange={(nextValue) => handleConfigChange(fieldKey, nextValue)}
                          />
                        )
                      })}
                    </div>
                  ) : (
                    <RawConfigEditor
                      value={processor.config}
                      onChange={(nextConfig) => setProcessor((prev) => ({ ...prev, config: nextConfig }))}
                    />
                  )}
                </div>
              )}

              {/* Advanced / Recursive / Native Tools */}
              {processor.processor_type === 'llm' && (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-8">
                  {/* Tool Recursion */}
                  <div className="settings-glass-section rounded-2xl overflow-hidden shadow-none" style={MODAL_SECTION_VISIBILITY_STYLE}>
                    <div className="label-surface settings-strip px-5 py-3 flex items-center justify-between cursor-pointer" onClick={() => toggleSection('toolRecursion')}>
                      <div className="flex items-center gap-2">
                        <Zap size={14} className="text-[var(--status-warning-text)]" />
                        <span className="text-xs font-bold text-ide-text uppercase">{t('processorEditor.advancedBehavior')}</span>
                      </div>
                      <ChevronDown size={14} className={clsx("transition-transform text-ide-muted", expandedSections.toolRecursion && "rotate-180")} />
                    </div>
                    {expandedSections.toolRecursion && (
                      <div className="p-5 space-y-3 bg-ide-panel">
                        <LightToggle
                          checked={processor.config?.enable_tool_recursion ?? true}
                          onChange={(checked) => handleConfigChange('enable_tool_recursion', checked)}
                          label={t('processorEditor.toolAutoLoop')}
                          subLabel={t('processorEditor.toolAutoLoopHint')}
                          glowColor="purple"
                        />
                        {(processor.config?.enable_tool_recursion ?? true) && (
                          <div className="label-surface surface-outline mt-2 ml-2 rounded-lg px-3 py-2">
                            <label className="text-xs text-ide-muted block mb-1">{t('processorEditor.maxIterations')}</label>
                            <CommittedIntegerInput
                              key={processorId ?? 'new-processor'}
                              min={0}
                              value={processor.config?.max_iterations ?? 200}
                              emptyCommitValue={0}
                              onCommit={(value) => handleConfigChange('max_iterations', value ?? 0)}
                              className="calm-focus-field w-20 bg-ide-control-bg border border-ide-border rounded px-2 py-1 text-sm focus:outline-none"
                            />
                          </div>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Native Tools */}
                  {providerSchema?.native_tools && providerSchema.native_tools.length > 0 && (
                    <div className="settings-glass-section rounded-2xl overflow-hidden shadow-none" style={MODAL_SECTION_VISIBILITY_STYLE}>
                      <div className="label-surface settings-strip px-5 py-3 flex items-center justify-between cursor-pointer" onClick={() => toggleSection('nativeTools')}>
                        <div className="flex items-center gap-2">
                          <Sparkles size={14} className={clsx(providerClass)} />
                          <span className="text-xs font-bold text-ide-text uppercase">{providerDisplay} Native</span>
                        </div>
                        <ChevronDown size={14} className={clsx("transition-transform text-ide-muted", expandedSections.nativeTools && "rotate-180")} />
                      </div>
                      {expandedSections.nativeTools && (
                        <div className="p-5 bg-ide-panel grid grid-cols-1 gap-3">
                          {isUnverifiedModel && (
                            <div className="p-2 rounded border border-[var(--status-warning-border)] bg-[var(--status-warning-surface)] text-2xs text-[var(--status-warning-text)]">
                              {modelVerificationWarning || t('modelCompat.customModelUnverifiedNativeFallback')}
                            </div>
                          )}
                          {providerSchema.native_tools.map((tool, index) => {
                            const configKey = (tool.type || tool.name) === 'grounding' ? 'use_google_search' : `use_${tool.type || tool.name}`;
                            const toolKey = `${tool.type || tool.name || tool.display_name || 'native-tool'}-${index}`
                            const compatibilityStatus = tool.compatibility?.status || (isUnverifiedModel ? 'unverified' : 'unspecified')
                            const compatibilityWarning = resolveModelCompatWarning(
                              t,
                              tool.compatibility?.warning,
                              tool.compatibility?.warning_i18n_key
                            )
                            const isUnsupported = compatibilityStatus === 'unsupported'
                            const statusText =
                              compatibilityStatus === 'verified'
                                ? t('modelCompat.status.verified')
                                : compatibilityStatus === 'unverified'
                                  ? t('modelCompat.status.unverified')
                                  : compatibilityStatus === 'unsupported'
                                    ? t('modelCompat.status.unsupported')
                                    : t('modelCompat.status.unknown')
                            const statusSuffix = compatibilityStatus === 'unspecified' ? '' : ` (${statusText})`
                            return (
                              <div key={toolKey} className={clsx("space-y-1", isUnsupported && "opacity-60")}>
                                <LightToggle
                                  checked={Boolean(processor.config?.[configKey])}
                                  onChange={(checked) => {
                                    if (isUnsupported) return
                                    handleLLMProviderChange(configKey, checked)
                                  }}
                                  label={`${tool.display_name || tool.name || ''}${statusSuffix}`}
                                  glowColor={accentColor as any}
                                />
                                {compatibilityStatus === 'unverified' && (
                                  <div className="text-2xs text-[var(--status-warning-text)] pl-1">
                                    {compatibilityWarning || t('modelCompat.nativeToolUnverifiedFallback')}
                                  </div>
                                )}
                              </div>
                            )
                          })}
                        </div>
                      )}
                    </div>
                  )}

                  <div className="md:col-span-2">
                    <RawJsonConfigEditor
                      value={(processor.config as Record<string, unknown>) || {}}
                      onApply={(nextValue) => setProcessor((prev) => ({ ...prev, config: nextValue as ProcessorConfig }))}
                      title={t('modelCompat.rawJson.title')}
                      description={t('modelCompat.rawJson.description')}
                      labels={rawJsonLabels}
                      rows={12}
                    />
                  </div>
                </div>
              )}

            </div>
          </div>

          {/* System One evaluates raw state, without LLM context or tool-loop controls. */}
          {processor.processor_type !== 'system_one' && <div className="relative mt-4 flex w-full flex-col overflow-visible rounded-2xl border border-ide-border/60 xl:mt-0 xl:h-full xl:w-[540px] xl:overflow-hidden xl:rounded-none xl:border-l xl:border-r-0 xl:border-b-0 xl:border-t-0 xl:bg-ide-panel">
            <div className="absolute inset-x-0 top-0 h-1 bg-gradient-to-r from-transparent to-transparent opacity-30" />

            {/* Header */}
            <div className="label-surface settings-strip flex shrink-0 flex-wrap items-center justify-between gap-3 p-4 sm:p-5 xl:p-6">
              <div className="flex items-center gap-2">
                <Layers size={18} className="text-ide-accent" />
                <div>
                  <h3 className="text-sm font-bold text-ide-text uppercase tracking-wider">{t('processorEditor.perceptionPipeline')}</h3>
                  <div className="text-2xs text-ide-muted">{t('processorEditor.perceptionDescription')}</div>
                </div>
              </div>
              <button
                onClick={handleOpenFilterSelector}
                className="settings-action-btn settings-action-btn--accent inline-flex items-center gap-2 px-3 py-1.5 text-xs font-semibold uppercase tracking-wide"
              >
                <Plus size={12} /> {t('processorEditor.addFilter')}
              </button>
            </div>

            {/* Pipeline Visualizer (Scrollable) */}
            <div className="flex-1 overflow-visible p-4 sm:p-5 space-y-6 sm:space-y-7 xl:overflow-y-auto xl:p-6">

              {processor.processor_type === 'llm' && (
                <PromptVariableSettings policy={processor.config?.prompt_variables} onChange={value => handleConfigChange('prompt_variables', value)} />
              )}
              {/* Visual Pipeline Representation */}
              <div className="space-y-4" style={MODAL_SIDE_SECTION_VISIBILITY_STYLE}>
                <div className="flex items-center gap-2 text-xs font-bold text-ide-muted uppercase">
                  <span className="w-2 h-2 rounded-full bg-ide-accent animate-pulse" />
                  {t('processorEditor.inputStream')}
                </div>

                <div className="relative pl-4 border-l ml-3 space-y-4 pb-4">
                  <PerceptionPipelineView
                    pipeline={processor.perception_pipeline}
                    getFilterInfo={getFilterInfo}
                    onRemove={handleRemoveFilter}
                    onMoveFilter={handleMoveFilter}
                    onReorderPipeline={handleReorderPipeline}
                  />

                  {processor.perception_pipeline.length === 0 && (
                    <div className="p-7 rounded-xl border border-dashed border-ide-border/70 bg-ide-panel flex flex-col items-center justify-center text-center gap-2 opacity-60">
                      <Layers size={32} className="text-ide-muted mb-2" />
                      <div className="font-medium text-ide-text">{t('processorEditor.emptyPipeline')}</div>
                      <p className="text-xs text-ide-muted max-w-[200px]">{t('processorEditor.emptyPipelineHint')}</p>
                    </div>
                  )}
                </div>

                <div className="flex items-center gap-2 text-xs font-bold text-ide-muted uppercase">
                  <span className="w-2 h-2 rounded-full bg-ide-accent animate-pulse" />
                  {processor.processor_type === 'llm' ? t('processorEditor.llmContextWindow') : t('processorEditor.processorInput')}
                </div>
              </div>

              {/* Available Tools (Mini Browser) */}
              {processor.processor_type === 'llm' && (
                <div className="processor-tonal-section processor-tonal-section--tools pt-6">
                  <div className="processor-tonal-section__header mb-3 flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0">
                      <h4 className="text-xs font-bold text-ide-text uppercase flex items-center gap-2 tracking-[0.02em]">
                        <span className="processor-tonal-section__mark processor-tonal-section__mark--tools"><Wrench size={13} /></span>
                        {t('processorEditor.allowedTools')}
                      </h4>
                      <p className="mt-1 text-[11px] leading-tight text-ide-muted">
                        {t('processorEditor.enabledToolsCount', { count: processor.allowed_tools.length })}
                      </p>
                    </div>
                    <button
                      onClick={handleOpenToolBrowser}
                      className="settings-action-btn shrink-0 px-3 py-1.5 text-[11px] font-semibold uppercase tracking-wide"
                    >
                      {t('processorEditor.manageTools')}
                    </button>
                  </div>
                  <div className="processor-tonal-card processor-tonal-card--tools min-h-[120px] overflow-hidden rounded-2xl border border-ide-border/55 p-3 isolate contain-paint shadow-none">
                    {expandedSections.tools ? (
                      <ToolSelector
                        value={processor.allowed_tools || []}
                        onChange={(tools: string[]) => setProcessor((prev) => ({ ...prev, allowed_tools: tools }))}
                        availableTools={availableTools as any}
                        categoryTree={toolCategoryTree}
                        tool_categories={(providerSchema?.tool_categories || {}) as any}
                        variant="embedded"
                        defaultOpen
                        listMaxHeightClassName="max-h-[220px]"
                      />
                    ) : (
                      <div className="max-h-[220px] overflow-y-auto pr-2 isolate contain-paint [scrollbar-gutter:stable]">
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                          {processor.allowed_tools.length === 0 ? (
                            <span className="text-ide-muted text-xs p-2 col-span-full">{t('processorEditor.noTools')}</span>
                          ) : (
                            compactAllowedToolTiles.map(({ toolName, iconNode, toneStyle, label, description }) => {
                              const tooltipContent = (
                                <div className="max-w-[220px]">
                                  <div className="text-xs font-semibold text-ide-text mb-1">{label}</div>
                                  <div className="text-2xs text-ide-muted leading-snug">{description}</div>
                                </div>
                              )

                              return (
                                <Tooltip key={toolName} content={tooltipContent} placement="top" delay={120}>
                                  <div className={clsx(
                                    'processor-tool-chip group flex min-h-[42px] items-center gap-2.5 rounded-xl border px-2.5 py-1.5 text-xs shadow-[0_1px_0_rgba(255,255,255,0.035)] transition-[background-color,border-color,box-shadow] duration-200 hover:shadow-[0_6px_18px_rgba(0,0,0,0.08)]',
                                    toneStyle.border,
                                    toneStyle.hoverBorder
                                  )}>
                                    <span className={clsx('processor-tool-chip__icon grid h-7 w-7 shrink-0 place-items-center rounded-lg border', toneStyle.badgeBorder, toneStyle.badgeBg, toneStyle.iconTone)}>
                                      {iconNode}
                                    </span>
                                    <span className="min-w-0 flex-1">
                                      <span className="block truncate text-[12px] font-semibold leading-none text-ide-text">{label}</span>
                                    </span>
                                    <button
                                      onClick={(event) => {
                                        event.stopPropagation()
                                        setProcessor((prev) => ({ ...prev, allowed_tools: prev.allowed_tools.filter((x) => x !== toolName) }))
                                      }}
                                      className="ml-0.5 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-lg text-ide-muted opacity-45 transition-[background-color,color,opacity] duration-150 hover:bg-[var(--status-danger-surface)] hover:text-[var(--status-danger-text)] hover:opacity-100 group-hover:opacity-80"
                                      aria-label={t('processorEditor.removeTool', { name: label })}
                                    >
                                      <X size={12} />
                                    </button>
                                  </div>
                                </Tooltip>
                              )
                            })
                          )}
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              )}

              <ProcessorSubagentsPanel
                processorId={processorId}
                onProfileChange={handleAgentProfileChange}
              />

              <ProcessorSkillsPanel
                processorId={processorId}
                allowedTools={processor.allowed_tools}
                onManageTools={handleOpenToolBrowser}
                config={(processor.config || {}) as Record<string, unknown>}
                skills={availableSkills}
                workDomains={skillWorkDomains}
                loading={skillsLoading}
                error={skillsError}
                statusMessage={skillsStatusMessage}
                limitations={skillCatalogLimitations}
                pendingSkillName={pendingSkillName}
                pendingSkillNames={pendingSkillNames}
                bulkPending={bulkSkillBindingPending}
                onToggleSkill={handleToggleSkillBinding}
                onBulkToggleSkills={handleBulkToggleSkillBindings}
                onRefresh={handleRefreshSkillCatalog}
              />
            </div>

          </div>}
        </div>
      </div>

      <div className="shrink-0 border-t border-ide-border/70 px-4 pb-[calc(12px+env(safe-area-inset-bottom))] pt-3 lg:hidden">
        <div className="grid grid-cols-2 gap-3">
          <button
            type="button"
            onClick={onClose}
            className="inline-flex min-h-[44px] items-center justify-center rounded-xl border border-ide-border bg-ide-surface px-4 py-3 text-sm font-medium text-ide-text transition-colors hover:bg-ide-hover"
          >
            {t('common.close')}
          </button>
          <button
            type="button"
            onClick={handleSave}
            disabled={saving || (connectorPresetPending && !processorId && processor.processor_type === 'llm')}
            className={clsx(
              'inline-flex min-h-[44px] items-center justify-center gap-2 rounded-xl px-4 py-3 text-sm font-semibold transition-colors',
              saving ? 'bg-ide-surface text-ide-muted cursor-wait border border-ide-border' : 'bg-ide-accent text-white hover:brightness-110'
            )}
          >
            {saving ? <Loader2 size={16} className="animate-spin" /> : <Save size={16} />}
            {saving ? t('processorEditor.saving') : t('common.save')}
          </button>
        </div>
      </div>

      <ExpandedEditorModal
        open={descriptionExpanded}
        onClose={() => setDescriptionExpanded(false)}
        title={t('processorEditor.description')}
        subtitle={t('processorEditor.liveMarkdown')}
        closeLabel={t('common.close')}
      >
        <MarkdownStudio
          value={processor.description || ''}
          onChange={(value) => handleChange('description', value)}
          placeholder={t('processorEditor.markdownPlaceholder')}
          initialMode="live"
          allowPreviewQuickEdit
          minHeight={520}
          className="h-full min-h-0 markdown-studio-editor markdown-studio-editor--expanded"
        />
      </ExpandedEditorModal>

      <ExpandedEditorModal
        open={systemPromptExpanded}
        onClose={() => setSystemPromptExpanded(false)}
        title={t('processorEditor.systemPrompt')}
        subtitle={t('processorEditor.systemPromptHint')}
        closeLabel={t('common.close')}
      >
        <textarea
          ref={expandedSystemPromptRef}
          value={(processor.config?.system_prompt as string) || ''}
          onChange={(e: ChangeEvent<HTMLTextAreaElement>) => handleConfigChange('system_prompt', e.target.value)}
          placeholder={t('processorEditor.systemPromptPlaceholder')}
          rows={18}
          className="input h-full min-h-[420px] resize-none font-mono text-sm leading-relaxed"
        />
        <PromptVariableAuthoring value={processor.config?.system_prompt || ''} policy={processor.config?.prompt_variables} inputRef={expandedSystemPromptRef} onChange={value => handleConfigChange('system_prompt', value)} />
      </ExpandedEditorModal>
    </Modal>
  )
}

// Perception Pipeline 뷰
function PerceptionPipelineView({ pipeline, getFilterInfo, onRemove, onMoveFilter, onReorderPipeline }: PerceptionPipelineViewProps) {
  const { t } = useTranslation()
  const [dragState, setDragState] = useState<DragState>({ type: null, data: null })
  const [dropTarget, setDropTarget] = useState<DropTarget | null>(null)

  if (pipeline.length === 0) {
    return (
      <div className="min-h-[100px] bg-ide-panel rounded p-4 border border-ide-border border-dashed text-center text-ide-muted text-sm">
        {t('processorEditor.pipelineAddHint')}</div>
    )
  }

  // 파이프라인을 파트별로 그룹화
  const groupedByPart: Record<string, FilterWithIndex[]> = {}
  pipeline.forEach((filterId, index) => {
    const filter = getFilterInfo(filterId)
    const part = filter?.output_type || 'other'
    if (!groupedByPart[part]) {
      groupedByPart[part] = []
    }
    groupedByPart[part].push({ filterId, filter, originalIndex: index })
  })

  const orderedParts = PART_ORDER.filter(part => groupedByPart[part]?.length > 0)
  if (groupedByPart['other']?.length > 0) {
    orderedParts.push('other')
  }

  const handleFilterDragStart = (e: DragEvent<HTMLDivElement>, filterId: string, part: string) => {
    setDragState({ type: 'filter', data: { filterId, part } })
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', filterId)
  }

  const handleFilterDrop = (e: DragEvent<HTMLDivElement>, targetFilterId: string, targetPart: string) => {
    e.preventDefault()
    if (dragState.type !== 'filter' || !dragState.data) return

    const { filterId: sourceId, part: sourcePart } = dragState.data
    if (sourcePart !== targetPart || sourceId === targetFilterId) {
      setDragState({ type: null, data: null })
      setDropTarget(null)
      return
    }

    const sourceIdx = pipeline.indexOf(sourceId)
    const targetIdx = pipeline.indexOf(targetFilterId)
    if (sourceIdx !== -1 && targetIdx !== -1) {
      onMoveFilter(sourceIdx, targetIdx)
    }
    setDragState({ type: null, data: null })
    setDropTarget(null)
  }

  const handleDragOver = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    e.dataTransfer.dropEffect = 'move'
  }

  const handleDragEnd = () => {
    setDragState({ type: null, data: null })
    setDropTarget(null)
  }

  return (
    <div className="space-y-3">
      {orderedParts.map((part, partIdx) => {
        const config = PART_CONFIG[part] || {
          labelKey: undefined,
          shortLabelKey: undefined,
          color: 'text-ide-muted',
          bgColor: 'bg-ide-border/10',
          borderColor: 'border-ide-border',
          singleton: false,
        }
        const filters = groupedByPart[part]

        return (
          <div
            key={part}
            className={clsx(
              'rounded-lg border transition-all overflow-hidden',
              config.borderColor,
              config.bgColor
            )}
          >
            {/* 파트 헤더 */}
            <div className="label-surface settings-strip flex items-center gap-2 px-3 py-2">
              <span className="label-surface surface-outline flex h-5 w-5 items-center justify-center rounded text-[10px] font-bold">
                {partIdx + 1}
              </span>
              {config.icon && <config.icon size={12} className={clsx(config.color, "opacity-70")} />}
              <span className={clsx('text-[10px] font-bold uppercase tracking-wider', config.color)}>
                {config.shortLabelKey ? t(config.shortLabelKey) : part.toUpperCase()}
              </span>
              {config.singleton && (
                <span className="label-surface surface-outline ml-auto rounded-full px-1.5 py-0.5 text-[9px] uppercase tracking-wider text-ide-muted">
                  {t('processorEditor.singleton')}
                </span>
              )}
            </div>

            {/* 필터 목록 */}
            <div className="p-2 space-y-1.5">
              {filters.map(({ filterId, filter }) => {
                const isFilterDragging = dragState.type === 'filter' && dragState.data?.filterId === filterId
                const isFilterDropTarget = dropTarget?.type === 'filter' && dropTarget?.filterId === filterId

                return (
                  <div
                    key={filterId}
                    draggable
                    onDragStart={(e) => {
                      e.stopPropagation()
                      handleFilterDragStart(e, filterId, part)
                    }}
                    onDragOver={(e) => {
                      e.stopPropagation()
                      handleDragOver(e)
                      if (dragState.type === 'filter' && dragState.data?.part === part) {
                        setDropTarget({ type: 'filter', filterId, part })
                      }
                    }}
                    onDragLeave={() => setDropTarget(null)}
                    onDrop={(e) => {
                      e.stopPropagation()
                      handleFilterDrop(e, filterId, part)
                    }}
                    onDragEnd={handleDragEnd}
                    className={clsx(
                      'overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-xs flex items-center gap-3 rounded-md bg-ide-panel px-3 py-2 group cursor-grab active:cursor-grabbing transition-all border border-ide-border/40 hover:border-ide-border/70 hover:bg-ide-surface',
                      isFilterDragging && 'opacity-50',
                      isFilterDropTarget && dragState.data?.filterId !== filterId && 'ring-2 ring-ide-accent z-10'
                    )}
                  >
                    <GripVertical size={14} className="group-hover:text-ide-muted transition-colors flex-shrink-0" />
                    <div className="flex-1 min-w-0">
                      <div className="text-sm font-medium text-ide-text truncate">
                        {filter?.name || `Filter ${filterId?.slice(0, 8)}...`}
                      </div>
                      {filter?.description && <div className="text-xs text-ide-muted truncate opacity-70">{filter.description}</div>}
                    </div>
                    <button
                      onClick={(e) => {
                        e.stopPropagation()
                        onRemove(filterId)
                      }}
                      className="overlay-rail overlay-rail--end overlay-reveal p-1.5 rounded text-ide-muted hover:text-[var(--status-danger-text)] hover:bg-[var(--status-danger-surface)] transition-all"
                    >
                      <Trash2 size={14} />
                    </button>
                  </div>
                )
              })}
            </div>
          </div>
        )
      })}
    </div>
  )
}

// 동적 Config 필드 렌더링
function DynamicConfigField({
  option,
  value,
  onChange,
  selectedModel,
  supportedModels,
  selectedAuthMode,
  modelVerificationStatus,
  t,
}: DynamicConfigFieldProps) {
  const selectedModelKnown = Boolean(selectedModel && supportedModels?.some((m) => m.id === selectedModel))
  const isUnverifiedModel =
    modelVerificationStatus === 'unverified' ||
    (Boolean(selectedModel) && !selectedModelKnown)
  const hasModelConstraint = Boolean(option.applies_to_models || option.applies_to_capabilities)
  const compatibilityStatus = option.compatibility?.status || (isUnverifiedModel ? 'unverified' : undefined)
  const compatibilityWarning = resolveModelCompatWarning(
    t,
    option.compatibility?.warning,
    option.compatibility?.warning_i18n_key
  )
  const compatibilityHelper =
    hasModelConstraint && compatibilityStatus === 'verified'
      ? t('modelCompat.manifestVerifiedModel')
      : hasModelConstraint && compatibilityStatus === 'unverified'
        ? compatibilityWarning || t('modelCompat.optionUnverifiedFallback')
        : ''
  const effectiveHelper = [option.helper, compatibilityHelper].filter(Boolean).join(' ')

  if (option.applies_to_models) {
    if (!selectedModel) {
      return null
    }
    if (!isUnverifiedModel && !option.applies_to_models.includes(selectedModel)) {
      return null
    }
  }

  if (option.applies_to_capabilities) {
    if (!isUnverifiedModel) {
      const model = supportedModels?.find((m) => m.id === selectedModel)
      const hasCapability = option.applies_to_capabilities.some(
        (cap) => model?.supports?.includes(cap)
      )
      if (!hasCapability) return null
    }
  }

  if (option.applies_to_auth_modes && selectedAuthMode) {
    if (!option.applies_to_auth_modes.includes(selectedAuthMode)) {
      return null
    }
  }

  const { key, type, label, description } = option

  switch (type) {
    case 'select':
      return (
        <Field label={label} helper={effectiveHelper || undefined}>
          <select
            value={String((value as string) ?? option.default ?? '')}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange(e.target.value)}
            className={CALM_PANEL_FIELD_CLASSNAME}
          >
            {(option.options || []).map((opt) => {
              const optValue = typeof opt === 'object' ? opt.value : opt
              const optLabel = typeof opt === 'object' ? opt.label : opt
              return (
                <option key={optValue} value={optValue}>
                  {optLabel}
                </option>
              )
            })}
          </select>
          {description && <div className="text-xs text-ide-muted mt-1">{description}</div>}
        </Field>
      )

    case 'range':
      return (
        <Field label={`${label}: ${value ?? option.default ?? 0}`} helper={effectiveHelper || undefined}>
          <input
            type="range"
            min={option.min ?? 0}
            max={option.max ?? 1}
            step={option.step ?? 0.1}
            value={Number((value as number) ?? option.default ?? 0)}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(parseFloat(e.target.value))}
            className="w-full accent-ide-accent"
          />
          <div className="flex justify-between text-xs text-ide-muted">
            <span>{option.min ?? 0}</span>
            <span>{option.max ?? 1}</span>
          </div>
        </Field>
      )

    case 'number':
      return (
        <Field label={label} helper={effectiveHelper || undefined}>
          <input
            type="number"
            min={option.min}
            max={option.max}
            step={option.step ?? 1}
            value={(value as number) ?? (option.default as number) ?? ''}
            placeholder={option.placeholder}
            onChange={(e: ChangeEvent<HTMLInputElement>) => {
              const val = e.target.value
              onChange(val === '' ? undefined : parseFloat(val))
            }}
            className={CALM_PANEL_FIELD_CLASSNAME}
          />
        </Field>
      )

    case 'password':
      return (
        <Field label={label} helper={effectiveHelper || undefined}>
          <input
            type="password"
            value={(value as string) ?? ''}
            placeholder={option.placeholder}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(e.target.value)}
            className={CALM_PANEL_FIELD_CLASSNAME}
          />
        </Field>
      )

    case 'text':
      return (
        <Field label={label} helper={effectiveHelper || undefined}>
          <input
            type="text"
            value={(value as string) ?? ''}
            placeholder={option.placeholder}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(e.target.value)}
            className={CALM_PANEL_FIELD_CLASSNAME}
          />
        </Field>
      )

    case 'boolean':
      return (
        <Field label={label} helper={effectiveHelper || undefined}>
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={Boolean((value as boolean) ?? option.default ?? false)}
              onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(e.target.checked)}
              className="rounded border-ide-border accent-ide-accent"
            />
            <span className="text-sm text-ide-text">{description}</span>
          </label>
        </Field>
      )

    case 'nested_config':
      return (
        <NestedConfigField
          option={option}
          value={value as Record<string, unknown> | undefined}
          onChange={onChange as (value: Record<string, unknown>) => void}
          selectedModel={selectedModel}
          supportedModels={supportedModels}
          selectedAuthMode={selectedAuthMode}
          modelVerificationStatus={modelVerificationStatus}
          t={t}
        />
      )

    default:
      return null
  }
}

// 중첩 Config
function NestedConfigField({
  option,
  value,
  onChange,
  selectedModel,
  supportedModels,
  selectedAuthMode,
  modelVerificationStatus,
  t,
}: NestedConfigFieldProps) {
  const [expanded, setExpanded] = useState(false)
  const rawValue = value || {}
  const latestValueRef = useRef<Record<string, unknown>>(rawValue)

  useEffect(() => {
    latestValueRef.current = value || {}
  }, [value])

  const currentValue = resolveProviderNestedConfigEffectiveValue(rawValue, option.nested_options)
  const activationRequirement = option.activation_requirement
  const activationRequirementApplies = matchesProviderConfigCondition(
    currentValue,
    activationRequirement?.when,
  )
  const activationRequirementSatisfied = !activationRequirement || activationRequirement.any_of.some(
    (key) => hasConfiguredProviderOptionValue(currentValue[key]),
  )
  const selectedModelKnown = Boolean(selectedModel && supportedModels?.some((m) => m.id === selectedModel))
  const isUnverifiedModel =
    modelVerificationStatus === 'unverified' ||
    (Boolean(selectedModel) && !selectedModelKnown)
  const hasModelConstraint = Boolean(option.applies_to_models || option.applies_to_capabilities)
  const compatibilityStatus = option.compatibility?.status || (isUnverifiedModel ? 'unverified' : undefined)
  const compatibilityWarning = resolveModelCompatWarning(
    t,
    option.compatibility?.warning,
    option.compatibility?.warning_i18n_key
  )

  if (option.applies_to_models) {
    if (!selectedModel) {
      return null
    }
    if (!isUnverifiedModel && !option.applies_to_models.includes(selectedModel)) {
      return null
    }
  }

  if (option.applies_to_auth_modes && selectedAuthMode) {
    if (!option.applies_to_auth_modes.includes(selectedAuthMode)) {
      return null
    }
  }

  const handleNestedChange = (key: string, val: unknown) => {
    const latest = latestValueRef.current
    const updated = { ...latest, [key]: val }
    latestValueRef.current = updated
    onChange(updated)
  }

  return (
    <div className="border border-ide-border rounded overflow-hidden">
      <button
        onClick={() => setExpanded(!expanded)}
        className="w-full flex items-center gap-2 px-3 py-2 bg-ide-panel text-left"
      >
        {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
        <span className="text-sm font-medium text-ide-text">{option.label}</span>
      </button>
      {expanded && (
        <div className="p-3 space-y-3 bg-ide-sidebar">
          {option.description && (
            <div className="text-xs text-ide-muted">{option.description}</div>
          )}
          {activationRequirement && activationRequirementApplies && !activationRequirementSatisfied && (
            <div className="rounded border border-[var(--status-warning-border)] bg-[var(--status-warning-surface)] px-2 py-1.5 text-2xs text-[var(--status-warning-text)]">
              {activationRequirement.message}
            </div>
          )}
          {hasModelConstraint && compatibilityStatus === 'unverified' && (
            <div className="text-2xs text-[var(--status-warning-text)]">
              {compatibilityWarning || t('modelCompat.optionUnverifiedNestedFallback')}
            </div>
          )}
          {(option.nested_options || [])
            .filter((nestedOpt) => {
              const condition = nestedOpt.visible_when
              if (!condition) {
                return true
              }
              return matchesProviderConfigCondition(currentValue, condition)
            })
            .map((nestedOpt) => (
            <DynamicConfigField
              key={nestedOpt.key}
              option={nestedOpt}
              value={currentValue[nestedOpt.key]}
              onChange={(val) => handleNestedChange(nestedOpt.key, val)}
              selectedModel={selectedModel}
              supportedModels={supportedModels}
              selectedAuthMode={selectedAuthMode}
              modelVerificationStatus={modelVerificationStatus}
              t={t}
            />
          ))}
        </div>
      )}
    </div>
  )
}

export default ProcessorEditor
