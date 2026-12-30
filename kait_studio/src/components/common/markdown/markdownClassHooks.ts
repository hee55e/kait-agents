import clsx from 'clsx'

export const MARKDOWN_CLASS_HOOKS = {
  blockquote: 'markdown-blockquote',
  checkbox: 'markdown-checkbox',
  codeBlockCode: 'markdown-code-block-code',
  codeBlockContainer: 'markdown-code-block-container',
  codeBlockCopyButton: 'markdown-code-block-copy-btn',
  codeBlockHeader: 'markdown-code-block-header',
  codeBlockLanguage: 'markdown-code-block-language',
  codeBlockPreviewButton: 'markdown-code-block-preview-btn',
  codeBlockRunButton: 'markdown-code-block-run-btn',
  codeBlockPre: 'markdown-code-block-pre',
  hr: 'markdown-hr',
  inlineCode: 'markdown-inline-code',
  li: 'markdown-li',
  link: 'markdown-link',
  liveRoot: 'markdown-live-root',
  mathBlock: 'markdown-block-math',
  mathInline: 'markdown-inline-math',
  /** Utterance boundary between message units. A surface may restyle or hide it. */
  messageBreak: 'markdown-message-break',
  ol: 'markdown-ol',
  p: 'markdown-p',
  root: 'markdown-content',
  table: 'markdown-table',
  tableBody: 'markdown-tbody',
  tableCell: 'markdown-td',
  tableContainer: 'markdown-table-container',
  tableHead: 'markdown-thead',
  tableHeader: 'markdown-th',
  tableRow: 'markdown-tr',
  taskItem: 'markdown-task-item',
  taskList: 'markdown-task-list',
  ul: 'markdown-ul',
  hashtag: 'markdown-hashtag',
} as const

export function getMarkdownHeadingHook(level: number): string {
  const safeLevel = Math.max(1, Math.min(6, Math.trunc(level || 1)))
  return `markdown-h${safeLevel}`
}

export function getMarkdownHeadingClassName(level: number, className?: string): string {
  const toneClass: Record<number, string> = {
    1: 'text-[1.22rem] font-semibold leading-[1.28] tracking-[-0.014em] border-b border-ide-border/45 pb-0.5',
    2: 'text-[1.08rem] font-semibold leading-[1.26] tracking-[-0.01em] border-b border-ide-border/35 pb-0.5',
    3: 'text-[0.98rem] font-semibold leading-[1.22]',
    4: 'text-[0.92rem] font-semibold leading-[1.2]',
    5: 'text-[0.86rem] font-medium leading-[1.18] text-ide-text/95',
    6: 'text-[0.8rem] font-medium leading-[1.18] text-ide-muted',
  }

  return clsx(
    getMarkdownHeadingHook(level),
    'text-ide-text my-1.5',
    toneClass[Math.max(1, Math.min(6, level))],
    className,
  )
}

export function getMarkdownLanguageHook(language: string | null | undefined): string | null {
  const normalized = String(language || '')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_+-]+/g, '-')
  return normalized ? `language-${normalized}` : null
}
