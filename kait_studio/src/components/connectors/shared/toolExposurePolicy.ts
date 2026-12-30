export type ToolExposureMode = 'expanded' | 'folded'
export type ToolExposureOverride = 'inherit' | ToolExposureMode
export type ToolExposureBindingDefault = 'native' | 'external'
export type ConnectorToolExposureState = 'all-expanded' | 'all-folded' | 'mixed'

export interface ToolExposurePolicy {
  schema_version: 1
  connector_defaults: Record<string, ToolExposureMode>
  tool_overrides: Record<string, ToolExposureOverride>
  binding_defaults: Record<ToolExposureBindingDefault, ToolExposureMode>

  compatibility_expanded_tools: string[]
  policy_revision?: string
  [key: string]: unknown
}

export type PortableToolExposurePolicy = Pick<ToolExposurePolicy,
  'schema_version' | 'connector_defaults' | 'tool_overrides' | 'binding_defaults' | 'compatibility_expanded_tools'>

export function copyPortableToolExposurePolicy(value: unknown, allowedTools: readonly string[]): PortableToolExposurePolicy {
  const policy = normalizeToolExposurePolicy(value)
  const selected = new Set(allowedTools)
  return {
    schema_version: 1,
    binding_defaults: policy.binding_defaults,
    connector_defaults: policy.connector_defaults,
    tool_overrides: Object.fromEntries(Object.entries(policy.tool_overrides).filter(([tool]) => selected.has(tool))),
    compatibility_expanded_tools: policy.compatibility_expanded_tools.filter(tool => selected.has(tool)).sort(),
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function readMode(value: unknown): ToolExposureMode | null {
  return value === 'expanded' || value === 'folded' ? value : null
}

function readOverride(value: unknown): ToolExposureOverride | null {
  return value === 'inherit' || value === 'expanded' || value === 'folded' ? value : null
}

function readModeMap(value: unknown): Record<string, ToolExposureMode> {
  if (!isRecord(value)) return {}
  return Object.fromEntries(
    Object.entries(value)
      .map(([key, entry]) => [key.trim(), readMode(entry)] as const)
      .filter((entry): entry is readonly [string, ToolExposureMode] => Boolean(entry[0] && entry[1])),
  )
}

function readOverrideMap(value: unknown): Record<string, ToolExposureOverride> {
  if (!isRecord(value)) return {}
  return Object.fromEntries(
    Object.entries(value)
      .map(([key, entry]) => [key.trim(), readOverride(entry)] as const)
      .filter((entry): entry is readonly [string, ToolExposureOverride] => Boolean(entry[0] && entry[1])),
  )
}


function readToolNameList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return Array.from(new Set(
    value
      .map((entry) => (typeof entry === 'string' ? entry.trim() : ''))
      .filter(Boolean),
  ))
}

export function createDefaultToolExposurePolicy(
  compatibilityExpandedTools: readonly string[] = [],
): ToolExposurePolicy {
  return {
    schema_version: 1,
    connector_defaults: {},
    tool_overrides: {},
    binding_defaults: {
      native: 'expanded',
      external: 'folded',
    },
    compatibility_expanded_tools: readToolNameList(compatibilityExpandedTools),
  }
}

/**
 * Frontend projection of processor.config.tool_exposure_policy.
 * Unknown top-level fields are preserved so Studio does not erase a newer
 * backend revision while patching the fields it understands.
 */
export function normalizeToolExposurePolicy(
  value: unknown,
  options: { compatibilityExpandedTools?: readonly string[] } = {},
): ToolExposurePolicy {
  const source = isRecord(value) ? value : {}
  const bindingDefaults = isRecord(source.binding_defaults) ? source.binding_defaults : {}
  const policyRevision = typeof source.policy_revision === 'string'
    ? source.policy_revision
    : undefined

  return {
    ...source,
    schema_version: 1,
    connector_defaults: readModeMap(source.connector_defaults),
    tool_overrides: readOverrideMap(source.tool_overrides),
    binding_defaults: {
      native: readMode(bindingDefaults.native) || 'expanded',
      external: readMode(bindingDefaults.external) || 'folded',
    },

    compatibility_expanded_tools: isRecord(value)
      ? readToolNameList(source.compatibility_expanded_tools)
      : readToolNameList(options.compatibilityExpandedTools),
    ...(policyRevision === undefined ? {} : { policy_revision: policyRevision }),
  }
}

export function getToolExposureOverride(
  policy: ToolExposurePolicy,
  toolName: string,
): ToolExposureOverride {
  return readOverride(policy.tool_overrides[toolName]) || 'inherit'
}

export function resolveEffectiveToolExposure(
  policy: ToolExposurePolicy,
  input: {
    connectorKey: string
    toolName: string
    bindingDefault: ToolExposureBindingDefault
    isBound: boolean
  },
): ToolExposureMode {
  const override = getToolExposureOverride(policy, input.toolName)
  if (override === 'expanded' || override === 'folded') return override

  const connectorDefault = readMode(policy.connector_defaults[input.connectorKey])
  if (connectorDefault) return connectorDefault

  // Compatibility: only tools snapshotted when the policy was first activated
  // keep the pre-policy expanded behavior. Newly bound external tools still
  // follow the folded external default.
  if (input.isBound && policy.compatibility_expanded_tools.includes(input.toolName)) {
    return 'expanded'
  }

  return policy.binding_defaults[input.bindingDefault]
}

export function aggregateConnectorToolExposure(
  policy: ToolExposurePolicy,
  input: {
    connectorKey: string
    toolNames: readonly string[]
    bindingDefault: ToolExposureBindingDefault
    boundToolNames: ReadonlySet<string>
  },
): ConnectorToolExposureState {
  const toolNames = Array.from(new Set(
    input.toolNames
      .map((name) => name.trim())
      .filter((name) => Boolean(name) && input.boundToolNames.has(name)),
  ))
  if (toolNames.length === 0) return 'all-folded'

  let expandedCount = 0
  for (const toolName of toolNames) {
    if (resolveEffectiveToolExposure(policy, {
      connectorKey: input.connectorKey,
      toolName,
      bindingDefault: input.bindingDefault,
      isBound: input.boundToolNames.has(toolName),
    }) === 'expanded') {
      expandedCount += 1
    }
  }

  if (expandedCount === toolNames.length) return 'all-expanded'
  if (expandedCount === 0) return 'all-folded'
  return 'mixed'
}

export function getConnectorBulkExposureTarget(
  state: ConnectorToolExposureState,
): ToolExposureMode {
  return state === 'all-expanded' ? 'folded' : 'expanded'
}

export function applyConnectorBulkExposure(
  value: ToolExposurePolicy,
  input: {
    connectorKey: string
    toolNames: readonly string[]
    target: ToolExposureMode
  },
): ToolExposurePolicy {
  const policy = normalizeToolExposurePolicy(value)
  const connectorKey = input.connectorKey.trim()
  if (!connectorKey) return policy

  const toolOverrides = { ...policy.tool_overrides }
  for (const toolName of input.toolNames) {
    const normalizedName = toolName.trim()
    if (normalizedName) toolOverrides[normalizedName] = 'inherit'
  }

  return {
    ...policy,
    connector_defaults: {
      ...policy.connector_defaults,
      [connectorKey]: input.target,
    },
    tool_overrides: toolOverrides,
  }
}

export function applyExplicitToolExposure(
  value: ToolExposurePolicy,
  input: {
    toolNames: readonly string[]
    target: ToolExposureMode
  },
): ToolExposurePolicy {
  const policy = normalizeToolExposurePolicy(value)
  const toolOverrides = { ...policy.tool_overrides }
  for (const toolName of input.toolNames) {
    const normalizedName = toolName.trim()
    if (normalizedName) toolOverrides[normalizedName] = input.target
  }

  return {
    ...policy,
    tool_overrides: toolOverrides,
  }
}

export function setToolExposureOverride(
  value: ToolExposurePolicy,
  toolName: string,
  override: ToolExposureOverride,
): ToolExposurePolicy {
  const policy = normalizeToolExposurePolicy(value)
  const normalizedName = toolName.trim()
  if (!normalizedName) return policy

  return {
    ...policy,
    tool_overrides: {
      ...policy.tool_overrides,
      [normalizedName]: override,
    },
  }
}
