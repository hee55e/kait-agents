import { useMemo, useRef, type KeyboardEvent } from 'react'
import { AlertCircle, CalendarDays, ChevronLeft, ChevronRight } from 'lucide-react'

import type { Trigger, TriggerStatus } from '../../api/client'
import { useTranslation } from '../../locales'
import {
  buildCalendarGridDates,
  toLocalDateKey,
  toMonthInputValue,
  type TriggerCalendarOccurrence,
  type TriggerCalendarProjection,
} from './triggerCalendar'

interface TriggerCalendarViewProps {
  month: Date
  selectedDateKey: string
  projection: TriggerCalendarProjection
  executionEnabled: boolean
  triggerStatuses: Record<string, TriggerStatus>
  onMonthChange: (value: string) => void
  onMonthStep: (delta: number) => void
  onToday: () => void
  onSelectDate: (dateKey: string) => void
  onOpenTrigger: (trigger: Trigger) => void
  resolveScheduleSummary: (trigger: Trigger, status?: TriggerStatus) => string | null
}

export default function TriggerCalendarView({
  month,
  selectedDateKey,
  projection,
  triggerStatuses,
  executionEnabled,
  onMonthChange,
  onMonthStep,
  onToday,
  onSelectDate,
  onOpenTrigger,
  resolveScheduleSummary,
}: TriggerCalendarViewProps) {
  const { t, locale } = useTranslation()
  const localeCode = locale === 'ko' ? 'ko-KR' : 'en-US'
  const gridDates = useMemo(() => buildCalendarGridDates(month), [month])
  const selectedOccurrences = projection.occurrencesByDate.get(selectedDateKey) || []
  const todayKey = toLocalDateKey(new Date())
  const weekdays = useMemo(() => {
    const formatter = new Intl.DateTimeFormat(localeCode, { weekday: 'short' })
    return Array.from({ length: 7 }, (_, day) => formatter.format(new Date(2026, 7, 2 + day)))
  }, [localeCode])
  const monthLabel = new Intl.DateTimeFormat(localeCode, { year: 'numeric', month: 'long' }).format(month)
  const selectedDate = (() => {
    const parsed = new Date(`${selectedDateKey}T00:00:00`)
    return Number.isNaN(parsed.getTime()) ? month : parsed
  })()
  const selectedDateLabel = new Intl.DateTimeFormat(localeCode, {
    month: 'long',
    day: 'numeric',
    weekday: 'short',
  }).format(selectedDate)

  const calendarRef = useRef<HTMLElement>(null)

  const focusCalendarDate = (dateKey: string) => {
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        calendarRef.current
          ?.querySelector<HTMLButtonElement>(`[data-calendar-date-key="${dateKey}"]`)
          ?.focus()
      })
    })
  }

  const handleDateKeyDown = (event: KeyboardEvent<HTMLButtonElement>, date: Date) => {
    const targetDate = new Date(date)
    const weekday = date.getDay()

    switch (event.key) {
      case 'ArrowLeft':
        targetDate.setDate(date.getDate() - 1)
        break
      case 'ArrowRight':
        targetDate.setDate(date.getDate() + 1)
        break
      case 'ArrowUp':
        targetDate.setDate(date.getDate() - 7)
        break
      case 'ArrowDown':
        targetDate.setDate(date.getDate() + 7)
        break
      case 'Home':
        targetDate.setDate(date.getDate() - weekday)
        break
      case 'End':
        targetDate.setDate(date.getDate() + (6 - weekday))
        break
      default:
        return
    }

    event.preventDefault()
    event.stopPropagation()
    const targetDateKey = toLocalDateKey(targetDate)
    if (toMonthInputValue(targetDate) !== toMonthInputValue(month)) {
      onMonthChange(toMonthInputValue(targetDate))
    }
    onSelectDate(targetDateKey)
    focusCalendarDate(targetDateKey)
  }

  const renderOccurrenceLabel = (occurrence: TriggerCalendarOccurrence): string => {
    const time = new Intl.DateTimeFormat(localeCode, { hour: '2-digit', minute: '2-digit' }).format(occurrence.occursAt)
    if (occurrence.occurrenceCount > 1) {
      return t('triggerPanel.calendar.occurrences', {
        count: occurrence.occurrenceCount,
        time,
      })
    }
    return time
  }

  return (
    <section
      ref={calendarRef}
      className="trigger-calendar-view"
      aria-label={t('triggerPanel.calendar.ariaLabel')}
      data-kait-shell-spatial-shortcuts="ignore"
    >
      {!executionEnabled && <div className="trigger-calendar-note">{t('triggerPanel.gate.calendar')}</div>}
      <div className="trigger-calendar-toolbar">
        <div className="trigger-calendar-nav-cluster">
          <button
            type="button"
            className="trigger-calendar-nav-btn"
            onClick={() => onMonthStep(-1)}
            aria-label={t('triggerPanel.calendar.previousMonth')}
          >
            <ChevronLeft size={16} />
          </button>
          <div className="trigger-calendar-month-control">
            <CalendarDays size={14} aria-hidden="true" />
            <span>{monthLabel}</span>
            <input
              type="month"
              value={toMonthInputValue(month)}
              onChange={(event) => onMonthChange(event.target.value)}
              aria-label={t('triggerPanel.calendar.chooseMonth')}
            />
          </div>
          <button
            type="button"
            className="trigger-calendar-nav-btn"
            onClick={() => onMonthStep(1)}
            aria-label={t('triggerPanel.calendar.nextMonth')}
          >
            <ChevronRight size={16} />
          </button>
        </div>
        <button type="button" className="trigger-calendar-today-btn" onClick={onToday}>
          {t('triggerPanel.calendar.today')}
        </button>
      </div>

      <div className="trigger-calendar-surface">
        <div className="trigger-calendar-weekdays" aria-hidden="true">
          {weekdays.map((weekday) => <span key={weekday}>{weekday}</span>)}
        </div>
        <div className="trigger-calendar-grid">
          {gridDates.map((date) => {
            const dateKey = toLocalDateKey(date)
            const occurrences = projection.occurrencesByDate.get(dateKey) || []
            const inDisplayedMonth = date.getMonth() === month.getMonth() && date.getFullYear() === month.getFullYear()
            const isToday = dateKey === todayKey
            const isSelected = dateKey === selectedDateKey
            const visibleOccurrences = occurrences.slice(0, 2)
            const hiddenCount = Math.max(0, occurrences.length - visibleOccurrences.length)
            return (
              <button
                key={dateKey}
                type="button"
                className={[
                  'trigger-calendar-day',
                  inDisplayedMonth ? '' : 'is-outside',
                  isToday ? 'is-today' : '',
                  isSelected ? 'is-selected' : '',
                  occurrences.length > 0 ? 'has-events' : '',
                ].filter(Boolean).join(' ')}
                onClick={() => {
                  if (!inDisplayedMonth) onMonthChange(toMonthInputValue(date))
                  onSelectDate(dateKey)
                }}

                onKeyDown={(event) => handleDateKeyDown(event, date)}
                data-calendar-date-key={dateKey}
                tabIndex={isSelected ? 0 : -1}
                aria-pressed={isSelected}

                aria-current={isToday ? 'date' : undefined}
                aria-label={t('triggerPanel.calendar.dateAria', {
                  date: new Intl.DateTimeFormat(localeCode, { year: 'numeric', month: 'long', day: 'numeric' }).format(date),
                  count: occurrences.length,
                })}
              >
                <span className="trigger-calendar-day-number">{date.getDate()}</span>
                <span className="trigger-calendar-day-events" aria-hidden="true">
                  {visibleOccurrences.map((occurrence) => (
                    <span
                      key={occurrence.trigger.trigger_id}
                      className={`trigger-calendar-event ${!executionEnabled || triggerStatuses[occurrence.trigger.trigger_id]?.enabled === false || occurrence.trigger.enabled === false ? 'is-disabled' : ''}`}
                    >
                      <span className="trigger-calendar-event-time">{renderOccurrenceLabel(occurrence)}</span>
                      <span className="trigger-calendar-event-name">{occurrence.trigger.trigger_id}</span>
                    </span>
                  ))}
                  {hiddenCount > 0 && (
                    <span className="trigger-calendar-more">{t('triggerPanel.calendar.more', { count: hiddenCount })}</span>
                  )}
                </span>
              </button>
            )
          })}
        </div>
      </div>

      <div className="trigger-calendar-agenda">
        <div className="trigger-calendar-agenda-header">
          <div>
            <div className="trigger-calendar-agenda-title">{selectedDateLabel}</div>
            <div className="trigger-calendar-agenda-count">
              {t('triggerPanel.calendar.agendaCount', { count: selectedOccurrences.length })}
            </div>
          </div>
        </div>
        {selectedOccurrences.length > 0 ? (
          <div className="trigger-calendar-agenda-list">
            {selectedOccurrences.map((occurrence) => {
              const status = triggerStatuses[occurrence.trigger.trigger_id]
              const enabled = executionEnabled && (status?.enabled ?? occurrence.trigger.enabled !== false)
              return (
                <button
                  key={occurrence.trigger.trigger_id}
                  type="button"
                  className={`trigger-calendar-agenda-item ${enabled ? '' : 'is-disabled'}`}
                  onClick={() => onOpenTrigger(occurrence.trigger)}
                >
                  <span className="trigger-calendar-agenda-time">{renderOccurrenceLabel(occurrence)}</span>
                  <span className="trigger-calendar-agenda-copy">
                    <span className="trigger-calendar-agenda-name">{occurrence.trigger.trigger_id}</span>
                    <span className="trigger-calendar-agenda-summary">
                      {resolveScheduleSummary(occurrence.trigger, status) || t('triggerPanel.calendar.scheduleFallback')}
                    </span>
                  </span>
                  <ChevronRight size={15} aria-hidden="true" />
                </button>
              )
            })}
          </div>
        ) : (
          <div className="trigger-calendar-agenda-empty">{t('triggerPanel.calendar.emptyDay')}</div>
        )}
      </div>

      {(projection.unprojectedTriggers.length > 0 || projection.partialTriggerIds.size > 0) && (
        <div className="trigger-calendar-note">
          <AlertCircle size={14} />
          <span>
            {t('triggerPanel.calendar.projectionNote', {
              count: projection.unprojectedTriggers.length + projection.partialTriggerIds.size,
            })}
          </span>
        </div>
      )}
    </section>
  )
}
