import { memo } from 'react'
import { CheckCircle2 } from 'lucide-react'
import type { BlockTemplateProps } from '../../BlockRenderer'
import MarkdownRenderer from '../../../common/MarkdownRenderer'
import { buildToolResultJsonDisplay, buildToolResultMarkdown } from '../tool_call/resultRender'

function ToolOutputDefaultStyle({ block }: BlockTemplateProps) {
  const content = (block as { content?: unknown; result?: unknown }).content ?? (block as { result?: unknown }).result
  if (content === undefined || content === null) {
    return null
  }

  const markdownContent = buildToolResultMarkdown(content)
  const jsonDisplay = markdownContent ? null : buildToolResultJsonDisplay(content)

  return (
    <section className="my-1 min-w-0 rounded-lg border border-sky-500/20 bg-sky-500/[0.06] px-3 py-2">
      <div className="mb-1 flex items-center gap-2 text-[11px] font-medium text-sky-300/90">
        <CheckCircle2 size={12} />
        <span>Tool output</span>
      </div>
      {markdownContent && (
        <MarkdownRenderer content={markdownContent} className="text-xs" />
      )}
      {jsonDisplay && (
        <div className="mt-1.5 space-y-1.5">
          <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-md border border-ide-border/35 bg-ide-bg/[0.18] p-2 font-mono text-[11px] leading-5">
            {jsonDisplay.text}
          </pre>
        </div>
      )}
    </section>
  )
}

export default memo(ToolOutputDefaultStyle)
