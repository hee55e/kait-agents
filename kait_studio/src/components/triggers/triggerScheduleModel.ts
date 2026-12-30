// Shared schedule interpretation for the list/timeline and monthly calendar.
// Projection only: scheduler registration remains the next-run authority.
import type { TriggerStatus } from '../../api/client'

export interface ParsedTriggerCron {
  second: string
  minute: string
  hour: string
  dayOfMonth: string
  month: string
  dayOfWeek: string
}

interface ZonedDateParts {
  year: number
  month: number
  day: number
  hour: number
  minute: number
  second: number
}

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

const asRecord = (value: unknown): Record<string, unknown> | null => (
  value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
)

export const readRegistrationNextRun = (status?: TriggerStatus): Date | null => {
  const registration = asRecord(status?.registration)
  if (!registration) return null
  const raw = normalizeText(
    registration.next_run_at
      ?? registration.next_run_time
      ?? registration.next_fire_at
      ?? registration.next_fire_time
  )
  if (!raw) return null
  const parsed = new Date(raw)
  return Number.isNaN(parsed.getTime()) ? null : parsed
}

export const parseTriggerCron = (expression: string): ParsedTriggerCron | null => {
  const parts = expression.trim().replace(/\s+/g, ' ').split(' ').filter(Boolean)
  if (parts.length === 5) {
    const [minute, hour, dayOfMonth, month, dayOfWeek] = parts
    return { second: '0', minute, hour, dayOfMonth, month, dayOfWeek }
  }
  if (parts.length === 6) {
    const [second, minute, hour, dayOfMonth, month, dayOfWeek] = parts
    return { second, minute, hour, dayOfMonth, month, dayOfWeek }
  }
  return null
}

export const parseExactInteger = (token: string, min: number, max: number): number | null => {
  if (!/^\d+$/.test(token)) return null
  const value = Number(token)
  return Number.isInteger(value) && value >= min && value <= max ? value : null
}

const WEEKDAY_ALIASES: Record<string, number> = {
  SUN: 0,
  MON: 1,
  TUE: 2,
  WED: 3,
  THU: 4,
  FRI: 5,
  SAT: 6,
  '0': 0,
  '1': 1,
  '2': 2,
  '3': 3,
  '4': 4,
  '5': 5,
  '6': 6,
  '7': 0,
}

const parseTokenValue = (
  token: string,
  min: number,
  max: number,
  aliases?: Record<string, number>
): number | null => {
  const normalized = token.trim().toUpperCase()
  if (aliases && normalized in aliases) return aliases[normalized]
  return parseExactInteger(normalized, min, max)
}

const matchCronField = (
  token: string,
  value: number,
  min: number,
  max: number,
  aliases?: Record<string, number>
): boolean | null => {
  const normalized = token.trim().toUpperCase()
  if (normalized === '*' || normalized === '?') return true
  if (!normalized || normalized.includes('/')) return null

  let matched = false
  for (const segment of normalized.split(',')) {
    if (!segment) return null
    if (segment.includes('-')) {
      const range = segment.split('-')
      if (range.length !== 2) return null
      const start = parseTokenValue(range[0], min, max, aliases)
      const end = parseTokenValue(range[1], min, max, aliases)
      if (start === null || end === null) return null
      if (start > end) return null
      matched ||= value >= start && value <= end
      continue
    }
    const parsed = parseTokenValue(segment, min, max, aliases)
    if (parsed === null) return null
    matched ||= value === parsed
  }
  return matched
}

export const matchCronCalendarDate = (parts: ParsedTriggerCron, year: number, month: number, day: number): boolean | null => {
  const monthMatch = matchCronField(parts.month, month, 1, 12)
  if (monthMatch === null || !monthMatch) return monthMatch

  const utcDate = new Date(Date.UTC(year, month - 1, day))
  const crontabWeekday = utcDate.getUTCDay()
  const dayOfMonthMatch = matchCronField(parts.dayOfMonth, day, 1, 31)
  const dayOfWeekMatch = matchCronField(parts.dayOfWeek, crontabWeekday, 0, 7, WEEKDAY_ALIASES)
  if (dayOfMonthMatch === null || dayOfWeekMatch === null) return null
  return dayOfMonthMatch && dayOfWeekMatch
}

export const isValidTimeZone = (timeZone: string): boolean => {
  if (!timeZone) return false
  try {
    new Intl.DateTimeFormat('en-US', { timeZone }).format(new Date())
    return true
  } catch {
    return false
  }
}

export const getZonedParts = (date: Date, timeZone: string): ZonedDateParts => {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(date)
  const values = new Map(parts.map((part) => [part.type, part.value]))
  return {
    year: Number(values.get('year')),
    month: Number(values.get('month')),
    day: Number(values.get('day')),
    hour: Number(values.get('hour')),
    minute: Number(values.get('minute')),
    second: Number(values.get('second')),
  }
}

export const zonedDateTimeToDate = (parts: ZonedDateParts, timeZone: string): Date => {
  if (!isValidTimeZone(timeZone)) {
    return new Date(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second, 0)
  }

  const expectedUtc = Date.UTC(
    parts.year,
    parts.month - 1,
    parts.day,
    parts.hour,
    parts.minute,
    parts.second,
    0
  )
  let instant = expectedUtc
  for (let index = 0; index < 3; index += 1) {
    const actual = getZonedParts(new Date(instant), timeZone)
    const actualUtc = Date.UTC(
      actual.year,
      actual.month - 1,
      actual.day,
      actual.hour,
      actual.minute,
      actual.second,
      0
    )
    const correction = expectedUtc - actualUtc
    if (correction === 0) break
    instant += correction
  }
  return new Date(instant)
}

export const normalizeCronToken = (value: unknown): string => normalizeText(value).toUpperCase()

export const isCronWildcard = (value: string): boolean => value === '*' || value === '?'

export const parseCronWeekdaySet = (value: string): number[] | null => {
  const days: number[] = []
  for (let day = 0; day <= 6; day += 1) {
    const matches = matchCronField(value, day, 0, 7, WEEKDAY_ALIASES)
    if (matches === null) return null
    if (matches) days.push(day)
  }
  return days
}

export const computeNextCronRun = (
  parts: ParsedTriggerCron,
  now = new Date(),
  timeZone = '',
): Date | null => {
  const hour = parseExactInteger(parts.hour, 0, 23)
  const minute = parseExactInteger(parts.minute, 0, 59)
  const second = parseExactInteger(parts.second, 0, 59)
  if (hour === null || minute === null || second === null) return null

  const dayOfMonth = normalizeCronToken(parts.dayOfMonth)
  const month = normalizeCronToken(parts.month)
  const dayOfWeek = normalizeCronToken(parts.dayOfWeek)
  const weekdays = parseCronWeekdaySet(dayOfWeek)
  const effectiveTimeZone = isValidTimeZone(timeZone) ? timeZone : ''
  const scheduleNow = effectiveTimeZone ? getZonedParts(now, effectiveTimeZone) : {
    year: now.getFullYear(), month: now.getMonth() + 1, day: now.getDate(),
  }
  // Enumerate calendar dates independently of the browser's UTC offset, then
  // resolve each wall-clock candidate through the same conversion as the calendar.
  const candidateAt = (date: Date): Date => zonedDateTimeToDate({
    year: date.getUTCFullYear(), month: date.getUTCMonth() + 1, day: date.getUTCDate(),
    hour, minute, second,
  }, effectiveTimeZone)

  if (isCronWildcard(dayOfMonth) && isCronWildcard(month) && weekdays && weekdays.length > 0) {
    const allowed = new Set(weekdays)
    for (let offset = 0; offset <= 370; offset += 1) {
      const date = new Date(Date.UTC(scheduleNow.year, scheduleNow.month - 1, scheduleNow.day + offset))
      if (!allowed.has(date.getUTCDay())) continue
      const candidate = candidateAt(date)
      if (candidate.getTime() > now.getTime()) return candidate
    }
    return null
  }

  const dayNumber = parseExactInteger(dayOfMonth, 1, 31)
  const monthNumber = parseExactInteger(month, 1, 12)
  if (dayNumber !== null && isCronWildcard(dayOfWeek)) {
    const baseYear = scheduleNow.year
    const baseMonth = scheduleNow.month - 1
    for (let offset = 0; offset <= 36; offset += 1) {
      const targetMonthIndex = monthNumber !== null ? monthNumber - 1 : baseMonth + offset
      const targetYear = monthNumber !== null ? baseYear + offset : baseYear + Math.floor(targetMonthIndex / 12)
      const normalizedMonthIndex = monthNumber !== null ? targetMonthIndex : targetMonthIndex % 12
      const date: Date = new Date(Date.UTC(targetYear, normalizedMonthIndex, dayNumber))
      if (date.getUTCMonth() !== normalizedMonthIndex || date.getUTCDate() !== dayNumber) continue
      const candidate = candidateAt(date)
      if (candidate.getTime() > now.getTime()) return candidate
      if (monthNumber !== null && offset > 10) break
    }
  }

  return null
}
