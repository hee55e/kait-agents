import type { ReactNode } from 'react'

interface VoiceSectionCardProps {
  title: ReactNode
  description?: ReactNode
  children: ReactNode
}

/**
 * A voice settings section.
 *
 * The reference settings page has no card, no icon chip, no eyebrow label and
 * no status badges — only a plain section label followed by rows where the
 * label sits on the left and the control on the right. Everything that used to
 * live in this header (icon box, uppercase eyebrow, model/env pills) was
 * decoration that pushed the page away from that language, and the pills
 * repeated values already visible in the rows below.
 */
export default function VoiceSectionCard({
  title,
  description,
  children,
}: VoiceSectionCardProps) {
  return (
    <section className="space-y-1">
      <div className="pb-1">
        <h3 className="text-sm font-medium text-ide-text">{title}</h3>
        {description ? (
          <p className="mt-1 max-w-[70ch] text-xs leading-5 text-ide-muted">{description}</p>
        ) : null}
      </div>
      {children}
    </section>
  )
}
