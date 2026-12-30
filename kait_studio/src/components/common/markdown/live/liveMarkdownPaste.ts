import { parseInternalMarkdownHref } from '../markdownLinkSyntax'
import { getMarkdownMathMarkdownFromElement } from '../mathRendering'
import { normalizeMarkdown } from './liveMarkdownSourceTransforms'

const LIVE_CARET_MARKER = '@@KAIT_LIVE_CARET@@'

export function normalizeMarkdownPasteText(markdown: string): string {
  const normalized = normalizeMarkdown(markdown).replace(/\u00A0/g, ' ')
  if (!normalized) return ''

  const lines = normalized.split('\n')
  const output: string[] = []
  let blankRun = 0
  let inCodeFence = false
  let fenceMarker: '`' | '~' | null = null

  for (const rawLine of lines) {
    const fenceMatch = rawLine.match(/^\s*(`{3,}|~{3,})/)
    const isFenceLineForCurrentBlock = Boolean(
      fenceMatch
      && (!inCodeFence || fenceMatch[1][0] === fenceMarker)
    )

    if (inCodeFence) {
      output.push(rawLine)
      if (isFenceLineForCurrentBlock) {
        inCodeFence = false
        fenceMarker = null
      }
      continue
    }

    const line = rawLine.replace(/[ \t]+$/g, '')
    if (isFenceLineForCurrentBlock && fenceMatch) {
      if (output.length > 0) blankRun = 0
      output.push(line)
      inCodeFence = true
      fenceMarker = fenceMatch[1][0] as '`' | '~'
      continue
    }

    if (!line.trim()) {
      blankRun += 1
      if (output.length > 0 && blankRun <= 1) {
        output.push('')
      }
      continue
    }

    blankRun = 0
    output.push(line)
  }

  while (output.length > 0 && output[0] === '') output.shift()
  while (output.length > 0 && output[output.length - 1] === '') output.pop()

  return output.join('\n')
}

function prefixBlockquoteMarkdown(body: string): string {
  const normalized = body.trimEnd()
  if (!normalized) return '> \n\n'
  const quoted = normalized
    .split('\n')
    .map((line) => (line.trim().length > 0 ? `> ${line}` : '>'))
    .join('\n')
  return `${quoted}\n\n`
}

function getCodeFenceLanguage(element: HTMLElement): string {
  const dataLanguage = element.dataset.language?.trim()
  if (dataLanguage) return dataLanguage
  const code = element.querySelector('code')
  const className = code?.getAttribute('class') || ''
  const languageClass = className.split(/\s+/).find((part) => part.startsWith('language-'))
  return languageClass ? languageClass.replace(/^language-/, '') : ''
}

function inlineNodeToMarkdown(node: Node): string {
  if (node.nodeType === Node.TEXT_NODE) {
    return (node.textContent || '').replace(/\u00A0/g, ' ')
  }
  if (node.nodeType !== Node.ELEMENT_NODE) return ''

  const element = node as HTMLElement
  const mathMarkdown = getMarkdownMathMarkdownFromElement(element)
  const tagName = element.tagName.toUpperCase()
  if (mathMarkdown) return mathMarkdown
  if (element.dataset.liveCaret === 'true') return LIVE_CARET_MARKER
  const childrenMarkdown = Array.from(element.childNodes).map(inlineNodeToMarkdown).join('')

  if (tagName === 'BR') return '\n'
  if (tagName === 'STRONG' || tagName === 'B') return `**${childrenMarkdown}**`
  if (tagName === 'EM' || tagName === 'I') return `*${childrenMarkdown}*`
  if (tagName === 'S' || tagName === 'DEL') return `~~${childrenMarkdown}~~`
  if (tagName === 'CODE') return `\`${childrenMarkdown}\``
  if (tagName === 'INPUT' && (element as HTMLInputElement).type === 'checkbox') {
    return (element as HTMLInputElement).checked ? '[x] ' : '[ ] '
  }
  if (tagName === 'A') {
    const href = element.getAttribute('href') || ''
    const internalLink = parseInternalMarkdownHref(href)
    if (internalLink?.type === 'wiki') {
      return `[[${internalLink.value}]]`
    }
    if (internalLink?.type === 'tag') {
      return `#${internalLink.value}`
    }
    return `[${childrenMarkdown}](${href})`
  }
  if (tagName === 'SPAN' && element.dataset.tag) {
    return `#${element.dataset.tag}`
  }

  return childrenMarkdown
}

export function htmlToMarkdown(html: string): string {
  if (!html) return ''
  const parser = new DOMParser()
  const doc = parser.parseFromString(`<div>${html}</div>`, 'text/html')
  const root = doc.body.firstElementChild as HTMLElement | null
  if (!root) return ''

  const blockToMarkdown = (node: Node): string => {
    if (node.nodeType === Node.TEXT_NODE) {
      return (node.textContent || '').replace(/\u00A0/g, ' ')
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return ''

    const element = node as HTMLElement
    const mathMarkdown = getMarkdownMathMarkdownFromElement(element)
    const tagName = element.tagName.toUpperCase()

    if (mathMarkdown) {
      return element.dataset.mdMath === 'block' ? `${mathMarkdown}\n\n` : mathMarkdown
    }

    if (tagName === 'H1' || tagName === 'H2' || tagName === 'H3' || tagName === 'H4' || tagName === 'H5' || tagName === 'H6') {
      const level = Number(tagName.slice(1))
      const body = Array.from(element.childNodes).map(inlineNodeToMarkdown).join('')
      return `${'#'.repeat(level)} ${body}\n\n`
    }

    if (tagName === 'BLOCKQUOTE') {
      const body = Array.from(element.childNodes).map(blockToMarkdown).join('')
      return prefixBlockquoteMarkdown(body)
    }

    if (tagName === 'PRE') {
      const language = getCodeFenceLanguage(element)
      const codeText = element.textContent || ''
      return `\`\`\`${language}\n${codeText.replace(/\u00A0/g, ' ')}\n\`\`\`\n\n`
    }

    if (tagName === 'HR') {
      return '---\n\n'
    }

    if (tagName === 'UL' || tagName === 'OL') {
      const lines = Array.from(element.children)
        .filter((child) => child.tagName === 'LI')
        .map((li, index) => {
          const prefix = tagName === 'OL' ? `${index + 1}. ` : '- '
          const lineBody = Array.from(li.childNodes).map(inlineNodeToMarkdown).join('')
          return `${prefix}${lineBody}`
        })
      return `${lines.join('\n')}\n\n`
    }

    if (tagName === 'P' || tagName === 'DIV') {
      const body = Array.from(element.childNodes).map(inlineNodeToMarkdown).join('')
      const trimmed = body.trimEnd()
      if (!trimmed) return '\n'
      return `${trimmed}\n\n`
    }

    return `${Array.from(element.childNodes).map(blockToMarkdown).join('')}\n`
  }

  const markdown = Array.from(root.childNodes).map(blockToMarkdown).join('')
  return normalizeMarkdownPasteText(markdown)
}
