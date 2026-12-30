import markdownThemeContractCss from './markdownThemeContract.css?raw'

export const MARKDOWN_THEME_CONTRACT_STYLE_ID = 'kait-markdown-theme-overrides'

export function compileMarkdownThemeContractCss(): string {
  return markdownThemeContractCss || ''
}

export function ensureMarkdownThemeContractStyle(): void {
  if (typeof document === 'undefined') return
  const existing = document.getElementById(MARKDOWN_THEME_CONTRACT_STYLE_ID) as HTMLStyleElement | null
  const css = compileMarkdownThemeContractCss()
  const style = existing ?? document.createElement('style')
  style.id = MARKDOWN_THEME_CONTRACT_STYLE_ID
  if (style.textContent !== css) {
    style.textContent = css
  }
  if (!existing) {
    document.head.appendChild(style)
  }
}
