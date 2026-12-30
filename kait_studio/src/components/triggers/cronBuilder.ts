export type CronBuilderMode = 'daily' | 'weekly' | 'monthly' | 'yearly' | 'custom'

export interface CronBuilderModel {
  mode: CronBuilderMode
  second: string
  minute: string
  hour: string
  dayOfMonth: string
  month: string
  dayOfWeek: string
  customCron: string
}

export const CRON_WEEKDAY_VALUES = ['*', 'SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT'] as const
export const CRON_MONTH_VALUES = ['*', ...Array.from({ length: 12 }, (_, index) => String(index + 1))]
export const CRON_DAY_VALUES = ['*', ...Array.from({ length: 31 }, (_, index) => String(index + 1))]

const DEFAULT_MODEL: CronBuilderModel = {
  mode: 'daily',
  second: '0',
  minute: '0',
  hour: '9',
  dayOfMonth: '*',
  month: '*',
  dayOfWeek: '*',
  customCron: '0 0 9 * * *',
}

const DOW_INDEX_TO_TOKEN: Record<number, string> = {
  0: 'SUN',
  1: 'MON',
  2: 'TUE',
  3: 'WED',
  4: 'THU',
  5: 'FRI',
  6: 'SAT',
}

const DOW_NUMERIC_ALIAS: Record<string, string> = {
  '0': 'SUN',
  '1': 'MON',
  '2': 'TUE',
  '3': 'WED',
  '4': 'THU',
  '5': 'FRI',
  '6': 'SAT',
  '7': 'SUN',
}

const pad2 = (value: number): string => {
  if (!Number.isFinite(value) || value < 0) return '00'
  return String(Math.trunc(value)).padStart(2, '0')
}

const parsePositiveInt = (raw: string): number | null => {
  if (!raw) return null
  const parsed = Number(raw)
  if (!Number.isFinite(parsed) || parsed < 0) return null
  return Math.trunc(parsed)
}

const clampToken = (value: string, min: number, max: number, fallback: string): string => {
  const parsed = parsePositiveInt(value)
  if (parsed === null) return fallback
  if (parsed < min || parsed > max) return fallback
  return String(parsed)
}

const normalizeWeekdayToken = (raw: string): string => {
  const token = (raw || '').trim().toUpperCase()
  if (!token || token === '*') return '*'
  if (token in DOW_NUMERIC_ALIAS) return DOW_NUMERIC_ALIAS[token]
  return CRON_WEEKDAY_VALUES.includes(token as (typeof CRON_WEEKDAY_VALUES)[number]) ? token : '*'
}

const normalizeCronSpacing = (expression: string): string => expression.trim().replace(/\s+/g, ' ')

const toSixFieldCronParts = (expression: string): string[] | null => {
  const normalized = normalizeCronSpacing(expression)
  if (!normalized) return null

  const parts = normalized.split(' ')
  if (parts.length === 6) return parts
  if (parts.length === 5) return ['0', ...parts]
  return null
}

const isWildcardOrRangeToken = (token: string): boolean => token.includes('/') || token.includes('-') || token.includes(',')

const isSimpleCronToken = (
  token: string,
  kind: 'second' | 'minute' | 'hour' | 'day' | 'month' | 'weekday'
): boolean => {
  if (token === '*') return true
  if (isWildcardOrRangeToken(token)) return false
  if (kind === 'weekday') {
    const normalized = normalizeWeekdayToken(token)
    return normalized !== '*'
  }

  const parsed = parsePositiveInt(token)
  if (parsed === null) return false

  if (kind === 'second' || kind === 'minute') return parsed >= 0 && parsed <= 59
  if (kind === 'hour') return parsed >= 0 && parsed <= 23
  if (kind === 'day') return parsed >= 1 && parsed <= 31
  if (kind === 'month') return parsed >= 1 && parsed <= 12
  return false
}

const inferModeFromParts = (parts: string[]): CronBuilderMode => {
  const [second, minute, hour, dayOfMonth, month, dayOfWeek] = parts

  const isSimple =
    isSimpleCronToken(second, 'second') &&
    isSimpleCronToken(minute, 'minute') &&
    isSimpleCronToken(hour, 'hour') &&
    isSimpleCronToken(dayOfMonth, 'day') &&
    isSimpleCronToken(month, 'month') &&
    isSimpleCronToken(dayOfWeek, 'weekday')

  if (!isSimple) return 'custom'

  if (dayOfMonth === '*' && month === '*' && dayOfWeek === '*') return 'daily'
  if (dayOfMonth === '*' && month === '*' && dayOfWeek !== '*') return 'weekly'
  if (dayOfMonth !== '*' && month === '*' && dayOfWeek === '*') return 'monthly'
  if (dayOfMonth !== '*' && month !== '*' && dayOfWeek === '*') return 'yearly'
  return 'custom'
}

export const inferCronBuilderModel = (cronExpression: string): CronBuilderModel => {
  const normalized = normalizeCronSpacing(cronExpression || '')
  const parts = toSixFieldCronParts(normalized)

  if (!parts) {
    return {
      ...DEFAULT_MODEL,
      customCron: normalized || DEFAULT_MODEL.customCron,
    }
  }

  const [secondRaw, minuteRaw, hourRaw, dayRaw, monthRaw, weekdayRaw] = parts
  const mode = inferModeFromParts(parts)

  const second = secondRaw === '*' ? DEFAULT_MODEL.second : clampToken(secondRaw, 0, 59, DEFAULT_MODEL.second)
  const minute = minuteRaw === '*' ? DEFAULT_MODEL.minute : clampToken(minuteRaw, 0, 59, DEFAULT_MODEL.minute)
  const hour = hourRaw === '*' ? DEFAULT_MODEL.hour : clampToken(hourRaw, 0, 23, DEFAULT_MODEL.hour)
  const dayOfMonth = dayRaw === '*' ? '*' : clampToken(dayRaw, 1, 31, '1')
  const month = monthRaw === '*' ? '*' : clampToken(monthRaw, 1, 12, '1')
  const dayOfWeek = normalizeWeekdayToken(weekdayRaw)

  return {
    mode,
    second,
    minute,
    hour,
    dayOfMonth,
    month,
    dayOfWeek,
    customCron: normalized || [second, minute, hour, dayOfMonth, month, dayOfWeek].join(' '),
  }
}

export const buildCronExpression = (model: CronBuilderModel): string => {
  if (model.mode === 'custom') {
    return normalizeCronSpacing(model.customCron || '')
  }

  const second = clampToken(model.second, 0, 59, DEFAULT_MODEL.second)
  const minute = clampToken(model.minute, 0, 59, DEFAULT_MODEL.minute)
  const hour = clampToken(model.hour, 0, 23, DEFAULT_MODEL.hour)
  const dayOfMonth = model.dayOfMonth === '*' ? '*' : clampToken(model.dayOfMonth, 1, 31, '1')
  const month = model.month === '*' ? '*' : clampToken(model.month, 1, 12, '1')
  const dayOfWeek = normalizeWeekdayToken(model.dayOfWeek)

  switch (model.mode) {
    case 'daily':
      return `${second} ${minute} ${hour} * * *`
    case 'weekly':
      return `${second} ${minute} ${hour} * * ${dayOfWeek === '*' ? 'MON' : dayOfWeek}`
    case 'monthly':
      return `${second} ${minute} ${hour} ${dayOfMonth === '*' ? '1' : dayOfMonth} * *`
    case 'yearly':
      return `${second} ${minute} ${hour} ${dayOfMonth === '*' ? '1' : dayOfMonth} ${month === '*' ? '1' : month} *`
    default:
      return normalizeCronSpacing(model.customCron || '')
  }
}

export const applyDateToCronModel = (model: CronBuilderModel, dateValue: string): CronBuilderModel => {
  const raw = (dateValue || '').trim()
  if (!raw) return model

  const date = new Date(`${raw}T00:00:00`)
  if (Number.isNaN(date.getTime())) return model

  return {
    ...model,
    dayOfMonth: String(date.getDate()),
    month: String(date.getMonth() + 1),
    dayOfWeek: DOW_INDEX_TO_TOKEN[date.getDay()] || model.dayOfWeek,
  }
}

export const applyTimeToCronModel = (model: CronBuilderModel, timeValue: string): CronBuilderModel => {
  const raw = (timeValue || '').trim()
  if (!raw) return model

  const parts = raw.split(':')
  if (parts.length < 2) return model

  const nextHour = clampToken(parts[0], 0, 23, model.hour)
  const nextMinute = clampToken(parts[1], 0, 59, model.minute)
  const nextSecond = parts[2] !== undefined ? clampToken(parts[2], 0, 59, model.second) : model.second

  return {
    ...model,
    hour: nextHour,
    minute: nextMinute,
    second: nextSecond,
  }
}

export const buildTimeInputValue = (model: CronBuilderModel): string => {
  const hour = pad2(parsePositiveInt(model.hour) ?? parsePositiveInt(DEFAULT_MODEL.hour) ?? 0)
  const minute = pad2(parsePositiveInt(model.minute) ?? parsePositiveInt(DEFAULT_MODEL.minute) ?? 0)
  const second = pad2(parsePositiveInt(model.second) ?? parsePositiveInt(DEFAULT_MODEL.second) ?? 0)
  return `${hour}:${minute}:${second}`
}

