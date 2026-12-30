import { memo } from 'react'
import { extractThinkingText } from '../../utils/thinkingContent'

interface ThinkingDebugBlock {
  content?: string
}

interface DebugStyleProps {
  block: ThinkingDebugBlock
}

function DebugStyle({ block }: DebugStyleProps) {
  const rawContent = extractThinkingText(block.content)
  return (
    <pre className="overflow-x-auto rounded-md border border-ide-border bg-ide-panel p-3 text-xs text-ide-text whitespace-pre-wrap break-words">
      {rawContent}
    </pre>
  )
}

export default memo(DebugStyle)
