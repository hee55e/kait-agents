import clsx from 'clsx'
import { memo } from 'react'
import { MARKDOWN_CLASS_HOOKS } from '../markdownClassHooks'
import { normalizeMarkdownMathLatex, renderMarkdownMathMarkup } from '../mathRendering'

interface InlineMathRendererProps {
  latex: string
  className?: string
}

interface BlockMathRendererProps {
  latex: string
  className?: string
}

export function InlineMathRenderer({ latex, className = '' }: InlineMathRendererProps) {
  const normalizedLatex = normalizeMarkdownMathLatex(latex)
  if (!normalizedLatex) return null

  return (
    <span
      className={clsx(
        MARKDOWN_CLASS_HOOKS.mathInline,
        'inline-flex max-w-full items-center align-middle overflow-x-auto rounded-md border border-ide-border/55 px-1.5 py-0.5 text-ide-text',
        className
      )}
      data-md-math="inline"
      data-latex={normalizedLatex}
      aria-label="inline math"
      dangerouslySetInnerHTML={{ __html: renderMarkdownMathMarkup(normalizedLatex, false) }}
    />
  )
}

function BlockMathRendererBase({ latex, className = '' }: BlockMathRendererProps) {
  const normalizedLatex = normalizeMarkdownMathLatex(latex)
  if (!normalizedLatex) return null

  return (
    <div
      className={clsx(
        MARKDOWN_CLASS_HOOKS.mathBlock,
        'my-3 w-full overflow-x-auto rounded-xl border border-ide-border/60 px-4 py-3 text-ide-text',
        className
      )}
      data-md-math="block"
      data-latex={normalizedLatex}
      dangerouslySetInnerHTML={{ __html: renderMarkdownMathMarkup(normalizedLatex, true) }}
    />
  )
}

export const BlockMathRenderer = memo(BlockMathRendererBase)
