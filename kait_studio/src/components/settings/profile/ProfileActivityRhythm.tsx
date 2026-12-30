import clsx from 'clsx'
import { useTranslation } from '../../../locales'
import type { ProfileActivityDay } from './profileMetricsTypes'

const LEVEL_CLASS: Record<ProfileActivityDay['level'], string> = {
  // Level 0 must still be visible: an empty day is information, and a transparent
  // cell reads as a missing cell. `bg-ide-bg-secondary` is not a defined token
  // (the scale is bg/sidebar/panel/elevated/surface), so it painted nothing.
  0: 'bg-ide-border/45',
  // Opacity steps must stay on Tailwind's 5-point scale (0,5,10,...,35,40,45,...).
  // `/38` is not in that scale, so the class is never generated and the cell renders
  // fully transparent — six days silently disappeared before this was measured.
  1: 'bg-ide-accent/20',
  2: 'bg-ide-accent/40',
  3: 'bg-ide-accent/60',
  4: 'bg-ide-accent/85',
}

interface ProfileActivityRhythmProps {
  days: ProfileActivityDay[]
}

export default function ProfileActivityRhythm({ days }: ProfileActivityRhythmProps) {
  const { t } = useTranslation()
  if (days.length === 0) return null

  const first = days[0]
  const last = days[days.length - 1]
  const total = days.reduce((sum, day) => sum + day.value, 0)

  // One cell per day across the full width. A 7-row calendar would collapse 30 days
  // into five narrow columns and leave most of the panel empty, so the series reads
  // as a single rhythm strip: every day gets the same width and the span is labelled
  // underneath. No enclosing card — the heading and the strip are the whole section.
  //
  // Cell weight is measured from the reference, not guessed. Its activity block is a
  // 52-column x 7-row YEAR calendar: 7x7px cells with 2-3px gaps. We have 30 days, so
  // the grid shape cannot be copied — only the cell weight can. Scaling 7px from the
  // reference's 497px block to our 897px block gives ~12px, which is what these cells
  // are.
  //
  // The cells are fixed-weight 12px squares, spread edge to edge, instead of filling the
  // width as equal fractions. Filling the width forces each cell to 26px (897/30 minus
  // gaps), and a 26px square is the "too thick" strip the Owner pointed at. A fixed
  // small cell keeps the reference's weight; `justify-between` keeps the strip spanning
  // the full width so the date labels underneath still line up with it.
  //
  // `flex-1 max-w-3` is what makes that safe at both ends: on the desktop panel the cells
  // grow to the 12px cap and the leftover space becomes gap, while on a 390px phone the
  // same 30 cells shrink instead of overflowing the panel. `shrink-0 w-3` overflowed
  // there (30 x 12px = 360px against a 358px panel).
  return (
    <section className="min-w-0">
      <div className="flex items-baseline justify-between gap-4">
        <h3 className="text-[15px] font-semibold text-ide-text">
          {t('userSettings.profile.activity.title')}
        </h3>
        <div className="flex shrink-0 items-center gap-1.5 text-[11px] text-ide-muted">
          <span>{t('userSettings.profile.activity.less')}</span>
          {[0, 1, 2, 3, 4].map((level) => (
            <span key={level} className={clsx('aspect-square w-3 rounded-[3px]', LEVEL_CLASS[level as ProfileActivityDay['level']])} />
          ))}
          <span>{t('userSettings.profile.activity.more')}</span>
        </div>
      </div>

      <div className="mt-3 flex justify-between gap-1">
        {days.map((day) => (
          <span
            key={day.key}
            title={day.label}
            aria-label={day.label}
            className={clsx('aspect-square min-w-0 max-w-3 flex-1 rounded-[3px] transition-opacity hover:opacity-80', LEVEL_CLASS[day.level])}
          />
        ))}
      </div>

      <div className="mt-2 flex items-baseline justify-between gap-4 text-[11px] text-ide-muted">
        <span className="truncate tabular-nums">{first.date}</span>
        <span className="truncate tabular-nums">{t('userSettings.profile.activity.total', { count: total })}</span>
        <span className="truncate tabular-nums">{last.date}</span>
      </div>
    </section>
  )
}
