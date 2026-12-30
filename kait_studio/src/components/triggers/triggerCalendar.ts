import type { Trigger, TriggerStatus } from '../../api/client'
import { normalizeTrigger } from './triggerSchema'
import {
  readRegistrationNextRun,
  parseTriggerCron,
  parseExactInteger,
  matchCronCalendarDate,
  isValidTimeZone,
  getZonedParts,
  zonedDateTimeToDate,
} from './triggerScheduleModel'

const DAY_MS = 86_400_000
const MAX_INTERVAL_OCCURRENCES = 20_000

export interface TriggerCalendarOccurrence {
  trigger: Trigger
  dateKey: string
  occursAt: Date
  occurrenceCount: number
  grouped: boolean
  projection: 'full' | 'next-only'
}

export interface TriggerCalendarProjection {
  occurrencesByDate: Map<string, TriggerCalendarOccurrence[]>
  unprojectedTriggers: Trigger[]
  partialTriggerIds: Set<string>
}

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

export const toLocalDateKey = (date: Date): string => {
  const year = date.getFullYear()
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

export const toMonthInputValue = (date: Date): string => {
  const year = date.getFullYear()
  const month = String(date.getMonth() + 1).padStart(2, '0')
  return `${year}-${month}`
}

export const fromMonthInputValue = (value: string): Date | null => {
  const match = /^(\d{4})-(\d{2})$/.exec(value.trim())
  if (!match) return null
  const year = Number(match[1])
  const month = Number(match[2])
  if (!Number.isInteger(year) || month < 1 || month > 12) return null
  return new Date(year, month - 1, 1)
}

export const shiftCalendarMonth = (month: Date, delta: number): Date => (
  new Date(month.getFullYear(), month.getMonth() + delta, 1)
)

export const buildCalendarGridDates = (month: Date): Date[] => {
  const first = new Date(month.getFullYear(), month.getMonth(), 1)
  const gridStart = new Date(first)
  gridStart.setDate(first.getDate() - first.getDay())
  return Array.from({ length: 42 }, (_, index) => {
    const date = new Date(gridStart)
    date.setDate(gridStart.getDate() + index)
    return date
  })
}

const addOccurrence = (
  map: Map<string, TriggerCalendarOccurrence[]>,
  occurrence: TriggerCalendarOccurrence
): void => {
  const existing = map.get(occurrence.dateKey)
  if (existing) {
    const sameTrigger = existing.find((item) => item.trigger.trigger_id === occurrence.trigger.trigger_id)
    if (sameTrigger) {
      sameTrigger.occurrenceCount += occurrence.occurrenceCount
      sameTrigger.grouped = sameTrigger.grouped || occurrence.grouped || sameTrigger.occurrenceCount > 1
      if (occurrence.occursAt.getTime() < sameTrigger.occursAt.getTime()) {
        sameTrigger.occursAt = occurrence.occursAt
      }
      if (occurrence.projection === 'next-only') sameTrigger.projection = 'next-only'
      return
    }
    existing.push(occurrence)
    return
  }
  map.set(occurrence.dateKey, [occurrence])
}

const projectSimpleCron = (
  trigger: Trigger,
  displayedMonth: Date,
  map: Map<string, TriggerCalendarOccurrence[]>
): boolean => {
  const normalized = normalizeTrigger(trigger)
  const expression = normalizeText(normalized.config.cron)
  const parts = parseTriggerCron(expression)
  if (!parts) return false

  const second = parseExactInteger(parts.second, 0, 59)
  const minute = parseExactInteger(parts.minute, 0, 59)
  const hour = parseExactInteger(parts.hour, 0, 23)
  if (second === null || minute === null || hour === null) return false

  const timeZone = normalizeText(normalized.config.timezone)
  const effectiveTimeZone = isValidTimeZone(timeZone) ? timeZone : ''
  const displayStart = new Date(displayedMonth.getFullYear(), displayedMonth.getMonth(), 1)
  const displayEnd = new Date(displayedMonth.getFullYear(), displayedMonth.getMonth() + 1, 1)
  const paddedStart = new Date(displayStart.getTime() - (2 * DAY_MS))
  const paddedEnd = new Date(displayEnd.getTime() + (2 * DAY_MS))
  const scheduleStart = effectiveTimeZone
    ? getZonedParts(paddedStart, effectiveTimeZone)
    : {
        year: paddedStart.getFullYear(),
        month: paddedStart.getMonth() + 1,
        day: paddedStart.getDate(),
        hour: 0,
        minute: 0,
        second: 0,
      }
  const scheduleEnd = effectiveTimeZone
    ? getZonedParts(paddedEnd, effectiveTimeZone)
    : {
        year: paddedEnd.getFullYear(),
        month: paddedEnd.getMonth() + 1,
        day: paddedEnd.getDate(),
        hour: 0,
        minute: 0,
        second: 0,
      }

  const cursor = new Date(Date.UTC(scheduleStart.year, scheduleStart.month - 1, scheduleStart.day))
  const endCursor = Date.UTC(scheduleEnd.year, scheduleEnd.month - 1, scheduleEnd.day)
  while (cursor.getTime() <= endCursor) {
    const year = cursor.getUTCFullYear()
    const month = cursor.getUTCMonth() + 1
    const day = cursor.getUTCDate()
    const matches = matchCronCalendarDate(parts, year, month, day)
    if (matches === null) return false
    if (matches) {
      const occursAt = zonedDateTimeToDate({ year, month, day, hour, minute, second }, effectiveTimeZone)
      if (occursAt >= displayStart && occursAt < displayEnd) {
        addOccurrence(map, {
          trigger,
          dateKey: toLocalDateKey(occursAt),
          occursAt,
          occurrenceCount: 1,
          grouped: false,
          projection: 'full',
        })
      }
    }
    cursor.setUTCDate(cursor.getUTCDate() + 1)
  }
  return true
}

const countIntervalOccurrencesInRange = (
  anchorMs: number,
  intervalMs: number,
  startMs: number,
  endMs: number
): { count: number; firstMs: number } | null => {
  if (endMs <= anchorMs || endMs <= startMs) return null
  const firstIndex = Math.max(0, Math.ceil((startMs - anchorMs) / intervalMs))
  const lastIndex = Math.floor(((endMs - 1) - anchorMs) / intervalMs)
  if (lastIndex < firstIndex) return null
  return {
    count: lastIndex - firstIndex + 1,
    firstMs: anchorMs + (firstIndex * intervalMs),
  }
}

const projectInterval = (
  trigger: Trigger,
  status: TriggerStatus | undefined,
  displayedMonth: Date,
  map: Map<string, TriggerCalendarOccurrence[]>
): boolean => {
  const normalized = normalizeTrigger(trigger)
  const seconds = Number(normalized.config.interval_seconds)
  const nextRun = readRegistrationNextRun(status)
  if (!Number.isFinite(seconds) || seconds <= 0 || !nextRun) return false

  const intervalMs = Math.trunc(seconds) * 1000
  const displayStart = new Date(displayedMonth.getFullYear(), displayedMonth.getMonth(), 1)
  const displayEnd = new Date(displayedMonth.getFullYear(), displayedMonth.getMonth() + 1, 1)
  if (nextRun >= displayEnd) return true

  if (intervalMs < DAY_MS) {
    const dayCursor = new Date(displayStart)
    while (dayCursor < displayEnd) {
      const nextDay = new Date(dayCursor.getFullYear(), dayCursor.getMonth(), dayCursor.getDate() + 1)
      const range = countIntervalOccurrencesInRange(
        nextRun.getTime(),
        intervalMs,
        dayCursor.getTime(),
        Math.min(nextDay.getTime(), displayEnd.getTime())
      )
      if (range) {
        const occursAt = new Date(range.firstMs)
        addOccurrence(map, {
          trigger,
          dateKey: toLocalDateKey(occursAt),
          occursAt,
          occurrenceCount: range.count,
          grouped: range.count > 1,
          projection: 'full',
        })
      }
      dayCursor.setDate(dayCursor.getDate() + 1)
    }
    return true
  }

  let occurrence = nextRun.getTime()
  let guard = 0
  while (occurrence < displayEnd.getTime() && guard < MAX_INTERVAL_OCCURRENCES) {
    if (occurrence >= displayStart.getTime()) {
      const occursAt = new Date(occurrence)
      addOccurrence(map, {
        trigger,
        dateKey: toLocalDateKey(occursAt),
        occursAt,
        occurrenceCount: 1,
        grouped: false,
        projection: 'full',
      })
    }
    occurrence += intervalMs
    guard += 1
  }
  return true
}

export const buildTriggerCalendarProjection = (
  triggers: Trigger[],
  statuses: Record<string, TriggerStatus>,
  displayedMonth: Date
): TriggerCalendarProjection => {
  const occurrencesByDate = new Map<string, TriggerCalendarOccurrence[]>()
  const unprojectedTriggers: Trigger[] = []
  const partialTriggerIds = new Set<string>()
  const displayStart = new Date(displayedMonth.getFullYear(), displayedMonth.getMonth(), 1)
  const displayEnd = new Date(displayedMonth.getFullYear(), displayedMonth.getMonth() + 1, 1)

  for (const trigger of triggers) {
    const normalized = normalizeTrigger(trigger)
    if (normalized.type !== 'schedule') continue
    const status = statuses[normalized.trigger_id]
    const projected = normalized.config.schedule_kind === 'interval'
      ? projectInterval(trigger, status, displayedMonth, occurrencesByDate)
      : projectSimpleCron(trigger, displayedMonth, occurrencesByDate)

    if (projected) continue

    const nextRun = readRegistrationNextRun(status)
    if (nextRun && nextRun >= displayStart && nextRun < displayEnd) {
      addOccurrence(occurrencesByDate, {
        trigger,
        dateKey: toLocalDateKey(nextRun),
        occursAt: nextRun,
        occurrenceCount: 1,
        grouped: false,
        projection: 'next-only',
      })
      partialTriggerIds.add(normalized.trigger_id)
      continue
    }
    unprojectedTriggers.push(trigger)
  }

  occurrencesByDate.forEach((occurrences) => {
    occurrences.sort((a, b) => {
      const timeDifference = a.occursAt.getTime() - b.occursAt.getTime()
      return timeDifference || a.trigger.trigger_id.localeCompare(b.trigger.trigger_id)
    })
  })

  return { occurrencesByDate, unprojectedTriggers, partialTriggerIds }
}
