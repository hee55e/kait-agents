import {
  getMarkdownHeadingHook,
  MARKDOWN_CLASS_HOOKS,
} from './markdownClassHooks'

export const MARKDOWN_CUSTOM_PROFILE_STORAGE_KEY = 'kait-markdown-custom-profiles'
export const MARKDOWN_CUSTOM_PROFILE_STYLE_TAG_ID = 'kait-markdown-custom-profile-style'
export const MARKDOWN_CUSTOM_PROFILE_SCOPE_PLACEHOLDER = '.custom-markdown'
export const MARKDOWN_CUSTOM_PROFILE_VERSION = 1

export const MARKDOWN_PROFILE_VARIABLE_DEFINITIONS = [
  { name: '--md-text-primary', label: 'Primary Text', placeholder: 'var(--text-primary)' },
  { name: '--md-text-secondary', label: 'Secondary Text', placeholder: 'var(--text-muted)' },
  { name: '--md-accent', label: 'Accent', placeholder: '#60a5fa' },
  { name: '--md-link', label: 'Link Color', placeholder: 'var(--md-accent)' },
  { name: '--md-hashtag', label: 'Hashtag Color', placeholder: 'var(--md-accent)' },
  { name: '--md-bg-code', label: 'Code Background', placeholder: 'rgba(15, 23, 42, 0.78)' },
] as const

export type MarkdownProfileVariableName = (typeof MARKDOWN_PROFILE_VARIABLE_DEFINITIONS)[number]['name']

export type MarkdownProfileSelectorTarget =
  | 'root'
  | 'h1'
  | 'h2'
  | 'h3'
  | 'h4'
  | 'h5'
  | 'h6'
  | 'p'
  | 'link'
  | 'hashtag'
  | 'inlineCode'
  | 'blockquote'
  | 'hr'
  | 'ul'
  | 'ol'
  | 'li'
  | 'taskList'
  | 'taskItem'
  | 'checkbox'
  | 'codeBlockContainer'
  | 'codeBlockHeader'
  | 'codeBlockLanguage'
  | 'codeBlockCopyButton'
  | 'codeBlockPre'
  | 'codeBlockCode'
  | 'tableContainer'
  | 'table'
  | 'tableBody'
  | 'tableHead'
  | 'tableHeader'
  | 'tableRow'
  | 'tableCell'

export interface MarkdownCustomProfileRule {
  cssText: string
  id: string
  target: MarkdownProfileSelectorTarget
}

export interface MarkdownCustomProfile {
  createdAt: string
  customCss: string
  description: string
  id: string
  name: string
  selectorRules: MarkdownCustomProfileRule[]
  updatedAt: string
  variables: Partial<Record<MarkdownProfileVariableName, string>>
  version: number
}

export interface MarkdownProfileSelectorOption {
  description: string
  label: string
  value: MarkdownProfileSelectorTarget
}

export const MARKDOWN_PROFILE_SELECTOR_OPTIONS: MarkdownProfileSelectorOption[] = [
  { value: 'root', label: 'Root Container', description: '.markdown-content / live root' },
  { value: 'h1', label: 'Heading 1', description: '.markdown-h1' },
  { value: 'h2', label: 'Heading 2', description: '.markdown-h2' },
  { value: 'h3', label: 'Heading 3', description: '.markdown-h3' },
  { value: 'h4', label: 'Heading 4', description: '.markdown-h4' },
  { value: 'h5', label: 'Heading 5', description: '.markdown-h5' },
  { value: 'h6', label: 'Heading 6', description: '.markdown-h6' },
  { value: 'p', label: 'Paragraph', description: '.markdown-p' },
  { value: 'link', label: 'Link', description: '.markdown-link' },
  { value: 'hashtag', label: 'Hashtag', description: '.markdown-hashtag' },
  { value: 'inlineCode', label: 'Inline Code', description: '.markdown-inline-code' },
  { value: 'blockquote', label: 'Blockquote', description: '.markdown-blockquote' },
  { value: 'hr', label: 'Rule', description: '.markdown-hr' },
  { value: 'ul', label: 'Bullet List', description: '.markdown-ul' },
  { value: 'ol', label: 'Ordered List', description: '.markdown-ol' },
  { value: 'li', label: 'List Item', description: '.markdown-li' },
  { value: 'taskList', label: 'Task List', description: '.markdown-task-list' },
  { value: 'taskItem', label: 'Task Item', description: '.markdown-task-item' },
  { value: 'checkbox', label: 'Checkbox', description: '.markdown-checkbox' },
  { value: 'codeBlockContainer', label: 'Code Block', description: '.markdown-code-block-container' },
  { value: 'codeBlockHeader', label: 'Code Header', description: '.markdown-code-block-header' },
  { value: 'codeBlockLanguage', label: 'Code Language', description: '.markdown-code-block-language' },
  { value: 'codeBlockCopyButton', label: 'Copy Button', description: '.markdown-code-block-copy-btn' },
  { value: 'codeBlockPre', label: 'Code Pre', description: '.markdown-code-block-pre' },
  { value: 'codeBlockCode', label: 'Code Body', description: '.markdown-code-block-code' },
  { value: 'tableContainer', label: 'Table Container', description: '.markdown-table-container' },
  { value: 'table', label: 'Table', description: '.markdown-table' },
  { value: 'tableBody', label: 'Table Body', description: '.markdown-tbody' },
  { value: 'tableHead', label: 'Table Head', description: '.markdown-thead' },
  { value: 'tableHeader', label: 'Table Header', description: '.markdown-th' },
  { value: 'tableRow', label: 'Table Row', description: '.markdown-tr' },
  { value: 'tableCell', label: 'Table Cell', description: '.markdown-td' },
]

const MARKDOWN_PROFILE_SELECTOR_TARGETS = new Set<MarkdownProfileSelectorTarget>(
  MARKDOWN_PROFILE_SELECTOR_OPTIONS.map((option) => option.value)
)

function createProfileId(): string {
  const generated = globalThis.crypto?.randomUUID?.()
    ?? `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
  return `mdp-${generated.replace(/[^a-z0-9_-]+/gi, '-')}`
}

function createRuleId(): string {
  return `rule-${Math.random().toString(36).slice(2, 10)}`
}

function normalizeVariables(
  input: unknown
): Partial<Record<MarkdownProfileVariableName, string>> {
  const next: Partial<Record<MarkdownProfileVariableName, string>> = {}
  if (!input || typeof input !== 'object') return next

  for (const definition of MARKDOWN_PROFILE_VARIABLE_DEFINITIONS) {
    const rawValue = (input as Record<string, unknown>)[definition.name]
    if (typeof rawValue === 'string' && rawValue.trim()) {
      next[definition.name] = rawValue.trim()
    }
  }
  return next
}

export function createMarkdownCustomProfileRule(
  target: MarkdownProfileSelectorTarget = 'p',
  cssText: string = ''
): MarkdownCustomProfileRule {
  return {
    cssText,
    id: createRuleId(),
    target,
  }
}

export function createMarkdownCustomProfile(
  partial: Partial<MarkdownCustomProfile> = {}
): MarkdownCustomProfile {
  const now = new Date().toISOString()
  return normalizeMarkdownCustomProfile({
    createdAt: now,
    customCss: '',
    description: '',
    id: createProfileId(),
    name: 'New Markdown Profile',
    selectorRules: [],
    updatedAt: now,
    variables: {},
    version: MARKDOWN_CUSTOM_PROFILE_VERSION,
    ...partial,
  })
}

export function normalizeMarkdownCustomProfile(input: unknown): MarkdownCustomProfile {
  const source = (input && typeof input === 'object') ? input as Record<string, unknown> : {}
  const now = new Date().toISOString()
  const selectorRules = Array.isArray(source.selectorRules)
    ? source.selectorRules
        .map((rule) => {
          if (!rule || typeof rule !== 'object') return null
          const candidate = rule as Record<string, unknown>
          const target = typeof candidate.target === 'string' ? candidate.target as MarkdownProfileSelectorTarget : 'p'
          if (!MARKDOWN_PROFILE_SELECTOR_TARGETS.has(target)) return null
          return {
            cssText: typeof candidate.cssText === 'string' ? candidate.cssText : '',
            id: typeof candidate.id === 'string' && candidate.id.trim() ? candidate.id : createRuleId(),
            target,
          }
        })
        .filter((rule): rule is MarkdownCustomProfileRule => Boolean(rule))
    : []

  return {
    createdAt: typeof source.createdAt === 'string' && source.createdAt ? source.createdAt : now,
    customCss: typeof source.customCss === 'string' ? source.customCss : '',
    description: typeof source.description === 'string' ? source.description : '',
    id: typeof source.id === 'string' && source.id.trim() ? source.id : createProfileId(),
    name: typeof source.name === 'string' && source.name.trim() ? source.name.trim() : 'New Markdown Profile',
    selectorRules,
    updatedAt: typeof source.updatedAt === 'string' && source.updatedAt ? source.updatedAt : now,
    variables: normalizeVariables(source.variables),
    version: MARKDOWN_CUSTOM_PROFILE_VERSION,
  }
}

export function getMarkdownCustomProfileScopeClass(profileId: string): string {
  const normalized = String(profileId || '')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
  return `markdown-profile-${normalized || 'default'}`
}

function getScopedSelector(
  target: MarkdownProfileSelectorTarget,
  scopeSelector: string
): string {
  switch (target) {
    case 'root':
      return scopeSelector
    case 'h1':
      return `${scopeSelector} .${getMarkdownHeadingHook(1)}`
    case 'h2':
      return `${scopeSelector} .${getMarkdownHeadingHook(2)}`
    case 'h3':
      return `${scopeSelector} .${getMarkdownHeadingHook(3)}`
    case 'h4':
      return `${scopeSelector} .${getMarkdownHeadingHook(4)}`
    case 'h5':
      return `${scopeSelector} .${getMarkdownHeadingHook(5)}`
    case 'h6':
      return `${scopeSelector} .${getMarkdownHeadingHook(6)}`
    case 'p':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.p}`
    case 'link':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.link}`
    case 'hashtag':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.hashtag}`
    case 'inlineCode':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.inlineCode}`
    case 'blockquote':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.blockquote}`
    case 'hr':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.hr}`
    case 'ul':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.ul}`
    case 'ol':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.ol}`
    case 'li':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.li}`
    case 'taskList':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.taskList}`
    case 'taskItem':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.taskItem}`
    case 'checkbox':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.checkbox}`
    case 'codeBlockContainer':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.codeBlockContainer}`
    case 'codeBlockHeader':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.codeBlockHeader}`
    case 'codeBlockLanguage':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.codeBlockLanguage}`
    case 'codeBlockCopyButton':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.codeBlockCopyButton}`
    case 'codeBlockPre':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.codeBlockPre}`
    case 'codeBlockCode':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.codeBlockCode}`
    case 'tableContainer':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.tableContainer}`
    case 'table':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.table}`
    case 'tableBody':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.tableBody}`
    case 'tableHead':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.tableHead}`
    case 'tableHeader':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.tableHeader}`
    case 'tableRow':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.tableRow}`
    case 'tableCell':
      return `${scopeSelector} .${MARKDOWN_CLASS_HOOKS.tableCell}`
  }
}

function indentCss(text: string): string {
  return text
    .trim()
    .split('\n')
    .map((line) => `  ${line.trimEnd()}`)
    .join('\n')
}

export function markdownCustomCssNeedsScopePlaceholder(customCss: string): boolean {
  const normalized = customCss.trim()
  if (!normalized || !normalized.includes('{')) return false
  return !normalized.includes(MARKDOWN_CUSTOM_PROFILE_SCOPE_PLACEHOLDER)
    && !normalized.includes(':scope')
}

function scopeCustomCss(customCss: string, scopeSelector: string): string {
  const normalized = customCss.trim()
  if (!normalized) return ''

  if (!normalized.includes('{')) {
    return `${scopeSelector} {\n${indentCss(normalized)}\n}`
  }

  if (markdownCustomCssNeedsScopePlaceholder(normalized)) {
    return ''
  }

  return normalized
    .replaceAll(MARKDOWN_CUSTOM_PROFILE_SCOPE_PLACEHOLDER, scopeSelector)
    .replaceAll(':scope', scopeSelector)
}

export function compileMarkdownCustomProfileCss(profile: MarkdownCustomProfile): string {
  const scopeSelector = `.${getMarkdownCustomProfileScopeClass(profile.id)}`
  const blocks: string[] = []

  const variableLines = MARKDOWN_PROFILE_VARIABLE_DEFINITIONS
    .map((definition) => {
      const value = profile.variables[definition.name]
      return value ? `  ${definition.name}: ${value};` : null
    })
    .filter((line): line is string => Boolean(line))

  if (variableLines.length > 0) {
    blocks.push(`${scopeSelector} {\n${variableLines.join('\n')}\n}`)
  }

  for (const rule of profile.selectorRules) {
    const cssText = rule.cssText.trim()
    if (!cssText) continue
    blocks.push(`${getScopedSelector(rule.target, scopeSelector)} {\n${indentCss(cssText)}\n}`)
  }

  const customCssBlock = scopeCustomCss(profile.customCss, scopeSelector)
  if (customCssBlock) {
    blocks.push(customCssBlock)
  }

  return blocks.join('\n\n')
}

export function ensureMarkdownCustomProfileStyle(
  profile: MarkdownCustomProfile | null | undefined
): void {
  if (typeof document === 'undefined') return
  const existing = document.getElementById(MARKDOWN_CUSTOM_PROFILE_STYLE_TAG_ID) as HTMLStyleElement | null

  if (!profile) {
    existing?.remove()
    return
  }

  const css = compileMarkdownCustomProfileCss(profile)
  if (!css) {
    existing?.remove()
    return
  }

  const style = existing ?? document.createElement('style')
  style.id = MARKDOWN_CUSTOM_PROFILE_STYLE_TAG_ID
  if (style.textContent !== css) {
    style.textContent = css
  }
  if (!existing) {
    document.head.appendChild(style)
  }
}
