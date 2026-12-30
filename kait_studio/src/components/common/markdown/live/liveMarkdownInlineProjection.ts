import {
  HASH_TAG_PATTERN,
  LIVE_MARKDOWN_LINK_PATTERN,
  WIKI_LINK_PATTERN,
} from '../markdownLinkSyntax'
import { MARKDOWN_CLASS_HOOKS } from '../markdownClassHooks'
import { renderMarkdownMathElementHtml } from '../mathRendering'
import {
  injectLiveSelectionMarkerHtml,
  replaceLiveSelectionMarkersWithPlaceholders,
} from './liveMarkdownSelectionProjection'

export const LIVE_CARET_MARKER = '@@KAIT_LIVE_CARET@@'
export const LIVE_CARET_PLACEHOLDER = '__KAIT_LIVE_CARET__'

export type LiveMarkdownSyntaxVisibility = 'none' | 'ghost' | 'visible'

interface InlineMarkdownRenderOptions {
  preserveSyntaxGeometry?: boolean
  syntaxVisibility?: LiveMarkdownSyntaxVisibility
}

function createRenderedHtmlPlaceholderStore() {
  const renderedSegments: string[] = []

  return {
    restore(value: string): string {
      return renderedSegments.reduce(
        (currentValue, rendered, index) => currentValue.replaceAll(`@@KAIT_RENDERED_HTML_${index}@@`, rendered),
        value
      )
    },
    stash(rendered: string): string {
      const token = `@@KAIT_RENDERED_HTML_${renderedSegments.length}@@`
      renderedSegments.push(rendered)
      return token
    },
  }
}

export function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function prepareLiveEditorMarkerPlaceholders(value: string): string {
  return replaceLiveSelectionMarkersWithPlaceholders(
    value.replaceAll(LIVE_CARET_MARKER, LIVE_CARET_PLACEHOLDER)
  )
}

function injectLiveEditorMarkerHtml(input: string): string {
  return injectLiveSelectionMarkerHtml(injectLiveCaretMarkerHtml(input))
}

function escapeVisibleSyntaxText(value: string): string {
  return escapeHtml(prepareLiveEditorMarkerPlaceholders(value))
    .replace(/\*/g, '&#42;')
    .replace(/`/g, '&#96;')
    .replace(/\[/g, '&#91;')
    .replace(/\]/g, '&#93;')
    .replace(/\(/g, '&#40;')
    .replace(/\)/g, '&#41;')
    .replace(/\$/g, '&#36;')
    .replace(/~/g, '&#126;')
    .replace(/\\/g, '&#92;')
}

export function injectLiveCaretMarkerHtml(input: string): string {
  return input.replaceAll(
    LIVE_CARET_PLACEHOLDER,
    '<span data-live-caret="true" aria-hidden="true" class="inline-block w-0 align-text-bottom" style="border-left:2px solid var(--accent-primary);height:var(--md-live-caret-height, 1lh);margin-left:-1px;vertical-align:text-bottom"></span>'
  )
}

function getSyntaxGhostColumns(text: string): number {
  return text.replace(/\t/g, '    ').length
}

export function renderLiveSyntaxGhost(text: string): string {
  if (!text) return ''
  const columns = getSyntaxGhostColumns(text)
  return `<span data-live-syntax-ghost="true" data-live-syntax-collapsed="true" data-live-syntax-columns="${columns}" data-live-syntax-source-length="${text.length}" aria-hidden="true" class="inline-block w-0 select-none overflow-hidden whitespace-pre text-transparent" style="width:0"></span>`
}

export function renderLiveSyntaxVisible(text: string): string {
  if (!text) return ''
  const columns = getSyntaxGhostColumns(text)
  const html = escapeVisibleSyntaxText(text)
  return `<span data-live-syntax-visible="true" data-live-syntax-columns="${columns}" class="inline whitespace-pre select-none text-ide-muted/70">${injectLiveEditorMarkerHtml(html)}</span>`
}

export function renderVisibleLineHtml(text: string): string {
  if (!text.length) return '&nbsp;'
  const escaped = escapeHtml(prepareLiveEditorMarkerPlaceholders(text))
  return injectLiveEditorMarkerHtml(escaped)
}

export function renderGhostPrefixedHtml(prefix: string, bodyHtml: string): string {
  return `${renderLiveSyntaxGhost(prefix)}${bodyHtml || '&nbsp;'}`
}

export function renderGhostPrefixWithMarker(prefix: string, markerHtml: string, bodyHtml: string): string {
  return `<span class="relative mr-[0.38em] inline-flex min-w-[1.05em] items-center justify-center align-top">${renderLiveSyntaxGhost(prefix)}<span aria-hidden="true" class="pointer-events-none inline-flex items-center justify-center">${markerHtml}</span></span>${bodyHtml || '&nbsp;'}`
}

function resolveSyntaxVisibility(options: InlineMarkdownRenderOptions): LiveMarkdownSyntaxVisibility {
  if (options.syntaxVisibility) return options.syntaxVisibility
  return options.preserveSyntaxGeometry ? 'ghost' : 'none'
}

function renderSyntax(text: string, syntaxVisibility: LiveMarkdownSyntaxVisibility): string {
  if (syntaxVisibility === 'visible') return renderLiveSyntaxVisible(text)
  if (syntaxVisibility === 'ghost') return renderLiveSyntaxGhost(text)
  return ''
}

function renderDelimitedInlineHtml(
  openSyntax: string,
  bodyHtml: string,
  closeSyntax: string,
  openTag: string,
  closeTag: string,
  syntaxVisibility: LiveMarkdownSyntaxVisibility,
): string {
  return `${renderSyntax(openSyntax, syntaxVisibility)}${openTag}${bodyHtml}${closeTag}${renderSyntax(closeSyntax, syntaxVisibility)}`
}

export function convertInlineMarkdownToHtml(
  input: string,
  options: InlineMarkdownRenderOptions = {},
): string {
  const syntaxVisibility = resolveSyntaxVisibility(options)
  const placeholders = createRenderedHtmlPlaceholderStore()
  let html = escapeHtml(prepareLiveEditorMarkerPlaceholders(input))

  html = html.replace(
    WIKI_LINK_PATTERN,
    (_m, link: string, label?: string) => {
      const display = label || link
      const openSyntax = label ? `[[${link}|` : '[['
      return placeholders.stash(`${renderSyntax(openSyntax, syntaxVisibility)}<a href="#wiki:${encodeURIComponent(link)}" data-wiki-link="${escapeHtml(link)}" class="${MARKDOWN_CLASS_HOOKS.link} text-ide-accent underline decoration-ide-accent/35 underline-offset-2">${escapeHtml(display)}</a>${renderSyntax(']]', syntaxVisibility)}`)
    }
  )
  html = html.replace(
    LIVE_MARKDOWN_LINK_PATTERN,
    (_m, text: string, href: string) => placeholders.stash(`${renderSyntax('[', syntaxVisibility)}<a href="${escapeHtml(href)}" class="${MARKDOWN_CLASS_HOOKS.link} text-ide-accent underline decoration-ide-accent/35 underline-offset-2">${escapeHtml(text)}</a>${renderSyntax(`](${href})`, syntaxVisibility)}`)
  )
  html = html.replace(
    /`([^`\n]+)`/g,
    (_m, code: string) => placeholders.stash(renderDelimitedInlineHtml(
      '`',
      code,
      '`',
      `<code class="${MARKDOWN_CLASS_HOOKS.inlineCode} font-mono text-[0.92em] tracking-[-0.01em]">`,
      '</code>',
      syntaxVisibility,
    ))
  )
  html = html.replace(
    /\\\(([\s\S]+?)\\\)/g,
    (_m, latex: string) => placeholders.stash(renderDelimitedInlineHtml(
      '\\(',
      renderMarkdownMathElementHtml(latex, { displayMode: false }),
      '\\)',
      '',
      '',
      syntaxVisibility,
    ))
  )
  html = html.replace(
    /\$((?:\\\$|[^$\n])+)\$/g,
    (_m, latex: string) => placeholders.stash(renderDelimitedInlineHtml(
      '$',
      renderMarkdownMathElementHtml(latex, { displayMode: false }),
      '$',
      '',
      '',
      syntaxVisibility,
    ))
  )
  html = html.replace(/~~([^~\n]+)~~/g, (_m, text: string) => placeholders.stash(renderDelimitedInlineHtml('~~', text, '~~', '<s class="opacity-80">', '</s>', syntaxVisibility)))
  html = html.replace(/\*\*([^*\n]+)\*\*/g, (_m, text: string) => placeholders.stash(renderDelimitedInlineHtml('**', text, '**', '<strong class="font-semibold">', '</strong>', syntaxVisibility)))
  html = html.replace(/(^|[^*])\*([^*\n]+)\*/g, (_m, prefix: string, text: string) => (
    `${prefix}${placeholders.stash(renderDelimitedInlineHtml('*', text, '*', '<em class="italic">', '</em>', syntaxVisibility))}`
  ))
  html = html.replace(
    HASH_TAG_PATTERN,
    (_m, prefix: string, tag: string) => {
      const tagText = prepareLiveEditorMarkerPlaceholders(tag)
      const tagValue = tagText.replaceAll(LIVE_CARET_PLACEHOLDER, '')
      return `${prefix}${placeholders.stash(`<span data-tag="${escapeHtml(tagValue)}" class="${MARKDOWN_CLASS_HOOKS.hashtag} rounded px-0.5 text-ide-accent">#${injectLiveEditorMarkerHtml(escapeHtml(tagText))}</span>`)}`
    }
  )
  return injectLiveEditorMarkerHtml(placeholders.restore(html))
}
