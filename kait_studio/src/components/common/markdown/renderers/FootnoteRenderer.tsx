import clsx from 'clsx'
import type { ReactNode } from 'react'

export interface FootnoteSectionItem {
  id: string
  index: number
  content: ReactNode[]
}

interface FootnoteReferenceProps {
  id: string
  index: number
  className?: string
}

interface FootnotesSectionProps {
  items: FootnoteSectionItem[]
  className?: string
}

const toFragmentId = (rawId: string): string => {
  const normalized = rawId.trim().toLowerCase().replace(/[^a-z0-9_-]+/g, '-')
  return normalized || 'footnote'
}

export function FootnoteReference({ id, index, className = '' }: FootnoteReferenceProps) {
  const fragmentId = toFragmentId(id)

  return (
    <sup className={clsx('mx-0.5 align-super text-[0.75em]', className)}>
      <a
        id={`fnref-${fragmentId}-${index}`}
        href={`#fn-${fragmentId}`}
        className="text-ide-accent hover:underline"
      >
        [{index}]
      </a>
    </sup>
  )
}

export function FootnotesSection({ items, className = '' }: FootnotesSectionProps) {
  if (!items.length) return null

  return (
    <section className={clsx('mt-6 border-t border-ide-border pt-3', className)}>
      <h4 className="mb-2 text-xs font-semibold tracking-wide text-ide-muted uppercase">Footnotes</h4>
      <ol className="ml-5 list-decimal space-y-1 text-sm text-ide-text">
        {items.map((item) => {
          const fragmentId = toFragmentId(item.id)

          return (
            <li key={`fn-item-${fragmentId}-${item.index}`} id={`fn-${fragmentId}`}>
              <span>{item.content}</span>{' '}
              <a
                href={`#fnref-${fragmentId}-${item.index}`}
                className="text-ide-accent hover:underline"
                aria-label={`Back to reference ${item.index}`}
              >
                ↩
              </a>
            </li>
          )
        })}
      </ol>
    </section>
  )
}
