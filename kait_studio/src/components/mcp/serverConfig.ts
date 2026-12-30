import type { MCPServerConfig } from '../../api/client'

export type TransportType = MCPServerConfig['transport']
export type ServerConfig = Omit<MCPServerConfig, 'name'>

const SERVER_CONFIG_KEYS = new Set([
  'transport',
  'command',
  'args',
  'url',
  'description',
  'env',
  'auth_type',
  'auth_token',
  'icon_url',
  'headers',
  'query_params',
])

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function trimString(value: unknown): string | undefined {
  if (typeof value !== 'string') {
    return undefined
  }

  const trimmed = value.trim()
  return trimmed || undefined
}

function normalizeStringMap(value: unknown): Record<string, string> | undefined {
  if (!isRecord(value)) {
    return undefined
  }

  const normalized = Object.entries(value).reduce<Record<string, string>>((acc, [key, rawValue]) => {
    const normalizedKey = trimString(key)
    const normalizedValue = trimString(rawValue)
    if (!normalizedKey || normalizedValue === undefined) {
      return acc
    }
    acc[normalizedKey] = normalizedValue
    return acc
  }, {})

  return Object.keys(normalized).length > 0 ? normalized : undefined
}

function normalizeArgs(value: unknown): string[] | undefined {
  if (Array.isArray(value)) {
    const normalized = value
      .map((item) => trimString(item))
      .filter((item): item is string => Boolean(item))
    return normalized.length > 0 ? normalized : undefined
  }

  const args = trimString(value)
  if (!args) {
    return undefined
  }

  const normalized = args.split(/\s+/).filter(Boolean)
  return normalized.length > 0 ? normalized : undefined
}

function inferRemoteTransport(url: string): Extract<TransportType, 'http' | 'sse'> {
  try {
    const parsedUrl = new URL(url)
    if (parsedUrl.searchParams.has('api_key') && parsedUrl.searchParams.has('profile')) {
      return 'sse'
    }
  } catch {
    // Ignore malformed URLs here and let later validation surface the missing/invalid URL.
  }

  return 'http'
}

function inferTransport(config: Record<string, unknown>): TransportType {
  const explicitTransport = trimString(config.transport)?.toLowerCase()
  const command = trimString(config.command)
  const url = trimString(config.url)

  if (explicitTransport === 'stdio') {
    if (!command && url) {
      return inferRemoteTransport(url)
    }
    return 'stdio'
  }

  if (explicitTransport === 'http' || explicitTransport === 'sse') {
    return explicitTransport
  }

  if (explicitTransport === 'websocket' || explicitTransport === 'ws' || explicitTransport === 'wss') {
    throw new Error(`Unsupported MCP transport: ${explicitTransport}`)
  }

  if (command) {
    return 'stdio'
  }

  if (url) {
    return inferRemoteTransport(url)
  }

  return 'stdio'
}

function looksLikeSingleServerConfig(value: Record<string, unknown>): boolean {
  return Object.keys(value).some((key) => SERVER_CONFIG_KEYS.has(key))
}

function toServerRecordMap(value: Record<string, unknown>): Record<string, Record<string, unknown>> {
  return Object.entries(value).reduce<Record<string, Record<string, unknown>>>((acc, [key, rawValue]) => {
    if (isRecord(rawValue)) {
      acc[key] = rawValue
    }
    return acc
  }, {})
}

export function extractImportedMCPServers(
  parsed: unknown,
  fallbackName = 'imported_server'
): Record<string, Record<string, unknown>> {
  if (!isRecord(parsed)) {
    throw new Error('No server settings found to add.')
  }

  const nestedServers = parsed.mcpServers
  if (isRecord(nestedServers)) {
    return toServerRecordMap(nestedServers)
  }

  if (looksLikeSingleServerConfig(parsed)) {
    return { [fallbackName]: parsed }
  }

  return toServerRecordMap(parsed)
}

export function normalizeImportedMCPServerConfig(serverName: string, rawConfig: unknown): MCPServerConfig {
  if (!isRecord(rawConfig)) {
    throw new Error(`Invalid MCP server configuration: ${serverName}`)
  }

  const transport = inferTransport(rawConfig)
  const description = trimString(rawConfig.description)
  const iconUrl = trimString(rawConfig.icon_url)
  const env = normalizeStringMap(rawConfig.env)
  const headers = normalizeStringMap(rawConfig.headers)
  const queryParams = normalizeStringMap(rawConfig.query_params)

  if (transport === 'stdio') {
    const command = trimString(rawConfig.command)
    if (!command) {
      throw new Error(`Missing command for MCP server: ${serverName}`)
    }

    return {
      name: serverName,
      transport,
      command,
      args: normalizeArgs(rawConfig.args),
      description,
      env,
      icon_url: iconUrl,
    }
  }

  const url = trimString(rawConfig.url)
  if (!url) {
    throw new Error(`Missing URL for MCP server: ${serverName}`)
  }

  const authType = trimString(rawConfig.auth_type)
  const normalizedAuthType = authType === 'bearer' ? 'bearer' : 'none'
  const authToken = trimString(rawConfig.auth_token)

  return {
    name: serverName,
    transport,
    url,
    description,
    env,
    auth_type: normalizedAuthType,
    auth_token: authToken,
    icon_url: iconUrl,
    headers,
    query_params: queryParams,
  }
}
