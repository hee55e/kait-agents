import type {
  ToolAuthorizationEffect,
  ToolAuthorizationRule,
} from '../../../api/client'
import type { ConnectorTool } from '../../../api/integrationOps.contract'

export type ToolAuthorizationRuleScope = 'connector' | 'tool' | 'action'

export interface ToolAuthorizationToolOption {
  name: string
  label: string
  actions: string[]
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function nonEmptyText(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  return normalized || null
}

function normalizedName(value: unknown): string | null {
  return nonEmptyText(value)?.toLowerCase() ?? null
}

export function isUuid(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(value.trim())
}

export function resolveAuthorizationConnectorInstanceId(
  connector: Record<string, unknown> | null | undefined,
  explicitConnectorInstanceId?: string | null,
): string | null {
  const candidates = [
    explicitConnectorInstanceId,
    connector?.connector_instance_id,
    connector?.instance_id,
    connector?.id,
  ]
  for (const candidate of candidates) {
    if (isUuid(candidate)) return candidate.trim().toLowerCase()
  }
  return null
}

function actionContractCandidates(tool: unknown): Record<string, unknown>[] {
  if (!isRecord(tool)) return []
  const raw = isRecord(tool.raw) ? tool.raw : null
  const metadata = isRecord(tool.metadata) ? tool.metadata : null
  const rawMetadata = raw && isRecord(raw.metadata) ? raw.metadata : null
  return [
    metadata && isRecord(metadata.action_contract) ? metadata.action_contract : null,
    rawMetadata && isRecord(rawMetadata.action_contract) ? rawMetadata.action_contract : null,
    raw && isRecord(raw.action_contract) ? raw.action_contract : null,
    isRecord(tool.action_contract) ? tool.action_contract : null,
  ].filter((value): value is Record<string, unknown> => Boolean(value))
}

function inputSchemaCandidates(tool: unknown): Record<string, unknown>[] {
  if (!isRecord(tool)) return []
  const raw = isRecord(tool.raw) ? tool.raw : null
  const definition = isRecord(tool.definition) ? tool.definition : null
  return [tool.inputs, tool.input_schema, definition?.inputs, definition?.parameters, definition?.input_schema, raw?.inputs]
    .filter(isRecord)
}

export function extractToolActionNames(tool: unknown): string[] {
  const names = new Set<string>()
  for (const contract of actionContractCandidates(tool)) {
    const fixedAction = normalizedName(contract.action)
    if (fixedAction) names.add(fixedAction)
    if (isRecord(contract.actions)) {
      Object.keys(contract.actions).forEach((action) => {
        const normalized = normalizedName(action)
        if (normalized) names.add(normalized)
      })
    }
  }

  for (const schema of inputSchemaCandidates(tool)) {
    const properties = isRecord(schema.properties) ? schema.properties : null
    const actionProperty = properties && isRecord(properties.action) ? properties.action : null
    if (!actionProperty || !Array.isArray(actionProperty.enum)) continue
    actionProperty.enum.forEach((action) => {
      const normalized = normalizedName(action)
      if (normalized) names.add(normalized)
    })
  }

  return Array.from(names).sort((left, right) => left.localeCompare(right))
}

function toolDisplayName(tool: unknown, fallback: string): string {
  if (!isRecord(tool)) return fallback
  return nonEmptyText(tool.display_name) || nonEmptyText(tool.displayName) || fallback
}

export function buildToolAuthorizationOptions(
  connectorTools: ConnectorTool[],
  discoveredTools: Array<Record<string, unknown>>,
  connector: Record<string, unknown> | null | undefined,
): ToolAuthorizationToolOption[] {
  const connectorIds = new Set(
    [connector?.id, connector?.definition_id, connector?.connector_id]
      .map(normalizedName)
      .filter((value): value is string => Boolean(value)),
  )
  const connectorToolNames = new Set(
    connectorTools.map((tool) => normalizedName(tool.name)).filter((value): value is string => Boolean(value)),
  )
  const manifestsByName = new Map<string, Record<string, unknown>>()

  for (const tool of discoveredTools) {
    const name = normalizedName(tool.name)
    if (!name) continue
    const metadata = isRecord(tool.metadata) ? tool.metadata : {}
    const connectorId = normalizedName(metadata.connector_id)
    if (connectorToolNames.has(name) || (connectorId && connectorIds.has(connectorId))) {
      manifestsByName.set(name, tool)
      connectorToolNames.add(name)
    }
  }

  const options = new Map<string, ToolAuthorizationToolOption>()
  for (const tool of connectorTools) {
    const name = normalizedName(tool.name)
    if (!name) continue
    const raw = isRecord(tool.raw) ? tool.raw : null
    const manifest = manifestsByName.get(name) || raw || tool as unknown as Record<string, unknown>
    const actions = new Set<string>([
      ...extractToolActionNames(tool),
      ...extractToolActionNames(raw),
      ...extractToolActionNames(manifestsByName.get(name)),
    ])
    options.set(name, {
      name,
      label: toolDisplayName(manifest, toolDisplayName(raw, toolDisplayName(tool, name))),
      actions: Array.from(actions).sort((left, right) => left.localeCompare(right)),
    })
  }
  for (const name of connectorToolNames) {
    if (options.has(name)) continue
    const manifest = manifestsByName.get(name)
    options.set(name, {
      name,
      label: toolDisplayName(manifest, name),
      actions: extractToolActionNames(manifest),
    })
  }

  return Array.from(options.values()).sort((left, right) => left.label.localeCompare(right.label))
}

export function ruleScope(rule: ToolAuthorizationRule): ToolAuthorizationRuleScope {
  if (rule.action) return 'action'
  if (rule.tool_name) return 'tool'
  return 'connector'
}

export function isProjectedAuthorizationRule(
  rule: ToolAuthorizationRule,
  connectorInstanceId: string | null,
  toolNames: Set<string>,
): boolean {
  if (connectorInstanceId) return normalizedName(rule.connector_instance_id) === connectorInstanceId
  return !rule.connector_instance_id && Boolean(rule.tool_name && toolNames.has(rule.tool_name.toLowerCase()))
}

export function buildAuthorizationRule(
  scope: ToolAuthorizationRuleScope,
  connectorInstanceId: string | null,
  toolName: string,
  action: string,
  effect: ToolAuthorizationEffect,
): ToolAuthorizationRule {
  const rule: ToolAuthorizationRule = { effect }
  if (connectorInstanceId) rule.connector_instance_id = connectorInstanceId
  if (scope === 'tool' || scope === 'action') rule.tool_name = toolName.trim().toLowerCase()
  if (scope === 'action') rule.action = action.trim().toLowerCase()
  return rule
}

export function authorizationRuleIdentity(rule: ToolAuthorizationRule): string {
  return [
    normalizedName(rule.connector_instance_id) || '',
    normalizedName(rule.tool_name) || '',
    normalizedName(rule.action) || '',
  ].join('|')
}

export function validateAuthorizationRules(rules: ToolAuthorizationRule[]): string | null {
  const identities = new Set<string>()
  for (const rule of rules) {
    if (rule.action && !rule.tool_name) return 'action_without_tool'
    if (!rule.connector_instance_id && !rule.tool_name) return 'empty_scope'
    if (rule.connector_instance_id && !isUuid(rule.connector_instance_id)) return 'invalid_connector_instance_id'
    if (rule.tool_name !== undefined && !rule.tool_name.trim()) return 'invalid_tool_name'
    if (rule.action !== undefined && !rule.action.trim()) return 'invalid_action'
    const identity = authorizationRuleIdentity(rule)
    if (identities.has(identity)) return 'duplicate_scope'
    identities.add(identity)
  }
  return null
}
