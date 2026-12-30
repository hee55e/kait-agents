import { renderMarkdownMathElementHtml } from '../mathRendering'
import { renderLiveSyntaxGhost } from './liveMarkdownInlineProjection'
export { renderLiveTableBlockHtml, renderLiveTableLineHtml } from './liveMarkdownTableHtml'


export function renderLiveDisplayMathHtml(latex: string, rawLine: string): string {
  return [
    renderLiveSyntaxGhost(rawLine),
    `<span class="md-live-math-shell" data-md-live-display-math="true">${renderMarkdownMathElementHtml(latex, { displayMode: true })}</span>`,
  ].join('')
}

export function renderLiveCollapsedBlockSourceHtml(rawLine: string): string {
  return `${renderLiveSyntaxGhost(rawLine)}<span class="md-live-block-source-spacer" aria-hidden="true">&nbsp;</span>`
}
