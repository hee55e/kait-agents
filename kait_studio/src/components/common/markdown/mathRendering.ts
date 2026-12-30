import katex from 'katex'
import 'katex/dist/katex.min.css'
import 'katex/contrib/mhchem'
import { MARKDOWN_CLASS_HOOKS } from './markdownClassHooks'

const KATEX_RENDER_OPTIONS = {
  output: 'htmlAndMathml' as const,
  strict: 'ignore' as const,
  throwOnError: false,
  trust: false,
}

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function joinClassNames(...values: Array<string | null | undefined | false>): string {
  return values.filter(Boolean).join(' ')
}

export function normalizeMarkdownMathLatex(latex: string): string {
  return String(latex || '').trim()
}

export function renderMarkdownMathMarkup(latex: string, displayMode = false): string {
  const normalizedLatex = normalizeMarkdownMathLatex(latex)
  if (!normalizedLatex) return ''

  try {
    return katex.renderToString(normalizedLatex, {
      ...KATEX_RENDER_OPTIONS,
      displayMode,
    })
  } catch {
    return `<span class="katex-error">${escapeHtml(normalizedLatex)}</span>`
  }
}

export function renderMarkdownMathElementHtml(
  latex: string,
  options: {
    displayMode?: boolean
    className?: string
  } = {}
): string {
  const normalizedLatex = normalizeMarkdownMathLatex(latex)
  if (!normalizedLatex) return ''

  const { displayMode = false, className } = options
  const tagName = displayMode ? 'div' : 'span'
  const wrapperClassName = joinClassNames(
    displayMode ? MARKDOWN_CLASS_HOOKS.mathBlock : MARKDOWN_CLASS_HOOKS.mathInline,
    className
  )

  return `<${tagName} class="${escapeHtml(wrapperClassName)}" data-md-math="${displayMode ? 'block' : 'inline'}" data-latex="${escapeHtml(normalizedLatex)}">${renderMarkdownMathMarkup(normalizedLatex, displayMode)}</${tagName}>`
}

export function getMarkdownMathMarkdownFromElement(element: Pick<HTMLElement, 'dataset'>): string | null {
  const mode = element.dataset.mdMath
  const latex = normalizeMarkdownMathLatex(element.dataset.latex || '')
  if (!latex) return null

  if (mode === 'block') {
    return `$$\n${latex}\n$$`
  }

  if (mode === 'inline') {
    return `$${latex}$`
  }

  return null
}
