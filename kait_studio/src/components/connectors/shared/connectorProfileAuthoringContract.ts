import {
  NATIVE_POLICY_VALUES,
  getNativePolicyConfigSpecByConnectorId,
  humanizeNativePolicyToken,
  type NativePolicyConfigSpec,
} from './nativePolicyConfigContract'
import { getConnectorProfileAdapter } from './connectorProfileRegistry'
import {
  AI_NETWORK_ACTION_KEYS,
  AI_NETWORK_CONFIG_FIELDS,
  AI_NETWORK_POLICY_KEY_ACTIONS,
  DEFAULT_AI_NETWORK_DANGEROUS_ACTIONS,
  describeAINetworkFieldScope,
  type AINetworkFieldSpec,
} from './aiNetworkConfigContract'

export type ConnectorProfileFieldKind = 'boolean' | 'integer' | 'string' | 'enum' | 'stringList' | 'policy'

export interface ConnectorProfileFieldOption {
  value: string
  label: string
}

export type ConnectorProfileFieldOptionSource = 'generate_binding_sets' | 'world_binding_sets'

export interface ConnectorProfileFieldDescriptor {
  id: string
  path: readonly string[]
  label: string
  description: string
  kind: ConnectorProfileFieldKind
  options?: readonly ConnectorProfileFieldOption[]
  optionSource?: ConnectorProfileFieldOptionSource
  min?: number
  max?: number
  nullable?: boolean
  /**
   * Set only for a list where an authored empty value means "nothing allowed"
   * (NativePolicyFieldSpec.emptyListMeansNone). The editor shows it while the
   * authored list is empty, because turning every chip off blocks the field.
   */
  emptyListWarning?: string
  fallbackValue: unknown
}

export interface ConnectorProfileDomainAuthoringSpec {
  domain: string
  title: string
  description: string
  fields: readonly ConnectorProfileFieldDescriptor[]
  managedElsewherePaths?: readonly string[]
  /**
   * Leaves that are still parsed for stored-value compatibility but have no
   * runtime effect. Hidden from authoring; a stored value is shown read-only
   * with a clear action so it can be removed.
   */
  deprecatedPaths?: readonly ConnectorProfileDeprecatedPath[]
  globalOwnerNotice?: string
}

export interface ConnectorProfileDeprecatedPath {
  path: string
  label: string
  note: string
}

export interface ConnectorProfileAuthoringSpec {
  connectorId: string
  title: string
  domains: readonly ConnectorProfileDomainAuthoringSpec[]
}

const policyOptions: readonly ConnectorProfileFieldOption[] = NATIVE_POLICY_VALUES.map((value) => ({
  value,
  label: humanizeNativePolicyToken(value),
}))

const options = (...values: string[]): ConnectorProfileFieldOption[] => values.map((value) => ({
  value,
  label: humanizeNativePolicyToken(value),
}))

const field = (
  path: readonly string[],
  label: string,
  description: string,
  kind: ConnectorProfileFieldKind,
  fallbackValue: unknown,
  extra: Omit<ConnectorProfileFieldDescriptor, 'id' | 'path' | 'label' | 'description' | 'kind' | 'fallbackValue'> = {},
): ConnectorProfileFieldDescriptor => ({
  id: path.join('.'),
  path,
  label,
  description,
  kind,
  fallbackValue,
  ...extra,
})

const actionPolicyFields = (
  actions: readonly string[],
  defaults: Record<string, string>,
  prefix: readonly string[] = ['dangerous_actions'],
): ConnectorProfileFieldDescriptor[] => actions.map((action) => field(
  [...prefix, action],
  humanizeNativePolicyToken(action),
  `Action policy for ${action}. Lower scopes may make policy stricter but cannot relax a parent restriction.`,
  'policy',
  defaults[action] || 'allow',
  { options: policyOptions },
))

function sharedNativeSpec(spec: NativePolicyConfigSpec): ConnectorProfileAuthoringSpec {
  const featureFields = spec.fields.map((item) => field(
    [item.key],
    item.label,
    item.description,
    item.kind === 'stringList' ? 'stringList' : item.kind,
    item.defaultValue,
    {
      min: item.min,
      max: item.max,
      options: item.allowedValues ? options(...item.allowedValues) : undefined,
      emptyListWarning: item.emptyListMeansNone ? item.emptyListWarning : undefined,
    },
  ))
  return {
    connectorId: spec.connectorId,
    title: spec.title,
    domains: [{
      domain: spec.domain,
      title: spec.title,
      description: spec.description,
      fields: [
        field(['enabled'], 'Enabled', 'Master availability for this connector policy at the selected use-site.', 'boolean', true),
        ...actionPolicyFields(Object.keys(spec.defaultDangerousActions), spec.defaultDangerousActions),
        ...featureFields,
      ],
    }],
  }
}

function bindingSetSelectionSpec(
  connectorId: 'native-generate' | 'native-world',
  label: string,
  description: string,
  optionSource: ConnectorProfileFieldOptionSource,
  globalOwnerNotice: string,
): ConnectorProfileAuthoringSpec {
  const nativeSpec = getNativePolicyConfigSpecByConnectorId(connectorId)
  if (!nativeSpec) throw new Error(`Missing native policy authoring spec for ${connectorId}`)
  const base = sharedNativeSpec(nativeSpec)
  return {
    ...base,
    domains: base.domains.map((domain) => ({
      ...domain,
      globalOwnerNotice,
      fields: [
        domain.fields[0],
        field(
          ['preferred_binding_set'],
          label,
          description,
          'enum',
          '',
          { optionSource },
        ),
        ...domain.fields.slice(1),
      ],
    })),
  }
}

const GENERATE_SPEC = bindingSetSelectionSpec(
  'native-generate',
  'Preferred binding set',
  'Select the user-owned Generate binding asset for this exact AI × Processor/node use-site. Explicit tool-call binding configuration still wins.',
  'generate_binding_sets',
  'Binding-set slots, engines, options, credential references, and task state remain user-global Generate assets. Manage them from the global Generate connector; this use-site stores only the preferred asset name.',
)

const WORLD_SPEC = bindingSetSelectionSpec(
  'native-world',
  'Preferred binding set',
  'Select the user-owned World routing asset for this exact AI × Processor/node use-site. An explicit tool-call binding set still wins.',
  'world_binding_sets',
  'Binding-set route selections, credentials/readiness, and World workbench operations remain user-global. Manage them from the global World connector; this use-site stores only the preferred asset name.',
)

const FILESYSTEM_SPEC: ConnectorProfileAuthoringSpec = {
  connectorId: 'native-fs',
  title: 'File System policy',
  domains: [{
    domain: 'filesystem',
    title: 'File System',
    description: 'Path boundaries, read/write posture, action policy, and default result cap.',
    fields: [
      field(['allowed_paths'], 'Allowed paths', 'Recursive filesystem roots allowed at this use-site.', 'stringList', []),
      field(['read_only'], 'Read only', 'Deny write and mutation operations.', 'boolean', false),
      field(['unrestricted'], 'Unrestricted paths', 'Disable path boundaries. A restrictive parent setting cannot be relaxed here.', 'boolean', false),
      ...actionPolicyFields(['delete', 'rmtree', 'overwrite'], { delete: 'ask', rmtree: 'ask', overwrite: 'allow' }),
      field(['max_output_chars'], 'Max output characters', 'Default public-result cap when a tool call does not provide its own cap. Empty means an authored null/no connector cap.', 'integer', null, { min: 1024, max: 2_000_000, nullable: true }),
    ],
  }],
}

const TERMINAL_SPEC: ConnectorProfileAuthoringSpec = {
  connectorId: 'native-terminal',
  title: 'Terminal & Shell policy',
  domains: [
    {
      domain: 'terminal',
      title: 'Terminal',
      description: 'Persistent PTY/TTY session policy for this exact AI use-site.',
      fields: [
        field(['enabled'], 'Enabled', 'Enable persistent terminal sessions.', 'boolean', true),
        field(['max_terminals'], 'Max terminals', 'Maximum concurrent terminal sessions.', 'integer', 5, { min: 1, max: 10 }),
        field(['allowed_shell_modes'], 'Allowed shell modes', 'Allowed standard terminal shell modes.', 'stringList', [], { options: options('auto', 'powershell', 'command_prompt', 'git_bash', 'wsl', 'posix') }),
        field(['allowed_shells'], 'Allowed shell executables', 'Optional executable allow-list.', 'stringList', []),
        field(['allowed_working_directories'], 'Allowed working directories', 'Allowed starting directories for terminal sessions.', 'stringList', []),
        ...actionPolicyFields(['spawn', 'send_command', 'export_buffer', 'close'], { spawn: 'allow', send_command: 'allow', export_buffer: 'ask', close: 'allow' }),
        field(['default_shell_mode'], 'Default shell mode', 'Default standard shell mode.', 'enum', 'auto', { options: options('auto', 'powershell', 'command_prompt', 'git_bash', 'wsl', 'posix') }),
        field(['default_shell'], 'Default shell', 'Optional shell executable or command; empty keeps auto-detection.', 'string', ''),
        field(['sandbox_root'], 'Sandbox root', 'Optional default sandbox working directory.', 'string', ''),
        field(['terminal_ttl_seconds'], 'Terminal TTL', 'Terminal session timeout in seconds.', 'integer', 3600, { min: 60, max: 86400 }),
        field(['ansi_mode'], 'ANSI mode', 'Default terminal output projection mode.', 'enum', 'interpreted', { options: options('raw', 'interpreted', 'plain_text', 'semantic') }),
      ],
    },
    {
      domain: 'shell',
      title: 'Shell',
      description: 'One-shot command execution and subprocess sandbox policy.',
      fields: [
        field(['enabled'], 'Enabled', 'Enable shell command execution.', 'boolean', true),
        field(['allowed_working_directories'], 'Allowed working directories', 'Allowed working directories for shell commands.', 'stringList', []),
        ...actionPolicyFields(['run', 'run_and_wait', 'status', 'logs', 'input', 'kill'], { run: 'allow', run_and_wait: 'allow', status: 'allow', logs: 'allow', input: 'allow', kill: 'allow' }),
        field(['default_profile'], 'Default profile', 'Default shell execution profile.', 'enum', 'auto', { options: options('auto', 'win_utf8', 'win_cmd', 'win_powershell', 'posix') }),
        field(['default_encoding'], 'Default encoding', 'Default output encoding.', 'enum', 'auto', { options: options('auto', 'utf-8', 'cp949') }),
        field(['semantic_validation_mode'], 'Semantic validation', 'Shell semantic preflight mode. Lower scopes cannot weaken a stricter parent.', 'enum', 'enforce', { options: options('enforce', 'warn', 'off') }),
        field(['sandbox', 'enabled'], 'Process sandbox', 'Require subprocess sandboxing when available.', 'boolean', false),
        field(['sandbox', 'backend'], 'Sandbox backend', 'Requested sandbox backend.', 'string', 'auto'),
        field(['sandbox', 'require_supported_backend'], 'Require supported backend', 'Fail closed if the requested sandbox backend is unavailable.', 'boolean', true),
        field(['sandbox', 'fallback_policy'], 'Sandbox fallback', 'Fallback behavior when sandboxing is unavailable.', 'enum', 'deny', { options: options('deny', 'allow_unsandboxed') }),
        field(['sandbox', 'read_deny_paths'], 'Read deny paths', 'Paths denied for sandboxed reads.', 'stringList', []),
        field(['sandbox', 'write_allow_paths'], 'Write allow paths', 'Paths allowed for sandboxed writes.', 'stringList', []),
        field(['sandbox', 'network_mode'], 'Network mode', 'Sandbox network posture.', 'enum', 'inherit', { options: options('inherit', 'deny_all') }),
      ],
    },
  ],
}

const AI_MANAGER_ACTIONS = ['catalog', 'plan', 'apply', 'inspect', 'test', 'handshake', 'provision', 'verify', 'ai_profile_read', 'ai_profile_update', 'agent_create', 'ai_create'] as const
const AI_MANAGER_PROFILE_FIELDS = ['name', 'description', 'purpose', 'category', 'profile_image_url'] as const
const AI_MANAGER_SPEC: ConnectorProfileAuthoringSpec = {
  connectorId: 'native-ai-manager',
  title: 'AI Manager policy',
  domains: [{
    domain: 'ai_manager',
    title: 'AI Manager',
    description: 'Self-profile and AI/agent creation policy. Session, Corpus, and Tool Manager remain separate owners.',
    fields: [
      field(['enabled'], 'Enabled', 'Enable AI Manager actions.', 'boolean', true),
      ...actionPolicyFields(AI_MANAGER_ACTIONS, { catalog: 'allow', plan: 'allow', apply: 'ask', inspect: 'allow', test: 'ask', handshake: 'allow', provision: 'ask', verify: 'ask', ai_profile_read: 'allow', ai_profile_update: 'allow', agent_create: 'allow', ai_create: 'allow' }),
      field(['profile', 'enabled'], 'Profile editing enabled', 'Enable profile read/update behavior.', 'boolean', true),
      field(['profile', 'target_scope'], 'Profile target scope', 'Limit targets to the current AI or another AI owned by the same authenticated user.', 'enum', 'self', { options: options('self', 'user_owned') }),
      field(['profile', 'allowed_fields'], 'Allowed profile fields', 'Profile fields that may be read or updated.', 'stringList', [...AI_MANAGER_PROFILE_FIELDS], { options: options(...AI_MANAGER_PROFILE_FIELDS) }),
      ...actionPolicyFields(AI_MANAGER_PROFILE_FIELDS, Object.fromEntries(AI_MANAGER_PROFILE_FIELDS.map((name) => [name, 'allow'])), ['profile', 'field_policies']),
      field(['creation', 'enabled'], 'Creation enabled', 'Enable AI creation features.', 'boolean', true),
      field(['creation', 'agent_create_enabled'], 'Agent creation enabled', 'Allow runnable agent creation from the active Processor template.', 'boolean', true),
      field(['creation', 'ai_create_enabled'], 'AI shell creation enabled', 'Allow basic AI shell creation.', 'boolean', true),
      field(['creation', 'allowed_category_prefixes'], 'Allowed category prefixes', 'Optional category prefixes for created AIs.', 'stringList', []),
      field(['creation', 'allow_active_processor_template'], 'Allow active Processor template', 'Allow agent creation to clone the caller Processor template.', 'boolean', true),
    ],
  }],
}

/**
 * Maps a registry field kind to the profile editor control. Exhaustive on
 * purpose: the editor has no tri-state (inherit/true/false or inherit/value)
 * control, so an optional bool/enum leaf must stay runtime-managed
 * (profileAuthorable: false) instead of silently rendering as a list input.
 */
export function aiNetworkProfileFieldKind(spec: AINetworkFieldSpec): ConnectorProfileFieldKind {
  switch (spec.kind) {
    case 'bool':
      return 'boolean'
    case 'int':
      return 'integer'
    case 'enum':
      return 'enum'
    case 'enumList':
    case 'stringList':
      return 'stringList'
    case 'optionalBool':
    case 'optionalEnum':
      throw new Error(
        `AI Network field ${spec.id} has kind ${spec.kind}, which the profile editor cannot author; mark it profileAuthorable: false.`,
      )
    default: {
      const unhandled: never = spec.kind
      throw new Error(`AI Network field ${spec.id} has an unknown kind ${String(unhandled)}.`)
    }
  }
}

export const aiNetworkProfileField = (spec: AINetworkFieldSpec): ConnectorProfileFieldDescriptor => {
  const kind = aiNetworkProfileFieldKind(spec)
  return field(
    spec.path,
    spec.label,
    `${spec.description} ${describeAINetworkFieldScope(spec)}`,
    kind,
    Array.isArray(spec.defaultValue) ? [...spec.defaultValue] : spec.defaultValue,
    {
      min: spec.min,
      max: spec.max,
      options: spec.options ? options(...spec.options) : undefined,
    },
  )
}

// Built from the single AI_NETWORK_CONFIG field registry (aiNetworkConfigContract.ts):
// force_* leaves are runtime-managed elsewhere, deprecated leaves are hidden.
const AI_NETWORK_SPEC: ConnectorProfileAuthoringSpec = {
  connectorId: 'native-ai-network',
  title: 'AI Network policy',
  domains: [{
    domain: 'ai_network',
    title: 'AI Network',
    description: 'Discovery, delegation, result fetch, attachment caps, and delegation-tree limits for this AI use-site.',
    managedElsewherePaths: AI_NETWORK_CONFIG_FIELDS
      .filter((spec) => !spec.profileAuthorable && !spec.deprecated)
      .map((spec) => spec.id),
    deprecatedPaths: AI_NETWORK_CONFIG_FIELDS
      .filter((spec) => spec.deprecated)
      .map((spec) => ({ path: spec.id, label: spec.label, note: spec.description })),
    fields: [
      field(['enabled'], 'Enabled', 'Enable AI Network actions.', 'boolean', true),
      ...AI_NETWORK_ACTION_KEYS.map((action) => field(
        ['dangerous_actions', action],
        humanizeNativePolicyToken(action),
        `Action policy for ${action}; it decides ai_network ${AI_NETWORK_POLICY_KEY_ACTIONS[action].join(', ')} and the compat ${action} tool. Lower scopes may make policy stricter but cannot relax a parent restriction.`,
        'policy',
        DEFAULT_AI_NETWORK_DANGEROUS_ACTIONS[action],
        { options: policyOptions },
      )),
      ...AI_NETWORK_CONFIG_FIELDS
        .filter((spec) => spec.profileAuthorable && !spec.deprecated)
        .map(aiNetworkProfileField),
    ],
  }],
}

const TOOL_MANAGER_ACTIONS = ['list', 'categories', 'tree', 'info', 'bind', 'unbind', 'delete', 'check_env', 'env_keys', 'processor_tools'] as const
const TOOL_MANAGER_SPEC: ConnectorProfileAuthoringSpec = {
  connectorId: 'native-tool-manager',
  title: 'Tool Manager policy',
  domains: [{
    domain: 'tool_manager',
    title: 'Tool Manager',
    description: 'Discovery, Processor binding, environment readiness, and deletion policy.',
    managedElsewherePaths: ['env.force_runtime_auth_probe'],
    fields: [
      field(['enabled'], 'Enabled', 'Enable Tool Manager actions.', 'boolean', true),
      ...actionPolicyFields(TOOL_MANAGER_ACTIONS, Object.fromEntries(TOOL_MANAGER_ACTIONS.map((action) => [action, 'allow']))),
      field(['discovery', 'enabled'], 'Discovery enabled', 'Enable list/category/tree/info discovery.', 'boolean', true),
      field(['discovery', 'allowed_scopes'], 'Allowed discovery scopes', 'Allowed tool registry scopes.', 'stringList', ['all', 'system', 'user'], { options: options('all', 'system', 'user') }),
      field(['discovery', 'default_scope'], 'Default discovery scope', 'Default registry scope.', 'enum', 'all', { options: options('all', 'system', 'user') }),
      field(['discovery', 'allowed_category_prefixes'], 'Allowed category prefixes', 'Optional tool category prefixes.', 'stringList', []),
      field(['discovery', 'max_list_limit'], 'Max list limit', 'Maximum tools returned by list.', 'integer', 200, { min: 1, max: 200 }),
      field(['discovery', 'max_categories_limit'], 'Max category limit', 'Maximum categories returned.', 'integer', 200, { min: 1, max: 200 }),
      field(['discovery', 'allow_include_definition'], 'Allow definitions', 'Allow tool definition projection.', 'boolean', true),
      field(['discovery', 'allow_include_implementation'], 'Allow implementation details', 'Allow tool implementation projection.', 'boolean', true),
      field(['binding', 'enabled'], 'Binding enabled', 'Enable Processor tool binding mutations.', 'boolean', true),
      field(['binding', 'allow_bind'], 'Allow bind', 'Allow tools to be bound to Processors.', 'boolean', true),
      field(['binding', 'allow_unbind'], 'Allow unbind', 'Allow tools to be unbound from Processors.', 'boolean', true),
      field(['binding', 'max_batch_targets'], 'Max batch targets', 'Maximum Processor/tool targets per batch.', 'integer', 50, { min: 1, max: 50 }),
      field(['binding', 'allowed_tool_category_prefixes'], 'Allowed tool category prefixes', 'Optional category prefixes for binding.', 'stringList', []),
      field(['binding', 'allowed_processor_ids'], 'Allowed Processor IDs', 'Optional explicit Processor allow-list.', 'stringList', []),
      field(['env', 'enabled'], 'Environment features enabled', 'Enable environment readiness surfaces.', 'boolean', true),
      field(['env', 'check_env_enabled'], 'Environment checks enabled', 'Allow environment readiness checks.', 'boolean', true),
      field(['env', 'env_keys_enabled'], 'Environment key surface enabled', 'Allow environment key requirement projection.', 'boolean', true),
      field(['env', 'reveal_env_key_names'], 'Reveal environment key names', 'Allow required environment key names to be shown.', 'boolean', true),
      field(['env', 'allowed_env_categories'], 'Allowed environment categories', 'Optional environment category allow-list.', 'stringList', []),
      field(['env', 'default_runtime_auth_probe'], 'Default runtime auth probe', 'Default provider auth probe mode.', 'enum', 'auto', { options: options('auto', 'enabled', 'disabled') }),
      field(['env', 'readiness_filter'], 'Readiness filter', 'Tool readiness filtering mode.', 'enum', 'off', { options: options('off', 'annotate', 'hide_unusable', 'require_usable') }),
      field(['env', 'readiness_filter_actions'], 'Readiness filter actions', 'Actions where readiness filtering applies.', 'stringList', ['list', 'tree'], { options: options(...TOOL_MANAGER_ACTIONS) }),
      field(['delete', 'enabled'], 'Deletion feature enabled', 'Enable user-tool deletion feature.', 'boolean', true),
      field(['delete', 'allow_delete'], 'Allow deletion', 'Allow user-tool deletion.', 'boolean', true),
    ],
  }],
}

const SPECIAL_SPECS: Record<string, ConnectorProfileAuthoringSpec> = {
  [GENERATE_SPEC.connectorId]: GENERATE_SPEC,
  [WORLD_SPEC.connectorId]: WORLD_SPEC,
  [FILESYSTEM_SPEC.connectorId]: FILESYSTEM_SPEC,
  [TERMINAL_SPEC.connectorId]: TERMINAL_SPEC,
  [AI_MANAGER_SPEC.connectorId]: AI_MANAGER_SPEC,
  [AI_NETWORK_SPEC.connectorId]: AI_NETWORK_SPEC,
  [TOOL_MANAGER_SPEC.connectorId]: TOOL_MANAGER_SPEC,
}

export function getConnectorProfileAuthoringSpec(connectorId: string): ConnectorProfileAuthoringSpec | null {
  const normalized = connectorId.trim()
  if (!getConnectorProfileAdapter(normalized)) return null
  const special = SPECIAL_SPECS[normalized]
  if (special) return special
  const nativeSpec = getNativePolicyConfigSpecByConnectorId(normalized)
  return nativeSpec ? sharedNativeSpec(nativeSpec) : null
}

export function resolveConnectorIdForProfileAuthoring(connector: unknown): string {
  if (!connector || typeof connector !== 'object' || Array.isArray(connector)) return ''
  const source = connector as Record<string, unknown>
  const metadata = source.metadata && typeof source.metadata === 'object' && !Array.isArray(source.metadata)
    ? source.metadata as Record<string, unknown>
    : {}
  const identities = [source.connector_id, source.id, metadata.connector_id]
    .filter((value): value is string => typeof value === 'string')
    .map((value) => value.trim())
    .filter(Boolean)
  const uniqueIdentities = new Set(identities)
  return uniqueIdentities.size === 1 ? identities[0] : ''
}
