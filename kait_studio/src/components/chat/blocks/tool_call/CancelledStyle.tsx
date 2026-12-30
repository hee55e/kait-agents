/**
 * ToolCall CancelledStyle - Minimal display for HITL-rejected tool calls
 */
import { memo } from 'react'
import { Wrench, X } from 'lucide-react'

/** ToolCall block data */
export interface ToolCallBlock {
  toolName?: string
  [key: string]: unknown
}

/** Component props */
export interface CancelledStyleProps {
  block: ToolCallBlock
}

function CancelledStyle({ block }: CancelledStyleProps) {
  return (
    <div
      className="tool-call-block tool-call-cancelled min-w-0 rounded-lg border px-3 py-1 opacity-70"
      style={{
        backgroundColor: 'var(--tool-bg, transparent)',
        borderColor: 'color-mix(in srgb, var(--tool-cancelled, #6b7280) 35%, transparent)',
        borderRadius: 'var(--tool-border-radius, 0.5rem)',
        fontSize: 'var(--tool-font-size, inherit)',
      }}
    >
      <div className="tool-call-header flex items-center gap-2 flex-wrap">
        <div
          className="w-5 h-5 rounded flex items-center justify-center flex-shrink-0"
          style={{ backgroundColor: 'var(--tool-cancelled, #6b7280)20' }}
        >
          <X size={12} style={{ color: 'var(--tool-cancelled, #6b7280)' }} />
        </div>
        <Wrench size={12} style={{ color: 'var(--tool-cancelled, #6b7280)' }} className="flex-shrink-0" />
        <span className="tool-call-muted text-xs" style={{ color: 'var(--tool-text-muted, var(--text-muted))' }}>
          Using Tool:
        </span>
        <code
          className="tool-call-name text-xs px-2 py-0.5 rounded truncate max-w-[150px] line-through"
          style={{
            backgroundColor: 'var(--tool-cancelled, #6b7280)10',
            color: 'var(--tool-cancelled, #6b7280)',
          }}
        >
          {block.toolName}
        </code>
        <span className="text-xs" style={{ color: 'var(--tool-cancelled, #6b7280)' }}>(Rejected)</span>
      </div>
    </div>
  )
}

export default memo(CancelledStyle)
