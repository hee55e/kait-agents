export const DEVICE_MESH_CORE_CONNECTOR_ID = 'native-device-core'
export const DEVICE_MESH_ANDROID_CONNECTOR_ID = 'native-device-platform-android'
export const DEVICE_MESH_DESKTOP_CONNECTOR_ID = 'native-device-platform-desktop'

export const DEVICE_MESH_CONNECTOR_IDS = [
  DEVICE_MESH_CORE_CONNECTOR_ID,
  DEVICE_MESH_ANDROID_CONNECTOR_ID,
  DEVICE_MESH_DESKTOP_CONNECTOR_ID,
] as const

export type DeviceMeshConnectorId = (typeof DEVICE_MESH_CONNECTOR_IDS)[number]
export type DeviceMeshRole = 'core' | 'android' | 'desktop' | 'unknown'

export interface DeviceMeshGroupableConnector {
  id: string
  display_name?: string
  connector_type?: string | null
  type?: string | null
  metadata?: Record<string, unknown> | null
}

export interface DeviceMeshSuiteProjection<T> {
  kind: 'device_mesh_suite'
  entries: T[]
}

export interface DeviceMeshSingleProjection<T> {
  kind: 'connector'
  entry: T
}

export type DeviceMeshProjection<T> = DeviceMeshSuiteProjection<T> | DeviceMeshSingleProjection<T>

const DEVICE_MESH_RANK: Record<DeviceMeshConnectorId, number> = {
  [DEVICE_MESH_CORE_CONNECTOR_ID]: 0,
  [DEVICE_MESH_ANDROID_CONNECTOR_ID]: 1,
  [DEVICE_MESH_DESKTOP_CONNECTOR_ID]: 2,
}

export function isDeviceMeshConnectorId(connectorId: unknown): connectorId is DeviceMeshConnectorId {
  return typeof connectorId === 'string' && (DEVICE_MESH_CONNECTOR_IDS as readonly string[]).includes(connectorId)
}

export function resolveDeviceMeshRole(connectorId: unknown): DeviceMeshRole {
  if (connectorId === DEVICE_MESH_CORE_CONNECTOR_ID) return 'core'
  if (connectorId === DEVICE_MESH_ANDROID_CONNECTOR_ID) return 'android'
  if (connectorId === DEVICE_MESH_DESKTOP_CONNECTOR_ID) return 'desktop'
  return 'unknown'
}

function hasDeviceMeshMetadata(connector: DeviceMeshGroupableConnector): boolean {
  const metadata = connector.metadata
  return Boolean(metadata && typeof metadata === 'object' && !Array.isArray(metadata) && metadata.device_mesh)
}

export function isDeviceMeshConnector(connector: DeviceMeshGroupableConnector): boolean {
  if (isDeviceMeshConnectorId(connector.id)) return true
  const connectorType = String(connector.connector_type || connector.type || '').toLowerCase()
  return connectorType === 'native' && hasDeviceMeshMetadata(connector)
}

export function sortDeviceMeshEntries<T extends { connector: DeviceMeshGroupableConnector }>(entries: T[]): T[] {
  return [...entries].sort((left, right) => {
    const leftRank = isDeviceMeshConnectorId(left.connector.id) ? DEVICE_MESH_RANK[left.connector.id] : 99
    const rightRank = isDeviceMeshConnectorId(right.connector.id) ? DEVICE_MESH_RANK[right.connector.id] : 99
    if (leftRank !== rightRank) return leftRank - rightRank
    return left.connector.id.localeCompare(right.connector.id)
  })
}

export function resolveDeviceMeshPrimaryEntry<T extends { connector: DeviceMeshGroupableConnector }>(entries: T[]): T | null {
  const sorted = sortDeviceMeshEntries(entries)
  return sorted.find((entry) => entry.connector.id === DEVICE_MESH_CORE_CONNECTOR_ID) || sorted[0] || null
}

export function projectDeviceMeshSuite<T extends { connector: DeviceMeshGroupableConnector }>(
  entries: T[],
): DeviceMeshProjection<T>[] {
  const suiteEntries = sortDeviceMeshEntries(entries.filter((entry) => isDeviceMeshConnector(entry.connector)))
  if (suiteEntries.length === 0) {
    return entries.map((entry) => ({ kind: 'connector', entry }))
  }

  const projected: DeviceMeshProjection<T>[] = []
  let suiteInserted = false

  for (const entry of entries) {
    if (isDeviceMeshConnector(entry.connector)) {
      if (!suiteInserted) {
        projected.push({ kind: 'device_mesh_suite', entries: suiteEntries })
        suiteInserted = true
      }
      continue
    }
    projected.push({ kind: 'connector', entry })
  }

  return projected
}
