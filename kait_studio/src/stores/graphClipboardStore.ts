/**
 * Graph node clipboard — the "true copy" payload that can cross AI boundaries.
 *
 * The same-AI Copy action duplicates a node object, which keeps pointing at the
 * same Processor. That is why a copied node never carries model settings, tools,
 * skills or filters: those live on the Processor, not on the node. This clipboard
 * therefore stores a node *reference* plus the source AI identity, and paste asks
 * the backend to duplicate the Processor into an independent owner. The node is
 * rebuilt against the new processor id, so pasting into another AI produces a
 * self-contained copy instead of a second view of one Processor.
 *
 * Processor config never enters this payload, so no credential is ever written to
 * browser storage. Inline (processor-less) nodes such as memos or logic nodes do
 * carry their own `data`, so those keys are scrubbed before persisting.
 */
import { create } from 'zustand'
import { persist } from 'zustand/middleware'

export const GRAPH_CLIPBOARD_STORAGE_KEY = 'kait-graph-node-clipboard'
export const GRAPH_CLIPBOARD_VERSION = 1

/** Node fields worth carrying across AIs; a node id or selection is meaningless there. */
const CLIPBOARD_NODE_DATA_KEYS = [
  'label',
  'nodeType',
  'processorId',
  'processorType',
  'tool_name',
  'tool_config',
  'llm_config',
  'config',
  'responseSegments',
  'isTerminal',
  'isTerminalManual',
] as const

const SECRET_KEY_PATTERN = /(api[-_]?key|secret|token|password|credential|authorization|cookie|private[-_]?key)/i
/** `*_env` / `*_env_var` name an environment variable, which is a reference, not a secret. */
const ENV_REFERENCE_PATTERN = /(^|[-_])env([-_]var)?$/i

export interface GraphClipboardNode {
  nodeType: string
  data: Record<string, unknown>
}

export interface GraphClipboardSource {
  aiInstanceId: string
  aiName: string
}

export interface GraphClipboardEntry {
  version: number
  copiedAt: string
  source: GraphClipboardSource
  node: GraphClipboardNode
}

const isPlainObject = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && !Array.isArray(value)

/**
 * Remove credential-shaped values from a node payload.
 *
 * Keys that name an environment variable are kept: they are references the target
 * AI resolves itself, and dropping them would silently break a copied binding.
 */
export function scrubClipboardSecrets<T>(value: T, depth = 0): T {
  if (depth > 12) return value
  if (Array.isArray(value)) {
    return value.map((item) => scrubClipboardSecrets(item, depth + 1)) as unknown as T
  }
  if (!isPlainObject(value)) return value

  const cleaned: Record<string, unknown> = {}
  for (const [key, item] of Object.entries(value)) {
    if (SECRET_KEY_PATTERN.test(key) && !ENV_REFERENCE_PATTERN.test(key)) continue
    cleaned[key] = scrubClipboardSecrets(item, depth + 1)
  }
  return cleaned as unknown as T
}

/** Project a graph node onto the clipboard shape, dropping ids, positions and selection. */
export function buildClipboardEntry(
  node: { type?: string; data?: Record<string, unknown> } | null | undefined,
  source: GraphClipboardSource,
  now: Date = new Date()
): GraphClipboardEntry | null {
  if (!node || !isPlainObject(node.data)) return null

  const data: Record<string, unknown> = {}
  for (const key of CLIPBOARD_NODE_DATA_KEYS) {
    const value = node.data[key]
    if (value === undefined) continue
    data[key] = value
  }

  const nodeType = typeof data.nodeType === 'string' && data.nodeType.trim()
    ? data.nodeType.trim()
    : typeof node.type === 'string'
      ? node.type
      : ''
  if (!nodeType) return null

  return {
    version: GRAPH_CLIPBOARD_VERSION,
    copiedAt: now.toISOString(),
    source: {
      aiInstanceId: String(source.aiInstanceId || ''),
      aiName: String(source.aiName || ''),
    },
    node: {
      nodeType,
      data: scrubClipboardSecrets(data) as Record<string, unknown>,
    },
  }
}

/** Accept only a well-formed entry so a stale or hand-edited storage value cannot paste garbage. */
export function normalizeClipboardEntry(value: unknown): GraphClipboardEntry | null {
  if (!isPlainObject(value)) return null
  if (value.version !== GRAPH_CLIPBOARD_VERSION) return null
  if (!isPlainObject(value.node)) return null

  const nodeType = typeof value.node.nodeType === 'string' ? value.node.nodeType.trim() : ''
  if (!nodeType) return null
  if (!isPlainObject(value.node.data)) return null

  const source = isPlainObject(value.source) ? value.source : {}
  return {
    version: GRAPH_CLIPBOARD_VERSION,
    copiedAt: typeof value.copiedAt === 'string' ? value.copiedAt : '',
    source: {
      aiInstanceId: typeof source.aiInstanceId === 'string' ? source.aiInstanceId : '',
      aiName: typeof source.aiName === 'string' ? source.aiName : '',
    },
    node: { nodeType, data: value.node.data },
  }
}

/** The Processor a pasted node must duplicate, when the copied node was Processor-backed. */
export function clipboardProcessorId(entry: GraphClipboardEntry | null): string {
  const raw = entry?.node.data.processorId
  return typeof raw === 'string' ? raw.trim() : ''
}

interface GraphClipboardState {
  entry: GraphClipboardEntry | null
  copyNode: (entry: GraphClipboardEntry | null) => void
  clear: () => void
}

export const useGraphClipboardStore = create<GraphClipboardState>()(
  persist(
    (set) => ({
      entry: null,
      copyNode: (entry) => set({ entry: normalizeClipboardEntry(entry) }),
      clear: () => set({ entry: null }),
    }),
    {
      name: GRAPH_CLIPBOARD_STORAGE_KEY,
      partialize: (state) => ({ entry: state.entry }),
      merge: (persisted, current) => ({
        ...current,
        entry: normalizeClipboardEntry((persisted as { entry?: unknown } | undefined)?.entry),
      }),
    }
  )
)

export default useGraphClipboardStore
