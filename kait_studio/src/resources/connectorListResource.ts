import { apiClient } from '../api/client'
import type { ConnectorAuthCapability, ConnectorAvailability } from '../api/integrationOps.contract'
import { createCachedResource } from './createCachedResource'

interface ConnectorListEntry {
  id: string
  name?: string
  display_name?: string
  is_connected: boolean
  is_ready?: boolean
  status?: string
  status_message?: string
  auth_mode?: string
  selected_auth_mode?: string
  auth_capability?: ConnectorAuthCapability
  availability?: ConnectorAvailability
  available_auth_modes?: string[]
  auth_type?: string
  token_env?: string
  [key: string]: unknown
}

const connectorListResource = createCachedResource<ConnectorListEntry[]>({
  name: 'connector-list',
  ttlMs: 20_000,
  load: async () => {
    const data = await apiClient.listAllConnectors()
    const connectors = data.connectors
    return Array.isArray(connectors) ? connectors as ConnectorListEntry[] : []
  },
})

export function loadConnectorListCached(options?: { force?: boolean; ttlMs?: number }): Promise<ConnectorListEntry[]> {
  return connectorListResource.load(options)
}

export function prefetchConnectorListCached(options?: { force?: boolean; ttlMs?: number }): void {
  connectorListResource.prefetch(options)
}

export function invalidateConnectorListCache(): void {
  connectorListResource.invalidate()
}
