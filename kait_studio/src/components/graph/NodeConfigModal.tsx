import { useCallback, useEffect, useState, useMemo, type ChangeEvent, type ElementType, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import clsx from 'clsx'
import type { Edge, Node } from '@xyflow/react'
import {
  X,
  Bot,
  Wrench,
  Terminal,
  Hand,
  GitMerge,
  Globe,
  Flag,
  Layers,
  ChevronDown,
  ChevronRight,
  Info,
  Loader2,
  TextCursor,
  Brain,
  MessageSquare,
  Database,
  Activity,
  Code2,
  Server,
  UserCheck,
  Zap,
  Sparkles,
  LayoutTemplate,
  Settings,
} from 'lucide-react'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'

import { shallow } from 'zustand/shallow'
import apiClient, { type UTCPToolCategoryTreeNode } from '../../api/client'
import { loadToolDiscoveryCached } from '../../resources/toolDiscoveryResource'
import { useTranslation, type TranslationKey } from '../../locales'
import { STUDIO_SHORTCUTS } from '../../features/shortcuts/registry'
import { formatShortcutLabel, useKeyboardShortcut } from '../../hooks/useKeyboardShortcut'
import { resolveModelCompatWarning } from '../../utils/modelCompatWarnings'
import RawJsonConfigEditor, { buildRawJsonConfigEditorLabels } from '../common/RawJsonConfigEditor'
import { ToolSelector } from '../properties/fields'
import CompactionSummaryModelField, { type CompactionSummaryBinding } from '../properties/sections/CompactionSummaryModelField'
import type { AwaitDependency, EdgeData, NodeData, NodeMeta } from '../../stores/graphStore'
import ExpressionTemplateEditor from '../common/expression/ExpressionTemplateEditor'
import ExpandedEditorModal, { ExpandEditorButton } from '../common/ExpandedEditorModal'
import { DEFAULT_LLM_USER_PROMPT, buildLLMExpressionCatalog } from '../../features/expression/catalog'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'
import CommittedIntegerInput from '../ui/CommittedIntegerInput'
import { acquireModalBodyState } from '../ui/modalBodyState'
import { ThemedToolIcon, getThemedToolIconStyle, isThemedToolIconUrl } from '../common/ThemedToolIcon'
import {
  hasConfiguredProviderOptionValue,
  matchesProviderConfigCondition,
  resolveProviderNestedConfigEffectiveValue,
} from '../common/providerConfigOptionStorage'

/**
 * NodeConfigModal Types
 */
interface ConfigOption {
  key: string
  type: 'text' | 'text_list' | 'textarea' | 'code_editor' | 'number' | 'boolean' | 'select' | 'range' | 'nested_config' | 'tool_selector_single' | 'pipeline_selector'
  label?: string
  label_i18n_key?: TranslationKey
  description?: string
  description_i18n_key?: TranslationKey
  placeholder?: string
  placeholder_i18n_key?: TranslationKey
  rows?: number
  default?: unknown
  min?: number
  max?: number
  step?: number
  options?: Array<{ value: string; label: string; label_i18n_key?: TranslationKey }>
  nested_options?: ConfigOption[]
  required?: boolean
  language?: string
  visible_when?: { field: string; value?: unknown; values?: unknown[] }
  activation_requirement?: {
    when?: { field: string; value: unknown }
    any_of: string[]
    message: string
  }
  helper?: string
  nullWhenEmpty?: boolean
  applies_to_models?: string[]
  applies_to_capabilities?: string[]
  compatibility?: {
    status?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
    warning?: string | null
    warning_i18n_key?: string | null
  }
}

interface ExpressionExample {
  pattern: string
  pattern_i18n_key?: TranslationKey
  description: string
  description_i18n_key?: TranslationKey
}

interface ExpressionGuide {
  title: string
  title_i18n_key?: TranslationKey
  expressions?: ExpressionExample[]
}

interface NodeManifest {
  node_type: string
  display_name: string
  display_name_i18n_key?: TranslationKey
  description: string
  description_i18n_key?: TranslationKey
  icon: ElementType
  color: string
  config_options: ConfigOption[]
  expression_guide?: ExpressionGuide
}

interface ProviderInfo {
  provider: string
  display_name: string
}

interface ModelInfo {
  id: string
  display_name: string
  supports?: string[]
}

/** Native tool from provider schema */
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

/** Tool categories metadata */
interface ToolCategories {
  native_tools?: {
    display_name?: string
    exclusive?: boolean
  }
  [key: string]: unknown
}

interface ProviderSchema {
  provider?: string
  auth_mode?: string | null
  display_name?: string
  supported_models?: ModelInfo[]
  config_options?: ConfigOption[]
  native_tools?: NativeTool[]
  tool_categories?: ToolCategories
  model_verification?: {
    selected_model?: string | null
    matched_model_id?: string | null
    status?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
    verified?: boolean
    warning?: string | null
    warning_i18n_key?: string | null
  }
}

interface ToolInputProperty {
  type?: string
  description?: string
  default?: unknown
  enum?: string[]
}

interface ToolInputs {
  properties?: Record<string, ToolInputProperty>
  required?: string[]
}

interface ToolManifest {
  name: string
  display_name?: string
  description?: string
  icon_url?: string
  inputs?: ToolInputs
}

interface Tool {
  name: string
  display_name?: string
  [key: string]: unknown
}

interface AIInstance {
  ai_instance_id: string
  name: string
}

interface StoreState {
  updateNode: (nodeId: string, data: Record<string, unknown>) => void
  tools: Tool[]
  setTools: (tools: Tool[]) => void
  aiInstances: AIInstance[]
  nodes: Node<NodeData>[]
  edges: Edge<EdgeData>[]
  nodeMetaMap: Record<string, NodeMeta>
  awaitDependencyMap: Record<string, AwaitDependency[]>
}

interface NodeConfig {
  [key: string]: unknown
  provider?: string
  model?: string
  api_key?: string
  api_key_env?: string
  system_prompt?: string
  enable_tool_recursion?: boolean
  max_iterations?: number
  tools?: string[]
  allowed_tools?: string[]
  tool_name?: string
  user_prompt?: string
}

interface NodeConfigModalProps {
  isOpen: boolean
  onClose: () => void
  nodeId: string
  nodeType: string
  initialConfig?: NodeConfig
}

type TranslateFn = (key: TranslationKey, params?: Record<string, string | number>) => string

function localizeText(t: TranslateFn, key: TranslationKey | undefined, fallback: string | undefined): string | undefined {
  return key ? t(key) : fallback
}

function localizeConfigOption(t: TranslateFn, option: ConfigOption): ConfigOption {
  return {
    ...option,
    label: localizeText(t, option.label_i18n_key, option.label),
    description: localizeText(t, option.description_i18n_key, option.description),
    placeholder: localizeText(t, option.placeholder_i18n_key, option.placeholder),
    options: option.options?.map((item) => ({
      ...item,
      label: localizeText(t, item.label_i18n_key, item.label) || item.label,
    })),
    nested_options: option.nested_options?.map((nested) => localizeConfigOption(t, nested)),
  }
}

function localizeNodeManifest(t: TranslateFn, manifest: NodeManifest): NodeManifest {
  return {
    ...manifest,
    display_name: localizeText(t, manifest.display_name_i18n_key, manifest.display_name) || manifest.display_name,
    description: localizeText(t, manifest.description_i18n_key, manifest.description) || manifest.description,
    config_options: manifest.config_options.map((option) => localizeConfigOption(t, option)),
    expression_guide: manifest.expression_guide
      ? {
          ...manifest.expression_guide,
          title: localizeText(t, manifest.expression_guide.title_i18n_key, manifest.expression_guide.title) || manifest.expression_guide.title,
          expressions: manifest.expression_guide.expressions?.map((example) => ({
            ...example,
            pattern: localizeText(t, example.pattern_i18n_key, example.pattern) || example.pattern,
            description: localizeText(t, example.description_i18n_key, example.description) || example.description,
          })),
        }
      : undefined,
  }
}

function renderToolManifestIcon(iconUrl?: string): ReactNode {
  const rawIcon = typeof iconUrl === 'string' ? iconUrl.trim() : ''
  const isUrl = Boolean(rawIcon && (rawIcon.startsWith('http') || rawIcon.startsWith('/') || rawIcon.startsWith('data:image/')))

  if (isUrl) {
    if (isThemedToolIconUrl(rawIcon)) {
      return <ThemedToolIcon iconUrl={rawIcon} className="w-5 h-5" style={getThemedToolIconStyle(rawIcon)} />
    }

    return <img src={rawIcon} alt="tool icon" className="w-5 h-5 object-contain" />
  }

  const isEmoji = Boolean(rawIcon && /\p{Emoji}/u.test(rawIcon) && rawIcon.length <= 4)
  if (isEmoji) {
    return <span className="text-sm leading-none">{rawIcon}</span>
  }

  return <Wrench size={18} className="" />
}

interface ConfigFieldProps {
  option: ConfigOption
  value: unknown
  onChange: (key: string, value: unknown) => void
  tools?: Tool[]
  aiInstances?: AIInstance[]
}

// Node-type manifest definitions

const dedupeExpressionExamples = (items: ExpressionExample[]): ExpressionExample[] => {
  const seen = new Set<string>()
  const unique: ExpressionExample[] = []
  items.forEach((item) => {
    if (seen.has(item.pattern)) return
    seen.add(item.pattern)
    unique.push(item)
  })
  return unique
}

const NODE_MANIFESTS: Record<string, NodeManifest> = {
  llm_node: {
    node_type: 'llm_node',
    display_name: 'LLM Node',
    description: 'Inline node that calls an LLM directly inside the graph',
    icon: Bot,
    color: 'var(--node-llm)',
    config_options: [],
    expression_guide: {
      title: 'Expression System',
      expressions: [
        { pattern: '${input}', description: 'Full output from the previous node (linear edge)' },
        { pattern: '${await}', description: 'Full await dependency outputs {node_id: output}' },
        { pattern: '${await.node_id}', description: 'Output of a specific await node' },
        { pattern: '${user_input}', description: 'Initial user input' },
        { pattern: '${node_id.field}', description: 'A field from a specific node output' },
        { pattern: '${input:multimodal}', description: 'Pass through UCF multimodal input (image/audio/etc.)' },
        { pattern: '${await.node_id:multimodal}', description: 'Multimodal content from a specific node' },
      ],
    },
  },
  tool_node: {
    node_type: 'tool_node',
    display_name: 'Tool Node',
    description: 'Node that executes a UTCP tool directly',
    icon: Wrench,
    color: 'var(--node-tool)',
    config_options: [],
    expression_guide: {
      title: 'Expression System',
      expressions: [
        { pattern: '${input}', description: 'Full output from the previous node' },
        { pattern: '${input.field}', description: 'Specific field from previous node output' },
      ],
    },
  },
  script_node: {
    node_type: 'script_node',
    display_name: 'Script Node',
    description: 'Data transformation node that runs lightweight Python code',
    icon: Terminal,
    color: 'var(--color-matrix-green)',
    config_options: [
      {
        key: 'code',
        type: 'code_editor',
        label: 'Python Code',
        description: 'Define an `execute(input, ctx)` function',
        placeholder: 'def execute(input, ctx):\n    return {"result": input}',
        language: 'python',
        rows: 10,
      },
    ],
    expression_guide: {
      title: 'Available Context',
      expressions: [
        { pattern: 'input', description: 'Output from previous node (function argument)' },
        { pattern: 'ctx', description: 'Execution context (node_outputs, etc.)' },
      ],
    },
  },
  sandbox_node: {
    node_type: 'sandbox_node',
    display_name: 'Sandbox Node',
    description: 'Runs user-defined Python code in an isolated sandbox',
    icon: Terminal,
    color: '#F97316',
    config_options: [
      {
        key: 'implementation',
        type: 'nested_config',
        label: 'Implementation',
        description: 'Sandbox language and execute(ctx, input_data, **kwargs) function',
        nested_options: [
          {
            key: 'type',
            type: 'select',
            label: 'Language',
            default: 'python',
            options: [{ value: 'python', label: 'Python' }],
          },
          {
            key: 'code',
            type: 'code_editor',
            label: 'Python Code',
            language: 'python',
            rows: 10,
          },
        ],
      },
      { key: 'timeout_seconds', type: 'number', label: 'Timeout (sec)', default: 5, min: 1, max: 60, step: 1 },
      { key: 'allowed_modules', type: 'text_list', label: 'Allowed Modules', description: 'One importable module per line' },
      { key: 'max_memory_mb', type: 'number', label: 'Maximum Memory (MB)', default: 128, min: 32, max: 1024, step: 32 },
    ],
    expression_guide: {
      title: 'Available Context',
      expressions: [
        { pattern: 'ctx', description: 'Execution context' },
        { pattern: 'input_data', description: 'Output from the previous node' },
      ],
    },
  },
  hitl_node: {
    node_type: 'hitl_node',
    display_name: 'Human-in-the-Loop',
    description: 'Pauses pipeline execution and requests user approval/input',
    icon: Hand,
    color: 'var(--color-alert-amber)',
    config_options: [
      {
        key: 'prompt',
        type: 'textarea',
        label: 'Prompt Message',
        description: 'Message shown to the user',
        placeholder: 'Do you want to continue?',
        rows: 3,
      },
      {
        key: 'input_type',
        type: 'select',
        label: 'Input Type',
        description: 'Type of input requested from the user',
        default: 'approval',
        options: [
          { value: 'approval', label: 'Approve / Reject' },
          { value: 'text', label: 'Text Input' },
          { value: 'choice', label: 'Choices' },
        ],
      },
      {
        key: 'choices',
        type: 'textarea',
        label: 'Choice List',
        description: 'Enter one item per line',
        placeholder: 'Option 1\nOption 2\nOption 3',
        rows: 4,
        visible_when: { field: 'input_type', value: 'choice' },
      },
      {
        key: 'timeout_seconds',
        type: 'number',
        label: 'Timeout (sec)',
        description: 'Maximum wait time for user response',
        default: 300,
        min: 30,
        max: 3600,
        step: 30,
      },
    ],
  },
  merge_node: {
    node_type: 'merge_node',
    display_name: 'Merge Node',
    description: 'Collects and merges outputs from parallel branches',
    icon: GitMerge,
    color: 'var(--color-electric-cyan)',
    config_options: [
      {
        key: 'mode',
        type: 'select',
        label: 'Mode',
        description: 'Select n8n-style merge contract mode',
        default: 'strategy',
        options: [
          { value: 'strategy', label: 'Legacy Strategy' },
          { value: 'append', label: 'Append' },
          { value: 'combine', label: 'Combine' },
          { value: 'choose_branch', label: 'Choose Branch' },
        ],
      },
      {
        key: 'merge_strategy',
        type: 'select',
        label: 'Legacy Merge Strategy',
        description: 'Legacy strategy used when mode=strategy',
        default: 'dict',
        options: [
          { value: 'dict', label: 'Dictionary {...}' },
          { value: 'list', label: 'List [...]' },
          { value: 'concat', label: 'String Concatenation' },
          { value: 'first', label: 'First Only' },
          { value: 'custom', label: 'Custom Function' },
        ],
        visible_when: { field: 'mode', value: 'strategy' },
      },
      {
        key: 'separator',
        type: 'text',
        label: 'Separator',
        description: 'Delimiter used for concat strategy',
        default: '\n---\n',
        visible_when: { field: 'merge_strategy', value: 'concat' },
      },
      {
        key: 'custom_code',
        type: 'code_editor',
        label: 'Custom Merge Code',
        description: 'Define `def merge(branches): ...`',
        placeholder: 'def merge(branches):\n    return branches',
        language: 'python',
        rows: 8,
        visible_when: { field: 'merge_strategy', value: 'custom' },
      },
      {
        key: 'append_flatten_lists',
        type: 'boolean',
        label: 'Flatten Lists',
        description: 'Expand list outputs into individual elements in append mode',
        default: true,
        visible_when: { field: 'mode', value: 'append' },
      },
      {
        key: 'combine_by',
        type: 'select',
        label: 'Combine By',
        description: 'Merge criterion used in combine mode',
        default: 'position',
        options: [
          { value: 'position', label: 'Position' },
          { value: 'fields', label: 'Matching Fields' },
          { value: 'all', label: 'All Combinations' },
        ],
        visible_when: { field: 'mode', value: 'combine' },
      },
      {
        key: 'match_fields',
        type: 'textarea',
        label: 'Match Fields',
        description: 'Field matching criteria (comma/newline separated)',
        placeholder: 'id\nmeta.session_id',
        rows: 3,
        visible_when: { field: 'combine_by', value: 'fields' },
      },
      {
        key: 'keep_unpaired',
        type: 'boolean',
        label: 'Include Unpaired',
        description: 'Include unmatched items in the output',
        default: false,
        visible_when: { field: 'mode', value: 'combine' },
      },
      {
        key: 'combine_clash_mode',
        type: 'select',
        label: 'Conflict Strategy',
        description: 'Key conflict strategy in combine mode',
        default: 'namespaced',
        options: [
          { value: 'namespaced', label: 'Namespaced' },
          { value: 'shallow', label: 'Shallow Merge' },
          { value: 'deep', label: 'Deep Merge' },
        ],
        visible_when: { field: 'mode', value: 'combine' },
      },
      {
        key: 'choose_branch',
        type: 'text',
        label: 'Branch Name',
        description: 'Preferred branch key in choose_branch mode',
        placeholder: 'right',
        visible_when: { field: 'mode', value: 'choose_branch' },
      },
      {
        key: 'choose_branch_index',
        type: 'number',
        label: 'Branch Index',
        description: '0-based index used when branch name does not match',
        default: 0,
        min: 0,
        step: 1,
        visible_when: { field: 'mode', value: 'choose_branch' },
      },
      {
        key: 'choose_fallback',
        type: 'select',
        label: 'Fallback on Selection Failure',
        default: 'first',
        options: [
          { value: 'first', label: 'First Branch' },
          { value: 'error', label: 'Error' },
          { value: 'empty', label: 'Empty Result (null)' },
        ],
        visible_when: { field: 'mode', value: 'choose_branch' },
      },
    ],
  },
  api_node: {
    node_type: 'api_node',
    display_name: 'API Node',
    description: 'Performs lightweight HTTP requests without UTCP tool definition',
    icon: Globe,
    color: 'var(--color-network-blue)',
    config_options: [
      {
        key: 'url',
        type: 'text',
        label: 'URL',
        description: 'API endpoint to request (Expression supported)',
        placeholder: 'https://api.example.com/endpoint/${input.id}',
        required: true,
      },
      {
        key: 'method',
        type: 'select',
        label: 'HTTP Method',
        default: 'GET',
        options: [
          { value: 'GET', label: 'GET' },
          { value: 'POST', label: 'POST' },
          { value: 'PUT', label: 'PUT' },
          { value: 'PATCH', label: 'PATCH' },
          { value: 'DELETE', label: 'DELETE' },
        ],
      },
      {
        key: 'timeout_seconds',
        type: 'number',
        label: 'Timeout (sec)',
        default: 30,
        min: 5,
        max: 300,
        step: 5,
      },
      {
        key: 'response_type',
        type: 'select',
        label: 'Response Type',
        default: 'json',
        options: [
          { value: 'json', label: 'JSON' },
          { value: 'text', label: 'Text' },
          { value: 'binary', label: 'Binary' },
        ],
      },
    ],
    expression_guide: {
      title: 'Expression System',
      expressions: [
        { pattern: '${input}', description: 'Full output from previous node' },
        { pattern: '${env.KEY}', description: 'Environment variable' },
      ],
    },
  },
  subgraph_node: {
    node_type: 'subgraph_node',
    display_name: 'Sub-Graph Node',
    description: 'Executes another saved pipeline as a subgraph',
    icon: Layers,
    color: 'var(--color-royal-gold)',
    config_options: [
      {
        key: 'target_pipeline_id',
        type: 'pipeline_selector',
        label: 'Target Pipeline',
        description: 'AI Instance ID to execute',
        required: true,
      },
      {
        key: 'max_depth',
        type: 'number',
        label: 'Max Recursion Depth',
        description: 'Maximum depth for subgraph-to-subgraph calls',
        default: 3,
        min: 1,
        max: 5,
        step: 1,
      },
      {
        key: 'inherit_context',
        type: 'boolean',
        label: 'Inherit Context',
        description: 'Pass current graph node outputs into subgraph',
        default: true,
      },
    ],
  },
  input_node: {
    node_type: 'input_node',
    display_name: 'Input Node',
    display_name_i18n_key: 'nodeConfigModal.inputNode.displayName',
    description: 'Injects user input or predefined values into the pipeline',
    description_i18n_key: 'nodeConfigModal.inputNode.description',
    icon: TextCursor,
    color: 'var(--color-cyan)',
    config_options: [
      {
        key: 'label',
        type: 'text',
        label: 'Label',
        label_i18n_key: 'nodeConfigModal.inputNode.fields.label.label',
        description: 'Display name shown on the node',
        description_i18n_key: 'nodeConfigModal.inputNode.fields.label.description',
        placeholder: 'User Query',
        placeholder_i18n_key: 'nodeConfigModal.inputNode.fields.label.placeholder',
      },
      {
        key: 'default_value',
        type: 'textarea',
        label: 'Default Value',
        label_i18n_key: 'nodeConfigModal.inputNode.fields.defaultValue.label',
        description: 'Static value. Leave empty to store null and pass through the current chat/session input.',
        description_i18n_key: 'nodeConfigModal.inputNode.fields.defaultValue.description',
        placeholder: 'Leave empty for chat/session input, or enter a static value...',
        placeholder_i18n_key: 'nodeConfigModal.inputNode.fields.defaultValue.placeholder',
        rows: 3,
        nullWhenEmpty: true,
      },
      {
        key: 'prompt_at_runtime',
        type: 'boolean',
        label: 'Request Runtime Input',
        label_i18n_key: 'nodeConfigModal.inputNode.fields.promptAtRuntime.label',
        description: 'Ask user input during execution (HITL style)',
        description_i18n_key: 'nodeConfigModal.inputNode.fields.promptAtRuntime.description',
        default: false,
      },
      {
        key: 'input_type',
        type: 'select',
        label: 'Input Type',
        label_i18n_key: 'nodeConfigModal.inputNode.fields.inputType.label',
        description: 'Data type requested from user at runtime',
        description_i18n_key: 'nodeConfigModal.inputNode.fields.inputType.description',
        default: 'text',
        options: [
          { value: 'text', label: 'Text', label_i18n_key: 'nodeConfigModal.inputNode.inputTypes.text' },
          { value: 'choice', label: 'Choices', label_i18n_key: 'nodeConfigModal.inputNode.inputTypes.choice' },
          { value: 'number', label: 'Number', label_i18n_key: 'nodeConfigModal.inputNode.inputTypes.number' },
        ],
        visible_when: { field: 'prompt_at_runtime', value: true },
      },
      {
        key: 'prompt_message',
        type: 'textarea',
        label: 'Prompt Message',
        label_i18n_key: 'nodeConfigModal.inputNode.fields.promptMessage.label',
        description: 'Message shown when runtime input is requested',
        description_i18n_key: 'nodeConfigModal.inputNode.fields.promptMessage.description',
        placeholder: 'Please enter a value...',
        placeholder_i18n_key: 'nodeConfigModal.inputNode.fields.promptMessage.placeholder',
        rows: 2,
        visible_when: { field: 'prompt_at_runtime', value: true },
      },
      {
        key: 'choices',
        type: 'textarea',
        label: 'Choice List',
        label_i18n_key: 'nodeConfigModal.inputNode.fields.choices.label',
        description: 'Enter one item per line',
        description_i18n_key: 'nodeConfigModal.inputNode.fields.choices.description',
        placeholder: 'Option 1\nOption 2\nOption 3',
        placeholder_i18n_key: 'nodeConfigModal.inputNode.fields.choices.placeholder',
        rows: 4,
        visible_when: { field: 'input_type', value: 'choice' },
      },
      {
        key: 'required',
        type: 'boolean',
        label: 'Required Input',
        label_i18n_key: 'nodeConfigModal.inputNode.fields.required.label',
        description: 'Whether this input must be provided',
        description_i18n_key: 'nodeConfigModal.inputNode.fields.required.description',
        default: false,
      },
    ],
    expression_guide: {
      title: 'Input Node Behavior',
      title_i18n_key: 'nodeConfigModal.inputNode.behavior.title',
      expressions: [
        {
          pattern: 'default_value set',
          pattern_i18n_key: 'nodeConfigModal.inputNode.behavior.defaultValuePattern',
          description: 'Outputs that value immediately',
          description_i18n_key: 'nodeConfigModal.inputNode.behavior.defaultValueDescription',
        },
        {
          pattern: 'prompt_at_runtime',
          pattern_i18n_key: 'nodeConfigModal.inputNode.behavior.promptAtRuntimePattern',
          description: 'Waits for user input during execution (HITL)',
          description_i18n_key: 'nodeConfigModal.inputNode.behavior.promptAtRuntimeDescription',
        },
        {
          pattern: 'default_value null/empty',
          pattern_i18n_key: 'nodeConfigModal.inputNode.behavior.noDefaultPattern',
          description: 'Uses the current chat/session input for this graph run',
          description_i18n_key: 'nodeConfigModal.inputNode.behavior.noDefaultDescription',
        },
      ],
    },
  },
  output_node: {
    node_type: 'output_node',
    display_name: 'Output Node',
    description: 'Explicit graph termination point (sink node)',
    icon: Flag,
    color: 'var(--color-royal-gold)',
    config_options: [],
  },
}

/** NestedConfigField props */
interface NestedConfigFieldProps {
  option: ConfigOption
  value: Record<string, unknown> | undefined
  onChange: (value: Record<string, unknown>) => void
  tools?: Tool[]
  aiInstances?: AIInstance[]
}

/**
 * NestedConfigField - nested config fields (e.g., reasoning config)
 */
function NestedConfigField({ option, value, onChange, tools, aiInstances }: NestedConfigFieldProps) {
  const [expanded, setExpanded] = useState(false)
  const rawValue = value || {}
  const currentValue = resolveProviderNestedConfigEffectiveValue(rawValue, option.nested_options)
  const activationRequirement = option.activation_requirement
  const activationRequirementApplies = matchesProviderConfigCondition(
    currentValue,
    activationRequirement?.when,
  )
  const activationRequirementSatisfied = !activationRequirement || activationRequirement.any_of.some(
    (key) => hasConfiguredProviderOptionValue(currentValue[key]),
  )

  const handleNestedChange = (key: string, val: unknown) => {
    onChange({ ...rawValue, [key]: val })
  }

  return (
    <div className="border border-ide-border rounded-lg overflow-hidden">
      <button
        type="button"
        onClick={() => setExpanded(!expanded)}
        className="w-full flex items-center justify-between p-2.5 hover:bg-ide-hover transition-colors"
      >
        <span className="text-sm font-medium text-ide-text">{option.label || option.key}</span>
        {expanded ? (
          <ChevronDown size={14} className="" />
        ) : (
          <ChevronRight size={14} className="" />
        )}
      </button>
      {expanded && (
        <div className="p-3 pt-0 space-y-3 bg-ide-panel">
          {activationRequirement && activationRequirementApplies && !activationRequirementSatisfied && (
            <div className="rounded border border-amber-500/30 bg-amber-500/10 px-2 py-1.5 text-xs text-amber-300">
              {activationRequirement.message}
            </div>
          )}
          {option.description && (
            <p className="text-xs border-b border-ide-border pb-2">{option.description}</p>
          )}
          {(option.nested_options || [])
            .filter((nestedOpt) => {
              const condition = nestedOpt.visible_when
              if (!condition) return true
              return matchesProviderConfigCondition(currentValue, condition)
            })
            .map((nestedOpt) => (
            <div key={nestedOpt.key} className="space-y-1.5">
              <label className="text-xs font-medium text-ide-text">{nestedOpt.label || nestedOpt.key}</label>
              {nestedOpt.helper && (
                <p className="text-xs">{nestedOpt.helper}</p>
              )}
              <ConfigField
                option={nestedOpt}
                value={currentValue[nestedOpt.key]}
                onChange={(key, val) => handleNestedChange(key, val)}
                tools={tools}
                aiInstances={aiInstances}
              />
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

/**
 * Dynamic config field renderer
 */
function ConfigField({ option, value, onChange, tools, aiInstances }: ConfigFieldProps) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(false)
  const handleChange = (newValue: unknown) => {
    onChange(option.key, newValue)
  }

  switch (option.type) {
    case 'text':
      return (
        <input
          type="text"
          value={(value as string) || ''}
          onChange={(e: ChangeEvent<HTMLInputElement>) => handleChange(e.target.value)}
          placeholder={option.placeholder}
          className="input"
        />
      )

    case 'text_list':
      return (
        <textarea
          value={Array.isArray(value) ? value.join('\n') : ''}
          onChange={(e: ChangeEvent<HTMLTextAreaElement>) => handleChange(
            e.target.value.split(/\r?\n/).map((item) => item.trim()).filter(Boolean)
          )}
          placeholder={option.placeholder}
          rows={option.rows || 4}
          className="input resize-y min-h-[80px] font-mono text-sm"
        />
      )

    case 'textarea':
      {
        const textValue = value == null ? '' : String(value)
        const rowCount = option.rows || 3
        const title = option.label || option.key
        const usesNullEmpty = Boolean(option.nullWhenEmpty)
        const handleTextAreaChange = (nextValue: string) => {
          handleChange(usesNullEmpty && nextValue === '' ? null : nextValue)
        }
        return (
          <div className="space-y-1.5">
            {usesNullEmpty && (
              <div className="flex items-center justify-between gap-2 rounded-md border border-ide-border px-2 py-1.5 text-xs">
                <span>Empty stores <code className="font-mono text-ide-accent">null</code> and passes chat/session input.</span>
                <button
                  type="button"
                  onClick={() => handleChange(null)}
                  className="rounded border border-ide-border px-2 py-0.5 text-ide-text hover:bg-ide-hover"
                >
                  Use chat input
                </button>
              </div>
            )}
            <div className="flex justify-end">
              <ExpandEditorButton
                onClick={() => setExpanded(true)}
                title={t('common.expandEditor')}
              />
            </div>
            <textarea
              value={textValue}
              onChange={(e: ChangeEvent<HTMLTextAreaElement>) => handleTextAreaChange(e.target.value)}
              placeholder={option.placeholder}
              rows={rowCount}
              className="input resize-y min-h-[80px]"
            />
            <ExpandedEditorModal
              open={expanded}
              onClose={() => setExpanded(false)}
              title={title}
              subtitle={option.description}
              closeLabel={t('common.close')}
            >
              <textarea
                value={textValue}
                onChange={(e: ChangeEvent<HTMLTextAreaElement>) => handleTextAreaChange(e.target.value)}
                placeholder={option.placeholder}
                rows={18}
                className="input h-full min-h-[420px] resize-none font-mono text-sm leading-relaxed"
              />
            </ExpandedEditorModal>
          </div>
        )
      }

    case 'code_editor':
      {
        const codeValue = (value as string) || option.placeholder || ''
        const rowCount = option.rows || 8
        const title = option.label || option.key
        return (
          <div className="space-y-1.5">
            <div className="flex justify-end">
              <ExpandEditorButton
                onClick={() => setExpanded(true)}
                title={t('common.expandEditor')}
              />
            </div>
            <textarea
              value={codeValue}
              onChange={(e: ChangeEvent<HTMLTextAreaElement>) => handleChange(e.target.value)}
              rows={rowCount}
              className="input font-mono text-sm resize-y min-h-[160px]"
              style={{ fontFamily: 'JetBrains Mono, Fira Code, monospace' }}
            />
            <ExpandedEditorModal
              open={expanded}
              onClose={() => setExpanded(false)}
              title={title}
              subtitle={option.description}
              closeLabel={t('common.close')}
            >
              <textarea
                value={codeValue}
                onChange={(e: ChangeEvent<HTMLTextAreaElement>) => handleChange(e.target.value)}
                rows={24}
                className="input h-full min-h-[420px] resize-none font-mono text-sm leading-relaxed"
                style={{ fontFamily: 'JetBrains Mono, Fira Code, monospace' }}
              />
            </ExpandedEditorModal>
          </div>
        )
      }

    case 'number':
      return (
        <input
          type="number"
          value={((value as number) ?? option.default ?? '') as string | number}
          onChange={(e: ChangeEvent<HTMLInputElement>) => handleChange(Number(e.target.value))}
          min={option.min}
          max={option.max}
          step={option.step}
          className="input w-32"
        />
      )

    case 'boolean':
      return (
        <label className="flex items-center gap-2 cursor-pointer">
          <input
            type="checkbox"
            checked={(value as boolean) ?? (option.default as boolean) ?? false}
            onChange={(e: ChangeEvent<HTMLInputElement>) => handleChange(e.target.checked)}
            className="w-4 h-4 rounded border-ide-border bg-ide-bg accent-ide-accent"
          />
          <span className="text-sm">
            {(value ?? option.default) ? t('nodeConfigModal.common.enabled') : t('nodeConfigModal.common.disabled')}
          </span>
        </label>
      )

    case 'select':
      return (
        <select
          value={(value as string) ?? (option.default as string) ?? ''}
          onChange={(e: ChangeEvent<HTMLSelectElement>) => handleChange(e.target.value)}
          className="input"
        >
          {option.options?.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
      )

    case 'tool_selector_single':
      return (
        <select
          value={(value as string) || ''}
          onChange={(e: ChangeEvent<HTMLSelectElement>) => handleChange(e.target.value)}
          className="input"
        >
          <option value="">{t('nodeConfigModal.common.selectTool')}</option>
          {tools?.map((tool) => (
            <option key={tool.name} value={tool.name}>
              {tool.display_name || tool.name}
            </option>
          ))}
        </select>
      )

    case 'pipeline_selector':
      return (
        <select
          value={(value as string) || ''}
          onChange={(e: ChangeEvent<HTMLSelectElement>) => handleChange(e.target.value)}
          className="input"
        >
          <option value="">{t('nodeConfigModal.common.selectPipeline')}</option>
          {aiInstances?.map((ai) => (
            <option key={ai.ai_instance_id} value={ai.ai_instance_id}>
              {ai.name}
            </option>
          ))}
        </select>
      )

    case 'range':
      return (
        <div className="space-y-1">
          <div className="flex items-center justify-between text-xs">
            <span>{option.min ?? 0}</span>
            <span className="font-medium text-ide-text">
              {(value as number) ?? (option.default as number) ?? 0}
            </span>
            <span>{option.max ?? 1}</span>
          </div>
          <input
            type="range"
            min={option.min ?? 0}
            max={option.max ?? 1}
            step={option.step ?? 0.1}
            value={(value as number) ?? (option.default as number) ?? 0}
            onChange={(e: ChangeEvent<HTMLInputElement>) => handleChange(parseFloat(e.target.value))}
            className="w-full accent-ide-accent"
          />
        </div>
      )

    case 'nested_config':
      return (
        <NestedConfigField
          option={option}
          value={value as Record<string, unknown> | undefined}
          onChange={(nested) => handleChange(nested)}
          tools={tools}
          aiInstances={aiInstances}
        />
      )

    default:
      return (
        <input
          type="text"
          value={(value as string) || ''}
          onChange={(e: ChangeEvent<HTMLInputElement>) => handleChange(e.target.value)}
          className="input"
        />
      )
  }
}


interface SegmentToggleProps {
  label: string
  icon: ReactNode
  active: boolean
  onClick: () => void
  description?: string
  color?: string
}

function SegmentToggle({ label, icon, active, onClick, description, color = 'text-ide-accent' }: SegmentToggleProps) {
  return (
    <button
      onClick={onClick}
      className={clsx(
        'group relative flex flex-col items-center justify-center gap-1.5 p-2 rounded-lg border transition-all duration-200 select-none min-h-[60px]',
        active
          ? 'border-ide-control-border-active'
          : 'bg-ide-control-bg hover:bg-ide-control-hover border-ide-control-border hover:border-ide-control-border-hover opacity-80 hover:opacity-100'
      )}
    >
      <div
        className={clsx(
          'p-1.5 rounded-md transition-colors',
          active ? '' : ''
        )}
      >
        <div className={clsx('transition-colors', active ? color : 'text-ide-muted group-hover:text-ide-text')}>
          {icon}
        </div>
      </div>
      <div className="flex flex-col items-center">
        <span
          className={clsx(
            'text-[10px] font-semibold uppercase tracking-wider',
            active ? 'text-ide-text' : 'text-ide-muted'
          )}
        >
          {label}
        </span>
      </div>
      {active && (
        <span className="absolute top-2 right-2 w-1.5 h-1.5 rounded-full bg-ide-accent shadow-[0_0_6px_var(--accent-primary)]" />
      )}
    </button>
  )
}

/** Extended tool type for ToolSelector */
interface ExtendedTool extends Tool {
  category?: string
  subcategory?: string
  category_path?: string
  categoryPath?: string
  source?: 'utcp' | 'custom' | 'mcp'
  isMcpTool?: boolean
  isNativeTool?: boolean
  connectorId?: string
  tags?: string[]
  icon_url?: string
}

/**
 * NodeConfigModal - node configuration modal (supports dynamic schema)
 */
function NodeConfigModal({ isOpen, onClose, nodeId, nodeType, initialConfig }: NodeConfigModalProps) {
  const { t } = useTranslation()
  const overlayDismiss = useOverlayDismissGuard(onClose)
  const {
    updateNode,
    tools: storeTools,
    setTools,
    aiInstances,
    nodes,
    edges,
    nodeMetaMap,
    awaitDependencyMap,
  } = useGraphStoreContext((state) => ({
    updateNode: state.updateNode,
    tools: state.tools,
    setTools: state.setTools,
    aiInstances: state.aiInstances,
    nodes: state.nodes,
    edges: state.edges,
    nodeMetaMap: state.nodeMetaMap,
    awaitDependencyMap: state.awaitDependencyMap,
  }), shallow) as unknown as StoreState
  const [config, setConfig] = useState<NodeConfig>({})
  const [showExpressionGuide, setShowExpressionGuide] = useState(false)
  const [systemPromptExpanded, setSystemPromptExpanded] = useState(false)
  const [userPromptExpanded, setUserPromptExpanded] = useState(false)

  // State for LLM Node
  const [providers, setProviders] = useState<ProviderInfo[]>([])
  const [providersLoaded, setProvidersLoaded] = useState(false)
  const [providerSchema, setProviderSchema] = useState<ProviderSchema | null>(null)
  const [loadingSchema, setLoadingSchema] = useState(false)
  const [useCustomModel, setUseCustomModel] = useState(false)

  // State for Tool Node
  const [toolManifest, setToolManifest] = useState<ToolManifest | null>(null)
  const [loadingManifest, setLoadingManifest] = useState(false)

  useEffect(() => {
    if (!isOpen) return
    return acquireModalBodyState()
  }, [isOpen])

  // Full tool list (UTCP + User Tools)
  const [availableTools, setAvailableTools] = useState<ExtendedTool[]>([])
  const [toolCategoryTree, setToolCategoryTree] = useState<UTCPToolCategoryTreeNode[]>([])
  const [toolsLoaded, setToolsLoaded] = useState(false)

  const manifest = useMemo(() => NODE_MANIFESTS[nodeType], [nodeType])
  const localizedManifest = useMemo(() => manifest ? localizeNodeManifest(t, manifest) : undefined, [t, manifest])
  const rawJsonLabels = useMemo(() => buildRawJsonConfigEditorLabels(t), [t])

  // Load initial configuration
  useEffect(() => {
    if (!isOpen) return

    const nextConfig: NodeConfig = initialConfig ? { ...initialConfig } : {}
    if (nodeType === 'llm_node') {
      const userPrompt = typeof nextConfig.user_prompt === 'string' ? nextConfig.user_prompt.trim() : ''
      if (!userPrompt) {
        nextConfig.user_prompt = DEFAULT_LLM_USER_PROMPT
      }
    }
    setConfig(nextConfig)
  }, [isOpen, initialConfig, nodeType])

  // Load full tool list (cache-first strategy)
  useEffect(() => {
    if (!isOpen) return

    // 1) Prefer tool list from store if already available (instant load)
    if (storeTools && storeTools.length > 0) {
      setAvailableTools(storeTools as ExtendedTool[])
      setToolsLoaded(true)
      void loadToolDiscoveryCached()
        .then(({ categoryTree }) => setToolCategoryTree(Array.isArray(categoryTree) ? categoryTree : []))
        .catch(() => setToolCategoryTree([]))
      return
    }

    // 2) If store is empty, request from API
    const loadTools = async () => {
      try {
        const { utcpTools: utcpResult, userTools: userResult, categoryTree } = await loadToolDiscoveryCached().catch(
          () => ({ utcpTools: [], userTools: [], categoryTree: [] })
        )

        const utcpTools = ((utcpResult as any).tools || utcpResult || []) as ExtendedTool[]
        const userTools = (((userResult as any).tools || userResult || []) as any[]).map((t: any) => {
          const def = t.definition || {}
          const isMcp = t.category === 'mcp' || def.tool_provider?.provider_type === 'mcp'

          let connectorId: string | null = null
          if (isMcp) {
            connectorId = def.metadata?.connector_id || def.metadata?.server || null
            if (!connectorId && t.name) {
              const match = t.name.match(/^(?:mcp_)?([^_]+)_/)
              if (match) connectorId = match[1]
            }
            connectorId = connectorId || 'unknown-server'
          }

          return {
            ...def,
            name: t.name,
            display_name: t.display_name || t.name,
            description: t.description,
            category: isMcp ? 'mcp' : (t.category || 'custom'),
            subcategory: isMcp ? `mcp/${connectorId}` : t.subcategory,
            category_path: isMcp ? `mcp/${connectorId}` : (def.category_path || t.category_path),
            isMcpTool: isMcp,
            source: isMcp ? 'mcp' : 'custom',
            connectorId: connectorId,
            icon_url: def.icon_url || t.icon_url,
          } as ExtendedTool
        })

        const mergedTools = [...utcpTools, ...userTools]
        setAvailableTools(mergedTools)
        setToolCategoryTree(Array.isArray(categoryTree) ? categoryTree : [])
        setToolsLoaded(true)

        // Update store (cache)
        setTools(mergedTools)
      } catch (error) {
        console.error('Failed to load tools:', error)
        setAvailableTools(storeTools as ExtendedTool[] || [])
        setToolsLoaded(true)
      }
    }

    loadTools()
  }, [isOpen, storeTools, setTools])

  // Reset state when modal closes
  useEffect(() => {
    if (!isOpen) {
      setToolsLoaded(false)
      setSystemPromptExpanded(false)
      setUserPromptExpanded(false)
    }
  }, [isOpen])

  // Load provider list (for LLM Node)
  useEffect(() => {
    if (isOpen && nodeType === 'llm_node' && !providersLoaded) {
      apiClient.listProviders()
        .then((res: unknown) => {
          const response = res as { providers?: ProviderInfo[] }
          setProviders(response.providers || [])
          setProvidersLoaded(true)
        })
        .catch(() => {
          setProviders([])
          setProvidersLoaded(true)
        })
    }
  }, [isOpen, nodeType, providersLoaded])

  // Tools used by ConfigField (prefer availableTools, fallback to storeTools)
  const tools = toolsLoaded ? availableTools : (storeTools || [])

  // Load provider schema (LLM Node - when provider changes)
  const configProvider = (config as any)?.provider
  const configModel = (
    ((config as any)?.model as string | undefined)?.trim() ||
    (((config as any)?.model_override as string | undefined)?.trim() || undefined)
  )
  const configAuthMode =
    (((config as any)?.auth_mode as string | undefined)?.trim() || null)
  // The separate-summary-model toggle lives flat on the node config
  // (token_settings storage_scope: root). The binding editor must mount in this
  // surface too — the toggle alone promised controls that were unreachable.
  const summaryModelEnabled = (config as any)?.compaction_summary_model_enabled === true
  const rawSummaryBinding = (config as any)?.compaction_summary_llm
  const summaryBinding: CompactionSummaryBinding | undefined =
    rawSummaryBinding && typeof rawSummaryBinding === 'object' && !Array.isArray(rawSummaryBinding)
      ? (rawSummaryBinding as CompactionSummaryBinding)
      : undefined
  const providerSchemaId = providerSchema?.provider
  const providerSchemaModel = (providerSchema as any)?.model_verification?.selected_model ?? null
  const providerSchemaAuthMode = providerSchema?.auth_mode ?? null

  useEffect(() => {
    if (isOpen && nodeType === 'llm_node' && configProvider) {
      const normalizedModel = (configModel || '').trim() || null
      if (
        providerSchemaId === configProvider &&
        providerSchemaModel === normalizedModel &&
        providerSchemaAuthMode === configAuthMode
      ) return
      setLoadingSchema(true)
      apiClient.getProviderSchema(configProvider, normalizedModel, configAuthMode)
        .then((schema: unknown) => setProviderSchema(schema as ProviderSchema))
        .catch(() => setProviderSchema(null))
        .finally(() => setLoadingSchema(false))
    } else if (nodeType === 'llm_node' && !configProvider) {
      setProviderSchema(null)
      setLoadingSchema(false)
    }
  }, [isOpen, nodeType, configProvider, configModel, configAuthMode, providerSchemaId, providerSchemaModel, providerSchemaAuthMode])

  useEffect(() => {
    if (nodeType !== 'llm_node') return
    setUseCustomModel(false)
  }, [nodeType, configProvider])

  useEffect(() => {
    if (nodeType !== 'llm_node') return
    if (!providerSchema?.supported_models || providerSchema.supported_models.length === 0) return
    const currentModel = (configModel || '').trim()
    if (!currentModel) return
    const modelExists = providerSchema.supported_models.some((modelInfo) => modelInfo.id === currentModel)
    setUseCustomModel(!modelExists)
  }, [nodeType, configModel, providerSchema?.supported_models])

  // Load tool manifest (Tool Node - when tool changes)
  const configToolName = (config as any)?.tool_name
  const toolManifestName = toolManifest?.name

  useEffect(() => {
    if (isOpen && nodeType === 'tool_node' && configToolName) {
      if (toolManifestName === configToolName) return

      // First, look up in tools store
      const toolFromStore = tools.find(t => t.name === configToolName) as ToolManifest | undefined
      if (toolFromStore) {
        setToolManifest(toolFromStore)
      } else {
        // If not in store, call API
        setLoadingManifest(true)
        apiClient.getToolManifest(configToolName)
          .then((manifest) => setToolManifest(manifest as unknown as ToolManifest))
          .catch(() => setToolManifest(null))
          .finally(() => setLoadingManifest(false))
      }
    } else if (nodeType === 'tool_node' && !configToolName) {
      setToolManifest(null)
    }
  }, [isOpen, nodeType, configToolName, tools, toolManifestName])

  const handleFieldChange = useCallback((key: string, value: unknown) => {
    setConfig((prev) => ({ ...prev, [key]: value }))
  }, [])

  const selectedToolBindings = useMemo(() => {
    const rawTools = config.tools
    if (Array.isArray(rawTools)) {
      return rawTools.filter((tool): tool is string => typeof tool === 'string')
    }

    const rawAllowedTools = config.allowed_tools
    if (Array.isArray(rawAllowedTools)) {
      return rawAllowedTools.filter((tool): tool is string => typeof tool === 'string')
    }

    return []
  }, [config.tools, config.allowed_tools])

  const handleToolBindingsChange = useCallback((nextTools: string[]) => {
    setConfig((prev) => {
      const nextConfig: NodeConfig = {
        ...prev,
        tools: nextTools,
      }
      delete nextConfig.allowed_tools
      return nextConfig
    })
  }, [])

  useEffect(() => {
    if (nodeType !== 'llm_node') return
    const model = (((config as any)?.model as string | undefined) || '').trim()
    const legacyOverride = (((config as any)?.model_override as string | undefined) || '').trim()
    if (model || !legacyOverride) return
    setConfig((prev) => ({
      ...prev,
      model: legacyOverride,
      model_override: undefined,
    }))
  }, [nodeType, (config as any)?.model, (config as any)?.model_override])

  const supportedModels = providerSchema?.supported_models || []
  const hasSupportedModels = supportedModels.length > 0
  const currentModel = (configModel || '').trim()
  const currentModelInList = currentModel
    ? supportedModels.some((modelInfo) => modelInfo.id === currentModel)
    : false
  const modelVerificationStatus = providerSchema?.model_verification?.status || (currentModel && !currentModelInList ? 'unverified' : 'unspecified')
  const modelVerificationWarning = resolveModelCompatWarning(
    t,
    providerSchema?.model_verification?.warning,
    providerSchema?.model_verification?.warning_i18n_key
  )
  const isUnverifiedModel = modelVerificationStatus === 'unverified'
  const handleSelectModelFromList = useCallback(() => {
    if (currentModel && hasSupportedModels && !currentModelInList) {
      handleFieldChange('model', '')
    }
    setUseCustomModel(false)
  }, [currentModel, hasSupportedModels, currentModelInList, handleFieldChange])
  const handleSelectCustomModelInput = useCallback(() => {
    setUseCustomModel(true)
  }, [])

  const expressionCatalog = useMemo(() => {
    if (nodeType !== 'llm_node') return []
    return buildLLMExpressionCatalog({
      targetNodeId: nodeId,
      nodes,
      edges,
      nodeMetaMap,
      awaitDependencyMap,
    })
  }, [nodeType, nodeId, nodes, edges, nodeMetaMap, awaitDependencyMap])

  const expressionGuideExpressions = useMemo(() => {
    const staticExpressions = localizedManifest?.expression_guide?.expressions || []
    if (nodeType !== 'llm_node') return staticExpressions
    const dynamicExpressions: ExpressionExample[] = expressionCatalog.map((item) => ({
      pattern: item.pattern,
      description: item.description,
    }))
    return dedupeExpressionExamples([...dynamicExpressions, ...staticExpressions])
  }, [localizedManifest, nodeType, expressionCatalog])

  const saveShortcutLabel = useMemo(() => formatShortcutLabel(STUDIO_SHORTCUTS.SAVE_ACTIVE_EDITOR), [])

  const handleSave = useCallback(() => {
    if (nodeType === 'llm_node') {
      const normalizedUserPrompt = typeof config.user_prompt === 'string' && config.user_prompt.trim().length > 0
        ? config.user_prompt
        : DEFAULT_LLM_USER_PROMPT
      const { response_segments, ...llmConfig } = config
      updateNode(nodeId, {
        llm_config: { ...llmConfig, user_prompt: normalizedUserPrompt },
        responseSegments: response_segments,
      })
    } else if (nodeType === 'tool_node') {
      const { tool_name: selectedToolName, ...toolArgs } = config
      updateNode(nodeId, {
        tool_name: selectedToolName,
        tool_config: toolArgs,
      })
    } else if (nodeType === 'input_node') {
      updateNode(nodeId, {
        config: {
          ...config,
          default_value: config.default_value === '' ? null : config.default_value,
        },
      })
    } else {
      updateNode(nodeId, { config })
    }
    onClose()
  }, [nodeId, nodeType, config, updateNode, onClose])

  useKeyboardShortcut({
    shortcut: STUDIO_SHORTCUTS.SAVE_ACTIVE_EDITOR,
    onTrigger: () => handleSave(),
    enabled: isOpen,
    target: typeof document !== 'undefined' ? document : null,
    preventDefault: true,
    stopPropagation: false,
    capture: true,
  })

  if (!isOpen || !manifest || !localizedManifest) return null

  const Icon = localizedManifest.icon
  const swatchColor = localizedManifest.color || 'var(--accent-primary)'

  // Check visible_when condition
  const isOptionVisible = (option: ConfigOption): boolean => {
    if (!option.visible_when) return true
    const { field, value } = option.visible_when
    return config[field] === value
  }

  const modalContent = (
    <div
      className="modal-overlay modal-overlay-responsive modal-overlay-sheet"
      onPointerDownCapture={overlayDismiss.onRootPointerDownCapture}
      onPointerDown={overlayDismiss.onOverlayPointerDown}
      onClick={overlayDismiss.onOverlayClick}
    >
      <div
        className="panel modal-shell-responsive modal-shell-sheet !rounded-[28px] w-full max-w-[800px] max-h-[92dvh] min-h-0 flex flex-col animate-scale-in sm:!rounded-2xl sm:max-h-[85vh]"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="panel-header !py-4">
          <div className="flex min-w-0 items-center gap-3">
            <div
              className="p-2 rounded-lg"
              style={{ background: `color-mix(in srgb, ${swatchColor} 18%, transparent)` }}
            >
              <Icon size={20} style={{ color: swatchColor }} />
            </div>
            <div className="min-w-0">
              <h3 className="truncate text-base font-semibold text-ide-text">
                {localizedManifest.display_name}
              </h3>
              <p className="mt-0.5 text-xs break-words">
                {localizedManifest.description}
              </p>
            </div>
          </div>
          <button onClick={onClose} className="btn-icon shrink-0">
            <X size={18} />
          </button>
        </div>

        {/* Body - scroll area */}
        <div className="flex-1 min-h-0 overflow-y-auto scrollbar-thin p-4 space-y-4">
          {/* LLM Node dynamic settings */}
          {nodeType === 'llm_node' && (
            <div className="space-y-6">

              {/* Top 2-column grid: base settings & output settings */}
              <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">

                {/* Left Column: Provider & Model */}
                <div className="space-y-4">
                  <h4 className="text-sm font-semibold text-ide-text flex items-center gap-2">
                    <Bot size={16} className="text-ide-accent" />
                    {t('nodeConfigModal.llm.modelConfiguration')}
                  </h4>

                  {/* Provider */}
                  <div className="space-y-1.5">
                    <label className="text-xs font-medium">{t('nodeConfigModal.llm.provider')}</label>
                    <select
                      value={(config as any)?.provider || ''}
                      onChange={(e: ChangeEvent<HTMLSelectElement>) => {
                        const nextProvider = e.target.value
                        setConfig((prev) => ({
                          ...prev,
                          provider: nextProvider,
                          model: '',
                          model_override: undefined,
                        }))
                        setUseCustomModel(false)
                      }}
                      className="input"
                    >
                      <option value="">{t('nodeConfigModal.llm.selectProvider')}</option>
                      {providers.map((p) => (
                        <option key={p.provider} value={p.provider}>{p.display_name}</option>
                      ))}
                    </select>
                  </div>

                  {/* Model */}
                  {(config as any)?.provider && (
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium">{t('nodeConfigModal.llm.model')}</label>
                      {hasSupportedModels && (
                        <div className="mb-2 inline-flex rounded border border-ide-border p-0.5">
                          <button
                            type="button"
                            onClick={handleSelectModelFromList}
                            className={clsx(
                              'px-2 py-1 text-xs rounded transition-colors',
                              !useCustomModel ? 'bg-ide-panel text-ide-text' : 'hover:text-ide-text'
                            )}
                          >
                            {t('modelCompat.listSelect')}
                          </button>
                          <button
                            type="button"
                            onClick={handleSelectCustomModelInput}
                            className={clsx(
                              'px-2 py-1 text-xs rounded transition-colors',
                              useCustomModel ? 'bg-ide-panel text-ide-text' : 'hover:text-ide-text'
                            )}
                          >
                            {t('modelCompat.customInput')}
                          </button>
                        </div>
                      )}
                      {!useCustomModel && hasSupportedModels ? (
                        <select
                          value={(config as any)?.model || ''}
                          onChange={(e: ChangeEvent<HTMLSelectElement>) => handleFieldChange('model', e.target.value)}
                          className="input"
                        >
                          <option value="">{t('nodeConfigModal.llm.selectModel')}</option>
                          {supportedModels.map((m) => (
                            <option key={m.id} value={m.id}>{m.display_name}</option>
                          ))}
                        </select>
                      ) : (
                        <input
                          type="text"
                          value={(config as any)?.model || ''}
                          onChange={(e: ChangeEvent<HTMLInputElement>) => handleFieldChange('model', e.target.value)}
                          placeholder="gpt-4o-mini, claude-3-5-sonnet..."
                          className="input"
                        />
                      )}
                      {modelVerificationStatus === 'verified' && currentModel && (
                        <div className="text-2xs kait-status-text--success">
                          {t('modelCompat.manifestVerifiedModel')}
                        </div>
                      )}
                      {modelVerificationStatus === 'unverified' && currentModel && (
                        <div className="text-2xs kait-status-text--warning">
                          {modelVerificationWarning || t('modelCompat.customModelUnverifiedAdvancedFallback')}
                        </div>
                      )}
                    </div>
                  )}

                  {/* API Key (Collapsible) */}
                  <details className="group">
                    <summary className="flex items-center gap-2 text-xs font-medium cursor-pointer hover:text-ide-text select-none">
                      <ChevronRight size={12} className="transition-transform group-open:rotate-90" />
                      {t('nodeConfigModal.llm.credentials')}
                    </summary>
                    <div className="pt-2 space-y-2 pl-4 border-l border-ide-border ml-1.5 mt-1">
                      <div className="space-y-1">
                        <label className="text-xs">{t('nodeConfigModal.llm.apiKey')}</label>
                        <input
                          type="password"
                          value={(config as any)?.api_key || ''}
                          onChange={(e: ChangeEvent<HTMLInputElement>) => handleFieldChange('api_key', e.target.value)}
                          placeholder={t('nodeConfigModal.llm.apiKeyPlaceholder')}
                          className="input"
                        />
                      </div>
                      <div className="space-y-1">
                        <label className="text-xs">{t('nodeConfigModal.llm.envVar')}</label>
                        <input
                          type="text"
                          value={(config as any)?.api_key_env || ''}
                          onChange={(e: ChangeEvent<HTMLInputElement>) => handleFieldChange('api_key_env', e.target.value)}
                          placeholder={t('nodeConfigModal.llm.envVarPlaceholder')}
                          className="input"
                        />
                      </div>
                    </div>
                  </details>
                </div>

                {/* Right Column: Output Configuration (Visual Segments) */}
                <div className="space-y-4">
                  <h4 className="text-sm font-semibold text-ide-text flex items-center gap-2">
                    <LayoutTemplate size={16} className="text-ide-accent" />
                    {t('nodeConfigModal.llm.outputSegments')}
                  </h4>
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    <SegmentToggle
                      label="Thinking"
                      icon={<Brain size={16} />}
                      active={((config as any)?.response_segments?.thinking ?? true)}
                      onClick={() => {
                        const current = (config as any)?.response_segments || {}
                        handleFieldChange('response_segments', { ...current, thinking: !(current.thinking ?? true) })
                      }}
                      color="kait-segment-icon--thinking"
                    />
                    <SegmentToggle
                      label="Content"
                      icon={<MessageSquare size={16} />}
                      active={((config as any)?.response_segments?.content ?? true)}
                      onClick={() => {
                        const current = (config as any)?.response_segments || {}
                        handleFieldChange('response_segments', { ...current, content: !(current.content ?? true) })
                      }}
                      color="kait-segment-icon--content"
                    />
                    <SegmentToggle
                      label="Tool Calls"
                      icon={<Wrench size={16} />}
                      active={(((config as any)?.response_segments?.tool ?? (config as any)?.response_segments?.tool_calls) ?? true)}
                      onClick={() => {
                        const current = (config as any)?.response_segments || {}
                        const next = !((current.tool ?? current.tool_calls) ?? true)
                        handleFieldChange('response_segments', { ...current, tool: next })
                      }}
                      color="kait-segment-icon--tool"
                    />
                    <SegmentToggle
                      label="Tool Output"
                      icon={<Terminal size={16} />}
                      active={((config as any)?.response_segments?.tool_output ?? true)}
                      onClick={() => {
                        const current = (config as any)?.response_segments || {}
                        handleFieldChange('response_segments', { ...current, tool_output: !(current.tool_output ?? true) })
                      }}
                      color="kait-segment-icon--tool-output"
                    />
                  </div>
                </div>
              </div>

              {/* Dynamic Options from Provider Schema */}
              {providerSchema && (providerSchema.config_options || providerSchema.native_tools) && (
                <div className="p-4 rounded-lg bg-ide-panel border border-ide-border space-y-4">
                  {/* Config Options */}
                  {(providerSchema.config_options || []).length > 0 && (
                    <div className="space-y-3">
                      <h5 className="text-xs font-semibold uppercase tracking-wider">{t('nodeConfigModal.llm.params')}</h5>
                      <div className="grid grid-cols-1 gap-x-4 gap-y-3 lg:grid-cols-2">
                        {(providerSchema.config_options || []).map((opt) => {
                          if (opt.key === 'model_override') return null
                          const compatibilityStatus = opt.compatibility?.status || (isUnverifiedModel ? 'unverified' : 'unspecified')
                          const hasModelConstraint = Boolean(opt.applies_to_models || opt.applies_to_capabilities)
                          const compatibilityWarning = resolveModelCompatWarning(
                            t,
                            opt.compatibility?.warning,
                            opt.compatibility?.warning_i18n_key
                          )
                          const optionWarning =
                            compatibilityWarning ||
                            (hasModelConstraint ? t('modelCompat.optionMayFailForCustomModel') : '')

                          // Visibility Checks
                          if (opt.applies_to_models) {
                            if (!currentModel) return null
                            if (!isUnverifiedModel && !opt.applies_to_models.includes(currentModel)) return null
                          }
                          if (opt.applies_to_capabilities) {
                            if (!isUnverifiedModel) {
                              const modelInfo = providerSchema.supported_models?.find((m) => m.id === currentModel)
                              const hasCapability = opt.applies_to_capabilities.some((cap) => modelInfo?.supports?.includes(cap))
                              if (!hasCapability) return null
                            }
                          }
                          return (
                            <div key={opt.key} className="space-y-1">
                              <label className="flex items-center gap-1.5 text-xs font-medium text-ide-text">
                                {opt.label || opt.key}
                                {opt.required && <span className="text-ide-error">*</span>}
                                {hasModelConstraint && compatibilityStatus === 'verified' && (
                                  <span className="kait-status-badge kait-status-badge--success">{t('modelCompat.status.verified')}</span>
                                )}
                                {hasModelConstraint && compatibilityStatus === 'unverified' && (
                                  <span className="kait-status-badge kait-status-badge--warning">{t('modelCompat.status.unverified')}</span>
                                )}
                              </label>
                              <ConfigField
                                option={opt}
                                value={config[opt.key]}
                                onChange={handleFieldChange}
                                tools={tools}
                                aiInstances={aiInstances}
                              />
                              {hasModelConstraint && compatibilityStatus === 'unverified' && (
                                <div className="text-2xs kait-status-text--warning">{optionWarning}</div>
                              )}
                            </div>
                          )
                        })}
                      </div>
                      {summaryModelEnabled && (
                        <CompactionSummaryModelField
                          value={summaryBinding}
                          onChange={(next) => handleFieldChange('compaction_summary_llm', next)}
                          providers={providers}
                          mainProvider={String(configProvider || '')}
                          mainModel={currentModel}
                        />
                      )}
                    </div>
                  )}

                  {/* Native Tools */}
                  {providerSchema.native_tools && providerSchema.native_tools.length > 0 && (() => {
                    const hasAnyNativeToolEnabled = providerSchema.native_tools!.some((tool) => {
                      const toolType = tool.type || tool.name || ''
                      const configKey = toolType === 'grounding' ? 'use_google_search' : `use_${toolType}`
                      return (config as any)?.[configKey] ?? false
                    })
                    const isExclusive = providerSchema.tool_categories?.native_tools?.exclusive ?? false

                    return (
                      <div className="space-y-2 pt-2 border-t border-ide-border/50">
                        <div className="flex items-center justify-between">
                          <h5 className="text-xs font-semibold uppercase tracking-wider">{t('nodeConfigModal.llm.nativeCapabilities')}</h5>
                          {isExclusive && (
                            <span className={hasAnyNativeToolEnabled ? 'kait-status-badge kait-status-badge--warning' : 'kait-status-badge kait-status-badge--muted'}>
                              {hasAnyNativeToolEnabled ? t('nodeConfigModal.llm.exclusiveModeActive') : t('nodeConfigModal.llm.exclusiveMode')}
                            </span>
                          )}
                        </div>
                        {isUnverifiedModel && (
                          <div className="text-2xs kait-status-text--warning">
                            {modelVerificationWarning || t('modelCompat.customModelUnverifiedNativeFallback')}
                          </div>
                        )}
                        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                          {providerSchema.native_tools!.map((tool) => {
                            const toolType = tool.type || tool.name || ''
                            const configKey = toolType === 'grounding' ? 'use_google_search' : `use_${toolType}`
                            const isEnabled = (config as any)?.[configKey] ?? false
                            const compatibilityStatus = tool.compatibility?.status || (isUnverifiedModel ? 'unverified' : 'unspecified')
                            const compatibilityWarning = resolveModelCompatWarning(
                              t,
                              tool.compatibility?.warning,
                              tool.compatibility?.warning_i18n_key
                            )
                            const isUnsupported = compatibilityStatus === 'unsupported'
                            const badgeClass =
                              compatibilityStatus === 'verified'
                                ? 'kait-status-badge kait-status-badge--success'
                                : compatibilityStatus === 'unverified'
                                  ? 'kait-status-badge kait-status-badge--warning'
                                  : compatibilityStatus === 'unsupported'
                                    ? 'kait-status-badge kait-status-badge--muted'
                                    : 'kait-status-badge kait-status-badge--muted'
                            const badgeLabel =
                              compatibilityStatus === 'verified'
                                ? t('modelCompat.status.verified')
                                : compatibilityStatus === 'unverified'
                                  ? t('modelCompat.status.unverified')
                                  : compatibilityStatus === 'unsupported'
                                    ? t('modelCompat.status.unsupported')
                                    : t('modelCompat.status.unknown')

                            return (
                              <label key={toolType} className={clsx(
                                'kait-native-tool-card flex items-start gap-3 rounded border p-3 transition-colors',
                                isEnabled && 'kait-native-tool-card--enabled',
                                isUnsupported ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'
                              )}>
                                <input
                                  type="checkbox"
                                  checked={isEnabled}
                                  onChange={(e: ChangeEvent<HTMLInputElement>) => handleFieldChange(configKey, e.target.checked)}
                                  disabled={isUnsupported}
                                  className="mt-0.5 h-4 w-4 rounded border-ide-border bg-ide-bg accent-ide-accent"
                                />
                                <div className="flex min-w-0 flex-1 flex-col gap-1">
                                  <div className="flex flex-wrap items-center gap-2">
                                    <span className="text-xs font-medium text-ide-text">{tool.display_name || toolType}</span>
                                    <span className={badgeClass}>{badgeLabel}</span>
                                  </div>
                                  {tool.description && (
                                    <span className="text-2xs">{tool.description}</span>
                                  )}
                                  {compatibilityStatus === 'unverified' && (
                                    <span className="text-2xs kait-status-text--warning">
                                      {compatibilityWarning || t('modelCompat.nativeToolUnverifiedFallback')}
                                    </span>
                                  )}
                                  {compatibilityStatus === 'unsupported' && (
                                    <span className="text-2xs">
                                      {compatibilityWarning || t('modelCompat.nativeToolUnsupportedFallback')}
                                    </span>
                                  )}
                                </div>
                              </label>
                            )
                          })}
                        </div>
                      </div>
                    )
                  })()}
                </div>
              )}

              {/* Middle: Prompts */}
              <div className="grid grid-cols-1 gap-4">

                {/* System Prompt */}
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between">
                    <label className="text-sm font-medium text-ide-text flex items-center gap-2">
                      <Zap size={16} className="text-yellow-400" />
                      {t('nodeConfigModal.llm.systemPrompt')}
                    </label>
                    <div className="flex items-center gap-2">
                      <span className="text-xs">{t('nodeConfigModal.llm.aiIdentityRules')}</span>
                      <ExpandEditorButton
                        onClick={() => setSystemPromptExpanded(true)}
                        title={t('common.expandEditor')}
                      />
                    </div>
                  </div>
                  <textarea
                    value={(config as any)?.system_prompt || ''}
                    onChange={(e: ChangeEvent<HTMLTextAreaElement>) => handleFieldChange('system_prompt', e.target.value)}
                    rows={3}
                    placeholder={t('nodeConfigModal.llm.systemPromptPlaceholder')}
                    className="input resize-y min-h-[80px]"
                  />
                </div>

                {/* User Prompt */}
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between">
                    <label className="text-sm font-medium text-ide-text flex items-center gap-2">
                      <MessageSquare size={16} className="text-blue-400" />
                      {t('nodeConfigModal.llm.userPromptTemplate')}
                    </label>
                    <div className="flex items-center gap-2">
                      <button onClick={() => setShowExpressionGuide(!showExpressionGuide)} className="text-xs text-ide-accent hover:underline">
                        {t('nodeConfigModal.llm.expressionGuide')}
                      </button>
                      <ExpandEditorButton
                        onClick={() => setUserPromptExpanded(true)}
                        title={t('common.expandEditor')}
                      />
                    </div>
                  </div>
                  <ExpressionTemplateEditor
                    nodeId={nodeId}
                    value={(config as any)?.user_prompt as string}
                    onChange={(nextValue) => handleFieldChange('user_prompt', nextValue)}
                    rows={4}
                    placeholder={t('nodeConfigModal.llm.userPromptPlaceholder')}
                  />
                  <p className="text-[11px]">
                    {t('nodeConfigModal.llm.userPromptAutoApplyPrefix')}
                    {' '}
                    <code className="font-mono text-ide-accent">{DEFAULT_LLM_USER_PROMPT}</code>
                    {' '}
                    {t('nodeConfigModal.llm.userPromptAutoApplySuffix')}
                  </p>
                </div>
              </div>

              {/* Tools Selection - Collapsible */}
              <details className="group border border-ide-border rounded-lg">
                <summary className="flex items-center justify-between p-3 cursor-pointer select-none">
                  <div className="flex items-center gap-2">
                    <Wrench size={16} className="" />
                    <span className="text-sm font-medium text-ide-text">{t('nodeConfigModal.llm.toolBindings')}</span>
                    <span className="text-xs px-2 py-0.5 rounded-full bg-ide-surface">
                      {t('nodeConfigModal.llm.activeCount', { count: selectedToolBindings.length })}
                    </span>
                  </div>
                  <ChevronDown size={14} className="transition-transform group-open:rotate-180" />
                </summary>
                <div className="p-3 pt-0 border-t border-ide-border/50 mt-2">
                  <p className="text-xs mb-2">{t('nodeConfigModal.llm.selectToolsForNode')}</p>
                  <ToolSelector
                    value={selectedToolBindings}
                    onChange={handleToolBindingsChange}
                    availableTools={tools}
                    categoryTree={toolCategoryTree}
                  />
                </div>
              </details>

              {/* Advanced Settings */}
              <details className="group border border-ide-border rounded-lg">
                <summary className="flex items-center justify-between p-3 cursor-pointer select-none">
                  <div className="flex items-center gap-2">
                    <Settings size={16} className="" />
                    <span className="text-sm font-medium text-ide-text">{t('nodeConfigModal.llm.advancedConfiguration')}</span>
                  </div>
                  <ChevronDown size={14} className="transition-transform group-open:rotate-180" />
                </summary>
                <div className="p-3 pt-0 border-t border-ide-border/50 mt-2 space-y-4">

                  {/* Tool Recursion */}
                  <div className="flex items-center justify-between">
                    <div className="space-y-0.5">
                      <label className="text-sm font-medium text-ide-text">{t('nodeConfigModal.llm.toolRecursion')}</label>
                      <p className="text-xs">{t('nodeConfigModal.llm.toolRecursionDescription')}</p>
                    </div>
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={(config as any)?.enable_tool_recursion ?? false}
                        onChange={(e: ChangeEvent<HTMLInputElement>) => handleFieldChange('enable_tool_recursion', e.target.checked)}
                        className="toggle"
                      />
                      {(config as any)?.enable_tool_recursion && (
                        <CommittedIntegerInput
                          key={nodeId}
                          value={(config as any)?.max_iterations ?? 200}
                          emptyCommitValue={0}
                          onCommit={(value) => handleFieldChange('max_iterations', value ?? 0)}
                          className="input w-20 h-8 text-center"
                          min={0}
                        />
                      )}
                    </label>
                  </div>

                  {/* Thinking Budget */}
                  {((config as any)?.provider === 'anthropic' || ((config as any)?.model || '').includes('claude')) && (
                    <div className="space-y-1.5">
                      <label className="text-sm font-medium text-ide-text">{t('nodeConfigModal.llm.thinkingBudget')}</label>
                      <input
                        type="number"
                        value={(config as any)?.thinking_budget_tokens ?? ''}
                        onChange={(e) => handleFieldChange('thinking_budget_tokens', e.target.value ? Number(e.target.value) : undefined)}
                        className="input w-full"
                        placeholder={t('nodeConfigModal.llm.thinkingBudgetPlaceholder')}
                        step={1024}
                      />
                    </div>
                  )}

                  <RawJsonConfigEditor
                    value={(config as Record<string, unknown>) || {}}
                    onApply={(nextValue) => setConfig(nextValue as NodeConfig)}
                    title={t('modelCompat.rawJson.title')}
                    description={t('modelCompat.rawJson.description')}
                    labels={rawJsonLabels}
                    rows={10}
                    className=""
                  />
                </div>
              </details>

            </div>
          )}

          {/* Tool Node dynamic settings */}
          {nodeType === 'tool_node' && (
            <>
              {/* Tool selection */}
              <div className="space-y-1.5">
                <label className="flex items-center gap-2">
                  <span className="text-sm font-medium text-ide-text">{t('nodeConfigModal.toolNode.toolSelection')}</span>
                  <span className="text-xs text-ide-error">*</span>
                </label>
                <select
                  value={(config as any)?.tool_name || ''}
                  onChange={(e: ChangeEvent<HTMLSelectElement>) => handleFieldChange('tool_name', e.target.value)}
                  className="input"
                >
                  <option value="">{t('nodeConfigModal.toolNode.selectTool')}</option>
                  {tools.map((t) => (
                    <option key={t.name} value={t.name}>
                      {t.display_name || t.name}
                    </option>
                  ))}
                </select>
              </div>

              {/* Tool description */}
              {(config as any)?.tool_name && toolManifest && (
                <div className="p-3 bg-ide-panel rounded-lg border border-ide-border">
                  <div className="flex items-center gap-2 mb-2">
                    <div className="w-7 h-7 rounded-md text-ide-text flex items-center justify-center shrink-0">
                      {renderToolManifestIcon(toolManifest.icon_url)}
                    </div>
                    <span className="text-sm font-medium text-ide-text">{toolManifest.display_name || toolManifest.name}</span>
                  </div>
                  {toolManifest.description && (
                    <p className="text-xs">{toolManifest.description}</p>
                  )}
                </div>
              )}

              {/* Dynamic tool input fields */}
              {(config as any)?.tool_name && loadingManifest && (
                <div className="flex items-center gap-2 text-sm text-ide-muted">
                  <Loader2 size={14} className="animate-spin" />
                  {t('nodeConfigModal.toolNode.loadingToolSchema')}
                </div>
              )}

              {(config as any)?.tool_name && toolManifest?.inputs?.properties && (
                <div className="space-y-3">
                  <div className="text-sm font-medium text-ide-text border-b border-ide-border pb-2">
                    {t('nodeConfigModal.toolNode.toolInputs')}
                  </div>
                  {Object.entries(toolManifest.inputs.properties).map(([key, schema]) => {
                    const isRequired = toolManifest.inputs?.required?.includes(key)
                    return (
                      <div key={key} className="space-y-1.5">
                        <label className="flex items-center gap-2">
                          <span className="text-sm font-medium text-ide-text">{key}</span>
                          {isRequired && <span className="text-xs text-ide-error">*</span>}
                        </label>
                        {schema.description && (
                          <p className="text-xs">{schema.description}</p>
                        )}
                        {schema.type === 'boolean' ? (
                          <label className="flex items-center gap-2 cursor-pointer">
                            <input
                              type="checkbox"
                              checked={(config[key] as boolean) ?? (schema.default as boolean) ?? false}
                              onChange={(e: ChangeEvent<HTMLInputElement>) => handleFieldChange(key, e.target.checked)}
                              className="w-4 h-4 rounded border-ide-border accent-ide-accent"
                            />
                            <span className="text-sm">
                              {config[key] ? t('nodeConfigModal.common.enabled') : t('nodeConfigModal.common.disabled')}
                            </span>
                          </label>
                        ) : schema.enum ? (
                          <select
                            value={(config[key] as string) ?? (schema.default as string) ?? ''}
                            onChange={(e: ChangeEvent<HTMLSelectElement>) => handleFieldChange(key, e.target.value)}
                            className="input"
                          >
                            <option value="">{t('nodeConfigModal.common.select')}</option>
                            {schema.enum.map((opt) => (
                              <option key={opt} value={opt}>{opt}</option>
                            ))}
                          </select>
                        ) : schema.type === 'integer' || schema.type === 'number' ? (
                          <input
                            type="number"
                            value={(config[key] as number) ?? (schema.default as number) ?? ''}
                            onChange={(e: ChangeEvent<HTMLInputElement>) => handleFieldChange(key, e.target.value === '' ? undefined : Number(e.target.value))}
                            placeholder={schema.default !== undefined ? String(schema.default) : ''}
                            className="input"
                          />
                        ) : schema.type === 'array' ? (
                          <textarea
                            value={Array.isArray(config[key]) ? (config[key] as string[]).join('\n') : ((config[key] as string) || '')}
                            onChange={(e: ChangeEvent<HTMLTextAreaElement>) => {
                              const lines = e.target.value.split('\n').filter(l => l.trim())
                              handleFieldChange(key, lines.length > 0 ? lines : undefined)
                            }}
                            rows={3}
                            placeholder={t('nodeConfigModal.toolNode.arrayPlaceholder')}
                            className="input font-mono text-sm"
                          />
                        ) : (
                          <input
                            type="text"
                            value={(config[key] as string) ?? ''}
                            onChange={(e: ChangeEvent<HTMLInputElement>) => handleFieldChange(key, e.target.value)}
                            placeholder={schema.default !== undefined ? String(schema.default) : `${schema.type}`}
                            className="input font-mono text-sm"
                          />
                        )}
                      </div>
                    )
                  })}
                </div>
              )}

              {/* Fallback: JSON editor when tool schema is unavailable */}
              {(config as any)?.tool_name && !loadingManifest && !toolManifest?.inputs?.properties && (
                <div className="space-y-1.5">
                  <label className="text-sm font-medium text-ide-text">{t('nodeConfigModal.toolNode.configJson')}</label>
                  <p className="text-xs">{t('nodeConfigModal.toolNode.toolSchemaNotFound')}</p>
                  <textarea
                    value={(() => {
                      const { tool_name: _toolName, ...rest } = config
                      return JSON.stringify(rest, null, 2)
                    })()}
                    onChange={(e: ChangeEvent<HTMLTextAreaElement>) => {
                      try {
                        const parsed = JSON.parse(e.target.value) as Record<string, unknown>
                        setConfig((prev) => ({ tool_name: prev.tool_name, ...parsed }))
                      } catch {
                        // Invalid JSON, ignore
                      }
                    }}
                    rows={6}
                    className="input font-mono text-sm"
                  />
                </div>
              )}
            </>
          )}

          {/* Other nodes (script, hitl, merge, api, subgraph) - static settings */}
          {nodeType !== 'llm_node' && nodeType !== 'tool_node' && (
            localizedManifest.config_options
              ?.filter(isOptionVisible)
              .map((option) => (
                <div key={option.key} className="space-y-1.5">
                  <label className="flex items-center gap-2">
                    <span className="text-sm font-medium text-ide-text">
                      {option.label}
                    </span>
                    {option.required && (
                      <span className="text-xs text-ide-error">*</span>
                    )}
                  </label>
                  {option.description && (
                    <p className="text-xs">
                      {option.description}
                    </p>
                  )}
                  <ConfigField
                    option={option}
                    value={config[option.key]}
                    onChange={handleFieldChange}
                    tools={tools}
                    aiInstances={aiInstances}
                  />
                </div>
              ))
          )}

          {/* Expression Guide */}
          {localizedManifest.expression_guide && (
            <div className="border border-ide-border rounded-lg overflow-hidden">
              <button
                onClick={() => setShowExpressionGuide(!showExpressionGuide)}
                className="w-full flex items-center justify-between p-3 hover:bg-ide-hover transition-colors"
              >
                <div className="flex items-center gap-2">
                  <Info size={14} className="text-ide-accent" />
                  <span className="text-sm font-medium text-ide-text">
                    {localizedManifest.expression_guide.title}
                  </span>
                </div>
                {showExpressionGuide ? (
                  <ChevronDown size={14} className="" />
                ) : (
                  <ChevronRight size={14} className="" />
                )}
              </button>
              {showExpressionGuide && (
                <div className="p-3 pt-0 space-y-2">
                  {expressionGuideExpressions.map((expr, idx) => (
                    <div
                      key={idx}
                      className="flex items-start gap-2 text-xs"
                    >
                      <code className="px-1.5 py-0.5 rounded bg-ide-bg font-mono text-ide-accent">
                        {expr.pattern}
                      </code>
                      <span className="">
                        {expr.description}
                      </span>
                    </div>
                  ))}
                  {expressionGuideExpressions.length === 0 && (
                    <p className="text-xs">{t('nodeConfigModal.common.noExpressionExamples')}</p>
                  )}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="panel-footer flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <button onClick={onClose} className="btn-ghost w-full sm:w-auto">
            {t('common.cancel')}
          </button>
          <button onClick={handleSave} className="btn-primary w-full sm:w-auto" title={`${t('common.save')} (${saveShortcutLabel})`}>
            {t('common.save')}
          </button>
        </div>
      </div>

      <ExpandedEditorModal
        open={systemPromptExpanded}
        onClose={() => setSystemPromptExpanded(false)}
        title={t('nodeConfigModal.llm.systemPrompt')}
        subtitle={t('nodeConfigModal.llm.aiIdentityRules')}
        closeLabel={t('common.close')}
      >
        <textarea
          value={(config as any)?.system_prompt || ''}
          onChange={(e: ChangeEvent<HTMLTextAreaElement>) => handleFieldChange('system_prompt', e.target.value)}
          placeholder={t('nodeConfigModal.llm.systemPromptPlaceholder')}
          rows={18}
          className="input h-full min-h-[420px] resize-none font-mono text-sm leading-relaxed"
        />
      </ExpandedEditorModal>

      <ExpandedEditorModal
        open={userPromptExpanded}
        onClose={() => setUserPromptExpanded(false)}
        title={t('nodeConfigModal.llm.userPromptTemplate')}
        subtitle={t('nodeConfigModal.llm.expressionGuide')}
        closeLabel={t('common.close')}
      >
        <ExpressionTemplateEditor
          nodeId={nodeId}
          value={(config as any)?.user_prompt as string}
          onChange={(nextValue) => handleFieldChange('user_prompt', nextValue)}
          rows={14}
          placeholder={t('nodeConfigModal.llm.userPromptPlaceholder')}
          className="h-full"
        />
      </ExpandedEditorModal>
    </div>
  )

  if (typeof document === 'undefined' || !document.body) {
    return modalContent
  }

  return createPortal(modalContent, document.body)
}

export default NodeConfigModal
