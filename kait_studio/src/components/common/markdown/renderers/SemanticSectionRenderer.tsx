import clsx from 'clsx'
import type { ReactNode } from 'react'
import type { SemanticMarkdownSectionSegment, SemanticSectionTone } from '../semanticSections'

function getSemanticSectionToneClassName(tone: SemanticSectionTone): string {
  const toneClasses: Record<SemanticSectionTone, string> = {
    planning: 'border-ide-border/65',
    verification: 'border-emerald-500/35',
    decision: 'border-violet-500/35',
    warning: 'border-amber-500/45',
    danger: 'border-rose-500/40',
    technical: 'border-sky-500/30',
    neutral: 'border-ide-border/60',
  }

  return toneClasses[tone]
}

function getSemanticSectionToneDotClassName(tone: SemanticSectionTone): string {
  const toneClasses: Record<SemanticSectionTone, string> = {
    planning: 'bg-ide-accent/70',
    verification: 'bg-emerald-500/75',
    decision: 'bg-violet-500/70',
    warning: 'bg-amber-500/80',
    danger: 'bg-rose-500/75',
    technical: 'bg-sky-500/70',
    neutral: 'bg-ide-muted/65',
  }

  return toneClasses[tone]
}

export function SemanticMarkdownSectionShell({
  segment,
  children,
}: {
  segment: SemanticMarkdownSectionSegment
  children: ReactNode
}) {
  return (
    <section
      className={clsx(
        'markdown-semantic-section my-3 border-y py-2.5',
        getSemanticSectionToneClassName(segment.tone)
      )}
      data-semantic-section={segment.tagName}
      aria-label={segment.label}
    >
      <div className="mb-2 flex items-center gap-2 text-[10px] font-medium uppercase tracking-[0.16em] text-ide-muted">
        <span
          aria-hidden="true"
          className={clsx('h-1.5 w-1.5 rounded-full', getSemanticSectionToneDotClassName(segment.tone))}
        />
        <span>{segment.label}</span>
      </div>
      <div className="markdown-semantic-section-body min-w-0 [&_.markdown-root>p:first-child]:mt-0 [&_.markdown-root>p:last-child]:mb-0">
        {children}
      </div>
    </section>
  )
}
