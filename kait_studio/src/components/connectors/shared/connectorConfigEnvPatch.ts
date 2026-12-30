/**
 * Partial save for a connector policy stored as one JSON user-env value
 * (AI_NETWORK_CONFIG, AI_MANAGER_CONFIG, ...).
 *
 * A settings panel only knows some of the stored keys. Re-serializing its
 * normalized view would erase every key it does not know (a newer backend
 * field, an API-authored value) and freeze today's defaults into storage. So a
 * save sends only the leaves the person changed, applied on the value re-read
 * just before writing (JSON Merge Patch, RFC 7386, with a field-level 3-way
 * merge like `kubectl apply`). Keys the panel does not know stay byte-for-byte
 * as stored.
 *
 * Readability follows the list API (routers/system/user_env.py): it never
 * returns `value`; `value_masked` is the raw text for a non-secret variable
 * and a mask for a secret one. A secret policy value is therefore unreadable
 * and must not be parsed or overwritten from a mask. A present value that is
 * not a JSON object is invalid; the backend refuses it
 * (config_provider/runtime/common.py RuntimePolicyConfigError) instead of
 * substituting defaults, and so does this helper.
 *
 * This module is pure (no I/O); connectorConfigEnvStore.ts reads and writes.
 *
 * Shortcut (named): the user-env API has no conditional update (no revision or
 * If-Match), so two writers changing the same leaf at the same moment resolve
 * as last-write-wins. Different leaves merge.
 */
import type { ConnectorEnvVariable } from './envVariables'

export type ConfigRecord = Record<string, unknown>
export type ConfigLeafPath = readonly string[]

export type ConfigEnvSnapshotStatus = 'absent' | 'ok' | 'invalid' | 'unreadable'

export interface ConfigEnvSnapshot {
  status: ConfigEnvSnapshotStatus
  /** Parsed stored object for 'ok'; `{}` for 'absent'; null when it cannot be used. */
  raw: ConfigRecord | null
}

export interface ConfigEnvSnapshotOptions {
  /**
   * Keys whose stored value must be an object when present. A JSON-object
   * string, an empty string or null also pass (the backend parses them the
   * same way); anything else makes the whole value invalid.
   */
  sectionKeys?: readonly string[]
}

export type ConfigLeafPatch =
  | { path: ConfigLeafPath; value: unknown }
  | { path: ConfigLeafPath; remove: true }

export interface ApplyConfigLeafPatchOptions {
  /**
   * Adjust a list value before it is written, given what is stored there now.
   * Used to keep stored enum values that this client does not know.
   */
  mergeList?: (path: ConfigLeafPath, stored: unknown, next: unknown[]) => unknown[]
}

export class ConfigEnvUnreadableError extends Error {
  readonly status: 'invalid' | 'unreadable'
  readonly envKey: string

  constructor(envKey: string, status: 'invalid' | 'unreadable') {
    super(
      status === 'unreadable'
        ? `${envKey} is stored as a secret; its value cannot be read, so it was not changed.`
        : `${envKey} is not a valid JSON object; it was not changed.`,
    )
    this.name = 'ConfigEnvUnreadableError'
    this.status = status
    this.envKey = envKey
  }
}

export function isConfigRecord(value: unknown): value is ConfigRecord {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function parseJsonText(text: string): { ok: true; value: unknown } | { ok: false } {
  try {
    return { ok: true, value: JSON.parse(text) as unknown }
  } catch {
    return { ok: false }
  }
}

/**
 * Read one section the way the backend `as_mapping` does: absent/null/'' -> {},
 * JSON-object string -> object, object -> itself. Anything else -> null (invalid).
 */
export function readConfigSection(value: unknown): ConfigRecord | null {
  if (value === undefined || value === null) return {}
  if (typeof value === 'string') {
    const text = value.trim()
    if (!text) return {}
    const parsed = parseJsonText(text)
    return parsed.ok && isConfigRecord(parsed.value) ? parsed.value : null
  }
  return isConfigRecord(value) ? value : null
}

export function readConfigEnvText(text: string | null | undefined, options: ConfigEnvSnapshotOptions = {}): ConfigEnvSnapshot {
  if (typeof text !== 'string' || !text.trim()) return { status: 'absent', raw: {} }
  const parsed = parseJsonText(text.trim())
  if (!parsed.ok || !isConfigRecord(parsed.value)) return { status: 'invalid', raw: null }
  const raw = parsed.value
  for (const key of options.sectionKeys || []) {
    if (Object.prototype.hasOwnProperty.call(raw, key) && readConfigSection(raw[key]) === null) {
      return { status: 'invalid', raw: null }
    }
  }
  return { status: 'ok', raw }
}

export function readConfigEnvSnapshot(
  variable: ConnectorEnvVariable | undefined,
  options: ConfigEnvSnapshotOptions = {},
): ConfigEnvSnapshot {
  if (!variable) return { status: 'absent', raw: {} }
  if (variable.is_secret === true) return { status: 'unreadable', raw: null }
  return readConfigEnvText(variable.value ?? variable.value_masked, options)
}

export function getConfigLeaf(source: unknown, path: ConfigLeafPath): unknown {
  let current: unknown = source
  for (const segment of path) {
    if (!isConfigRecord(current)) return undefined
    current = current[segment]
  }
  return current
}

export function sameConfigLeafValue(left: unknown, right: unknown): boolean {
  return JSON.stringify(left ?? null) === JSON.stringify(right ?? null)
}

export interface DiffConfigLeavesOptions {
  /** Leaf equality; defaults to JSON equality (a panel may compare an unordered list as a set). */
  isSame?: (path: ConfigLeafPath, before: unknown, after: unknown) => boolean
  /**
   * What the panel shows: `edited` re-normalized with the runtime rules. When
   * given, `edited` must be the person's edits applied to `baseline` WITHOUT
   * re-normalization. A leaf is then written only when the person changed it
   * (edited differs from baseline) and what they see differs from baseline, and
   * the value written is what they see. A leaf whose shown value changed only
   * because normalization derived it from another field (a default that fell
   * outside a narrowed allow-list, an inline cap clipped by the total cap) is
   * not written: the stored value stays and the runtime parser derives it again.
   */
  displayed?: unknown
}

/** Leaves (among `paths`) the person changed, as patches relative to `baseline`. */
export function diffConfigLeaves(
  baseline: unknown,
  edited: unknown,
  paths: readonly ConfigLeafPath[],
  options: DiffConfigLeavesOptions = {},
): ConfigLeafPatch[] {
  const isSame = options.isSame ?? ((_path: ConfigLeafPath, before: unknown, after: unknown) => sameConfigLeafValue(before, after))
  const hasDisplayed = Object.prototype.hasOwnProperty.call(options, 'displayed')
  const patches: ConfigLeafPatch[] = []
  for (const path of paths) {
    const before = getConfigLeaf(baseline, path)
    const intended = getConfigLeaf(edited, path)
    if (isSame(path, before, intended)) continue
    const shown = hasDisplayed ? getConfigLeaf(options.displayed, path) : intended
    if (hasDisplayed && isSame(path, before, shown)) continue
    patches.push({ path, value: shown === undefined ? null : JSON.parse(JSON.stringify(shown)) })
  }
  return patches
}

function cloneRecord(value: ConfigRecord | null): ConfigRecord {
  return value ? (JSON.parse(JSON.stringify(value)) as ConfigRecord) : {}
}

/**
 * Apply leaf patches to a copy of the stored object. Parents that are stored
 * as JSON-object strings (or null/'') become objects first; nothing else is
 * touched.
 */
export function applyConfigLeafPatches(
  raw: ConfigRecord | null,
  patches: readonly ConfigLeafPatch[],
  options: ApplyConfigLeafPatchOptions = {},
): ConfigRecord {
  const next = cloneRecord(raw)
  for (const patch of patches) {
    if (patch.path.length === 0) throw new Error('A config leaf patch needs a path.')
    let container: ConfigRecord = next
    for (const segment of patch.path.slice(0, -1)) {
      const existing = container[segment]
      const section = readConfigSection(existing)
      if (section === null) {
        throw new Error(`Cannot write below ${segment}: the stored value is not an object.`)
      }
      if (existing !== section) container[segment] = section
      container = section
    }
    const leaf = patch.path[patch.path.length - 1]
    if ('remove' in patch) {
      delete container[leaf]
      continue
    }
    const value = patch.value
    container[leaf] = Array.isArray(value) && options.mergeList
      ? options.mergeList(patch.path, container[leaf], value)
      : value
  }
  return next
}
