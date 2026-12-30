import type {
  ConnectorProfileEntries,
  ConnectorProfileEntry,
} from '../../../api/connectorProfiles.contract'

export interface ConnectorProfileAdapterDefinition {
  connectorId: string
  label: string
  domains: readonly string[]
}

export const CONNECTOR_PROFILE_ADAPTERS: readonly ConnectorProfileAdapterDefinition[] = [
  { connectorId: 'native-admin', label: 'Admin', domains: ['admin'] },
  { connectorId: 'native-ai-manager', label: 'AI Manager', domains: ['ai_manager'] },
  { connectorId: 'native-ai-network', label: 'AI Network', domains: ['ai_network'] },
  { connectorId: 'native-assets', label: 'Assets', domains: ['assets'] },
  { connectorId: 'native-browser', label: 'Browser', domains: ['browser'] },
  { connectorId: 'native-computer-use', label: 'Computer Use', domains: ['computer_use'] },
  { connectorId: 'native-corpus', label: 'Corpus', domains: ['corpus'] },
  { connectorId: 'native-fs', label: 'File System', domains: ['filesystem'] },
  { connectorId: 'native-generate', label: 'Generate', domains: ['generate'] },
  { connectorId: 'native-plan', label: 'Plan', domains: ['plan'] },
  { connectorId: 'native-session', label: 'Session', domains: ['session'] },
  { connectorId: 'native-terminal', label: 'Terminal & Shell', domains: ['terminal', 'shell'] },
  { connectorId: 'native-tool-manager', label: 'Tool Manager', domains: ['tool_manager'] },
  { connectorId: 'native-trigger', label: 'Trigger', domains: ['trigger'] },
  { connectorId: 'native-world', label: 'World', domains: ['world'] },
] as const

const ADAPTER_BY_CONNECTOR = new Map(
  CONNECTOR_PROFILE_ADAPTERS.map((definition) => [definition.connectorId, definition]),
)

const SECRET_KEY_PARTS = [
  'token',
  'secret',
  'password',
  'passwd',
  'api_key',
  'apikey',
  'authorization',
  'cookie',
  'private_key',
  'credential',
  'oauth',
  'approval',
  'connection_state',
  'connection_status',
  'connector_instance_id',
  'account_id',
] as const

const STORED_SENTINELS = new Set(['$delete', '$inherit'])
const BEARER_PATTERN = /\bbearer\s+[a-z0-9._~+/=-]{8,}/i
const PRIVATE_KEY_PATTERN = /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----/i

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function normalizeKey(value: string): string {
  return value.trim().toLowerCase().replace(/[- ]/g, '_')
}

function assertSecretFree(value: unknown, path = '$'): void {
  if (Array.isArray(value)) {
    value.forEach((item, index) => assertSecretFree(item, `${path}[${index}]`))
    return
  }
  if (isRecord(value)) {
    for (const [rawKey, child] of Object.entries(value)) {
      const key = normalizeKey(rawKey)
      const childPath = `${path}.${rawKey}`
      if (
        STORED_SENTINELS.has(key)
        || SECRET_KEY_PARTS.some((part) => key.includes(part))
      ) {
        throw new Error(`Secret, account, approval, Connection, or stored directive fields are not allowed (${childPath}).`)
      }
      if (key.startsWith('force_')) {
        throw new Error(`force_* fields are managed elsewhere and cannot be authored here (${childPath}).`)
      }
      assertSecretFree(child, childPath)
    }
    return
  }
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase()
    if (
      STORED_SENTINELS.has(normalized)
      || BEARER_PATTERN.test(value)
      || PRIVATE_KEY_PATTERN.test(value)
    ) {
      throw new Error(`Secret-like values and stored directives are not allowed (${path}).`)
    }
  }
}

export function getConnectorProfileAdapter(connectorId: string): ConnectorProfileAdapterDefinition | null {
  return ADAPTER_BY_CONNECTOR.get(connectorId) || null
}

export function validateConnectorProfileEntries(value: unknown): ConnectorProfileEntries {
  if (!isRecord(value)) throw new Error('Connector Profile entries must be an object.')
  assertSecretFree(value)

  const entries: ConnectorProfileEntries = {}
  for (const [connectorId, rawEntry] of Object.entries(value)) {
    const adapter = getConnectorProfileAdapter(connectorId)
    if (!adapter) throw new Error(`Unsupported Connector Profile connector: ${connectorId}`)
    if (!isRecord(rawEntry) || Object.keys(rawEntry).length !== 1 || !isRecord(rawEntry.configs)) {
      throw new Error(`${connectorId} must contain exactly one configs object.`)
    }
    const domains = Object.keys(rawEntry.configs)
    if (domains.length === 0) throw new Error(`${connectorId}.configs must not be empty.`)
    for (const domain of domains) {
      if (!adapter.domains.includes(domain)) {
        throw new Error(`Unsupported Connector Profile domain: ${connectorId}/${domain}`)
      }
      const config = rawEntry.configs[domain]
      if (!isRecord(config)) throw new Error(`${connectorId}.configs.${domain} must be an object.`)
    }
    entries[connectorId] = rawEntry as unknown as ConnectorProfileEntry
  }
  return entries
}

export function countConnectorProfileDomains(entries: ConnectorProfileEntries): number {
  return Object.values(entries).reduce((count, entry) => count + Object.keys(entry.configs || {}).length, 0)
}
