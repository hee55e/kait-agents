export interface DeviceMeshConnectorLike {
  id: string
  display_name?: string
  description?: string
  icon_url?: string
  is_connected: boolean
  is_ready?: boolean
  status?: string
  connector_type?: string
  type?: string
  metadata?: Record<string, unknown>
}

export type DeviceMeshConnectorTier = 'native' | 'mcp' | 'external' | 'preview'

export interface DeviceMeshConnectorEntry<TConnector extends DeviceMeshConnectorLike = DeviceMeshConnectorLike> {
  connector: TConnector
  tier: DeviceMeshConnectorTier
}
