/**
 * UnknownBlock - Fallback renderer for unregistered block types
 *
 * Unknown Segment types must never be dropped. This renderer keeps the block
 * visible as a compact semantic fallback and gates the raw payload behind an
 * explicit inspection affordance.
 */
import { AlertCircle, ChevronDown, ChevronRight } from 'lucide-react'
import { useState } from 'react'

/** Block data */
export interface BlockData {
  type?: string
  [key: string]: unknown
}

/** Component props */
export const SENSITIVE_KEY_PATTERN = /(authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|client[_-]?secret|password|passwd|secret|credential|cookie|set-cookie)/i

function sanitizeUnknownBlockPayload(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map((item) => sanitizeUnknownBlockPayload(item))
  }

  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>).map(([key, item]) => [
        key,
        SENSITIVE_KEY_PATTERN.test(key) ? '[REDACTED]' : sanitizeUnknownBlockPayload(item),
      ])
    )
  }

  if (typeof value === 'string') {
    return value
      .replace(/(Authorization\s*:\s*Bearer\s+)[^\s"']+/gi, '$1[REDACTED]')
      .replace(/((?:api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|client[_-]?secret|password|secret)=)[^\s&"']+/gi, '$1[REDACTED]')
  }

  return value
}

interface UnknownBlockProps {
  block: BlockData
}

export default function UnknownBlock({ block }: UnknownBlockProps) {
  const [expanded, setExpanded] = useState(false)

  return (
    <section className="my-1 rounded-lg bg-zinc-500/[0.03] hover:bg-zinc-500/[0.06] transition-colors px-3 py-1.5 border border-transparent">
      <button
        onClick={() => setExpanded(!expanded)}
        className="flex w-full items-center gap-2 text-left text-xs text-zinc-400/70 transition-colors hover:text-zinc-300"
      >
        <AlertCircle size={11} className="text-zinc-500" />
        <span className="font-medium">Unknown block type</span>
        <code className="text-[10px] rounded bg-zinc-500/10 px-1 py-0.2 text-zinc-400">{block.type}</code>
        <span className="flex-1" />
        <span className="text-[9px] text-zinc-500/70 hover:text-zinc-400 transition-colors">{expanded ? 'Hide detail' : 'Inspect'}</span>
        {expanded ? <ChevronDown size={9} className="text-zinc-500" /> : <ChevronRight size={9} className="text-zinc-500" />}
      </button>
      {expanded && (
        <pre className="mt-1.5 max-h-40 overflow-auto rounded-md bg-black/15 p-2 text-[9px] font-mono text-zinc-500/85 whitespace-pre-wrap break-words scrollbar-thin">
          {JSON.stringify(sanitizeUnknownBlockPayload(block), null, 2)}
        </pre>
      )}
    </section>
  )
}
