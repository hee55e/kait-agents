export type ConnectorProfileSparseRecord = Record<string, unknown>

export type ConnectorProfileSparseConfigs = Record<string, ConnectorProfileSparseRecord>

export function isSparseRecord(value: unknown): value is ConnectorProfileSparseRecord {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function isSparseConfigs(value: unknown): value is ConnectorProfileSparseConfigs {
  return isSparseRecord(value) && Object.values(value).every((domainConfig) => isSparseRecord(domainConfig))
}

function cloneValue<T>(value: T): T {
  if (Array.isArray(value)) return value.map((item) => cloneValue(item)) as T
  if (isSparseRecord(value)) {
    return Object.fromEntries(Object.entries(value).map(([key, child]) => [key, cloneValue(child)])) as T
  }
  return value
}

export function hasSparsePath(value: unknown, path: readonly string[]): boolean {
  let cursor: unknown = value
  for (const segment of path) {
    if (!isSparseRecord(cursor) || !Object.prototype.hasOwnProperty.call(cursor, segment)) return false
    cursor = cursor[segment]
  }
  return path.length > 0
}

export function getSparsePath(value: unknown, path: readonly string[]): unknown {
  let cursor: unknown = value
  for (const segment of path) {
    if (!isSparseRecord(cursor) || !Object.prototype.hasOwnProperty.call(cursor, segment)) return undefined
    cursor = cursor[segment]
  }
  return cursor
}

export function setSparsePath(
  value: ConnectorProfileSparseRecord,
  path: readonly string[],
  nextValue: unknown,
): ConnectorProfileSparseRecord {
  if (path.length === 0) return cloneValue(value)
  const [head, ...tail] = path
  const next = cloneValue(value)
  if (tail.length === 0) {
    next[head] = cloneValue(nextValue)
    return next
  }
  const child = isSparseRecord(next[head]) ? next[head] : {}
  next[head] = setSparsePath(child, tail, nextValue)
  return next
}

function unsetSparsePathInternal(value: unknown, path: readonly string[]): unknown {
  if (!isSparseRecord(value) || path.length === 0) return cloneValue(value)
  const [head, ...tail] = path
  const next = cloneValue(value)
  if (!Object.prototype.hasOwnProperty.call(next, head)) return next

  if (tail.length === 0) {
    delete next[head]
  } else {
    const child = unsetSparsePathInternal(next[head], tail)
    if (isSparseRecord(child) && Object.keys(child).length === 0) delete next[head]
    else next[head] = child
  }
  return next
}

export function unsetSparsePath(
  value: ConnectorProfileSparseRecord,
  path: readonly string[],
): ConnectorProfileSparseRecord {
  const next = unsetSparsePathInternal(value, path)
  return isSparseRecord(next) ? next : {}
}

function pruneValue(value: unknown): unknown {
  if (Array.isArray(value)) return value.map((item) => cloneValue(item))
  if (!isSparseRecord(value)) return value
  const next: ConnectorProfileSparseRecord = {}
  for (const [key, child] of Object.entries(value)) {
    const pruned = pruneValue(child)
    if (isSparseRecord(pruned) && Object.keys(pruned).length === 0) continue
    next[key] = pruned
  }
  return next
}

export function pruneSparseConfigs(value: ConnectorProfileSparseRecord): ConnectorProfileSparseRecord {
  const pruned = pruneValue(value)
  return isSparseRecord(pruned) ? pruned : {}
}

export function isEmptySparseConfigs(value: ConnectorProfileSparseRecord): boolean {
  return Object.keys(pruneSparseConfigs(value)).length === 0
}

export function sparseConfigsEqual(
  left: ConnectorProfileSparseRecord,
  right: ConnectorProfileSparseRecord,
): boolean {
  return JSON.stringify(pruneSparseConfigs(left)) === JSON.stringify(pruneSparseConfigs(right))
}

export function cloneSparseConfigs<T extends ConnectorProfileSparseRecord>(value: T): T {
  return cloneValue(value)
}
