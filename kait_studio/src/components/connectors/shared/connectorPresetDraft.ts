import type { ConnectorProfileEntries } from '../../../api/connectorProfiles.contract'
import { getSparsePath, setSparsePath, isSparseConfigs } from './connectorProfileSparse'
import { copyPortableToolExposurePolicy, type PortableToolExposurePolicy } from './toolExposurePolicy'

/** A portable draft, never a live Profile assignment or an authentication snapshot. */
export interface ConnectorPresetSnapshot {
  allowed_tools: string[]
  connector_settings: ConnectorProfileEntries
  tool_exposure_policy?: PortableToolExposurePolicy
}
export type ConnectorPresetMode = 'replace' | 'merge'
const record = (value: unknown): value is Record<string, unknown> => Boolean(value) && typeof value === 'object' && !Array.isArray(value)
const names = (value: unknown): string[] => Array.isArray(value) ? [...new Set(value.filter((x): x is string => typeof x === 'string').map(x => x.trim()).filter(Boolean))] : []
const excludedKey = /secret|password|passwd|token|api.?key|credential|authorization|cookie|private.?key|oauth|approval|dangerous|force_|allowed_paths|working_directory|repository|filesystem_scope|unrestricted|read_only|connection|account|status|online/i
const unsafeValue = (value: unknown): boolean => typeof value === 'string' && (/\bbearer\s+\S{8,}/i.test(value) || /-----BEGIN .*PRIVATE KEY-----/.test(value))

/** Mirror the canonical portable subset; backend remains final normalization authority. */
export function sanitizePresetSnapshot(value: unknown): { snapshot: ConnectorPresetSnapshot; excluded: string[] } {
  const source = record(value) ? value : {}
  const excluded: string[] = []
  for (const key of Object.keys(source)) if (!['allowed_tools', 'connector_settings', 'tool_exposure_policy'].includes(key)) excluded.push(key)
  const entries: ConnectorProfileEntries = {}
  if (record(source.connector_settings)) for (const [connectorId, entry] of Object.entries(source.connector_settings)) {
    if (!record(entry) || !record(entry.configs)) { excluded.push(`connector_settings.${connectorId}`); continue }
    let configs: Record<string, unknown> = {}
    for (const [domain, config] of Object.entries(entry.configs)) {
      if (!record(config)) { excluded.push(`connector_settings.${connectorId}.configs.${domain}`); continue }
      const allowed = new Set<string>()
      // Canonical portable resource limits can precede their authoring controls.
      const portableLeaves: Record<string, string[]> = {
        'native-plan/plan': ['max_steps', 'max_todos'],
        'native-assets/assets': ['max_bytes_per_source', 'max_total_bytes'],
        'native-session/session': ['max_search_limit', 'max_context_window', 'max_read_chars'],
        'native-corpus/corpus': ['max_content_chars', 'max_batch_paths'],
      }
      for (const path of portableLeaves[`${connectorId}/${domain}`] || []) allowed.add(path)
      const walk = (node: Record<string, unknown>, prefix: string[]) => {
        for (const [key, child] of Object.entries(node)) {
          const path = [...prefix, key]
          const receipt = `connector_settings.${connectorId}.configs.${domain}.${path.join('.')}`
          if (excludedKey.test(key) || unsafeValue(child)) { excluded.push(receipt); continue }
          if (allowed.has(path.join('.')) && (child === null || typeof child === 'boolean' || typeof child === 'number' || typeof child === 'string' || (Array.isArray(child) && child.every(x => typeof x === 'string' && !unsafeValue(x))))) configs = setSparsePath(configs, [domain, ...path], structuredClone(child))
          else if (record(child)) walk(child, path)
          else excluded.push(receipt)
        }
      }
      walk(config, [])
    }
    if (Object.keys(configs).length && isSparseConfigs(configs)) entries[connectorId] = { configs }
  }
  const snapshot: ConnectorPresetSnapshot = { allowed_tools: names(source.allowed_tools), connector_settings: entries }
  if (record(source.tool_exposure_policy)) {
    snapshot.tool_exposure_policy = copyPortableToolExposurePolicy(source.tool_exposure_policy, snapshot.allowed_tools)
  }
  return { snapshot, excluded }
}

function mergePreserving(current: Record<string, unknown>, incoming: Record<string, unknown>): Record<string, unknown> {
  const result = structuredClone(incoming)
  for (const [key, value] of Object.entries(current)) result[key] = record(value) && record(result[key]) ? mergePreserving(value, result[key]) : structuredClone(value)
  return result
}

export function previewPresetSnapshot(
  current: ConnectorPresetSnapshot,
  incoming: ConnectorPresetSnapshot,
  mode: ConnectorPresetMode,
  catalog: { tools: readonly string[]; connectors: readonly string[] },
) {
  const tools = new Set(catalog.tools)
  const connectors = new Set(catalog.connectors)
  // Report unavailable references BEFORE sanitization, even for unknown adapters.
  const missing = {
    tools: incoming.allowed_tools.filter(x => !tools.has(x)),
    connectors: Object.keys(incoming.connector_settings).filter(x => !connectors.has(x)),
  }
  const { snapshot, excluded } = sanitizePresetSnapshot(incoming)
  snapshot.allowed_tools = snapshot.allowed_tools.filter(x => tools.has(x))
  snapshot.connector_settings = Object.fromEntries(Object.entries(snapshot.connector_settings).filter(([id]) => connectors.has(id)))
  const draft: ConnectorPresetSnapshot = mode === 'replace' ? snapshot : {
    allowed_tools: [...new Set([...current.allowed_tools, ...snapshot.allowed_tools])],
    connector_settings: mergePreserving(current.connector_settings, snapshot.connector_settings) as ConnectorProfileEntries,
  }
  const existing = current.tool_exposure_policy
  const incomingPolicy = snapshot.tool_exposure_policy
  if (mode === 'merge' && existing && incomingPolicy) {
    const existingTools = new Set(current.allowed_tools)
    draft.tool_exposure_policy = copyPortableToolExposurePolicy({
      ...existing,
      connector_defaults: { ...incomingPolicy.connector_defaults, ...existing.connector_defaults },
      tool_overrides: {
        ...Object.fromEntries(Object.entries(incomingPolicy.tool_overrides).filter(([tool]) => !existingTools.has(tool))),
        ...existing.tool_overrides,
      },
      compatibility_expanded_tools: [...existing.compatibility_expanded_tools,
        ...incomingPolicy.compatibility_expanded_tools.filter(tool => !existingTools.has(tool))],
    }, draft.allowed_tools)
  } else if (incomingPolicy || existing) {
    draft.tool_exposure_policy = copyPortableToolExposurePolicy(incomingPolicy || existing, draft.allowed_tools)
  }
  const settingsChanges: string[] = []
  const collect = (value: unknown, path: string[]) => {
    if (record(value)) for (const [key, child] of Object.entries(value)) collect(child, [...path, key])
    else {
      const before = getSparsePath(current.connector_settings, path)
      const after = getSparsePath(draft.connector_settings, path)
      if (JSON.stringify(before) !== JSON.stringify(after)) settingsChanges.push(path.filter(x => x !== 'configs').join('.'))
    }
  }
  collect(mergePreserving(current.connector_settings, draft.connector_settings), [])
  const previousExposure = copyPortableToolExposurePolicy(current.tool_exposure_policy, draft.allowed_tools)
  const exposureChanged = Boolean(incoming.tool_exposure_policy && draft.tool_exposure_policy &&
    JSON.stringify(previousExposure) !== JSON.stringify(draft.tool_exposure_policy))
  return { draft, missing, excluded, settingsChanges, exposureChanged,
    additions: draft.allowed_tools.filter(x => !current.allowed_tools.includes(x)),
    removals: current.allowed_tools.filter(x => !draft.allowed_tools.includes(x)),
  }
}
