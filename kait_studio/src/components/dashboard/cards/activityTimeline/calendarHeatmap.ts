export interface TimelinePoint {
  date: string
  value: number
}

export interface CalendarCell {
  key: string
  date: string
  dayOfMonth: number
  value: number
  level: 0 | 1 | 2 | 3 | 4
}

export interface CalendarHeatmapData {
  weeks: Array<Array<CalendarCell | null>>
  maxValue: number
  totalValue: number
  activeDays: number
  currentStreak: number
  /** True when the streak runs to the edge of the supplied window, i.e. it is a lower bound. */
  currentStreakAtWindowEdge: boolean
  bestDay: CalendarCell | null
}

function parseIsoDay(value: string): Date | null {
  const parts = value.split('-')
  if (parts.length !== 3) return null

  const year = Number.parseInt(parts[0], 10)
  const month = Number.parseInt(parts[1], 10)
  const day = Number.parseInt(parts[2], 10)
  if (!Number.isFinite(year) || !Number.isFinite(month) || !Number.isFinite(day)) return null

  const date = new Date(year, month - 1, day)
  if (Number.isNaN(date.getTime())) return null
  return date
}

function formatIsoDay(date: Date): string {
  const year = date.getFullYear()
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

function toMondayBasedWeekdayIndex(date: Date): number {
  return (date.getDay() + 6) % 7
}

function getLevel(value: number, maxValue: number): 0 | 1 | 2 | 3 | 4 {
  if (value <= 0 || maxValue <= 0) return 0
  const ratio = value / maxValue
  if (ratio < 0.25) return 1
  if (ratio < 0.5) return 2
  if (ratio < 0.75) return 3
  return 4
}

function chunkByWeek<T>(values: T[]): T[][] {
  const rows: T[][] = []
  for (let index = 0; index < values.length; index += 7) {
    rows.push(values.slice(index, index + 7))
  }
  return rows
}

// The trailing cell is TODAY, still in progress: counting a zero there as a break
// collapsed a long streak to 0 for anyone who had not sent a message yet that UTC day.
// The result is also bounded by the input series (14 points from the backend), so
// `currentStreakAtWindowEdge` lets the caller say "at least N" instead of asserting N.
function calcCurrentStreak(sortedCells: CalendarCell[]): { streak: number; atWindowEdge: boolean } {
  if (!sortedCells.length) return { streak: 0, atWindowEdge: false }
  let index = sortedCells.length - 1
  if (sortedCells[index].value <= 0) index -= 1
  let streak = 0
  for (; index >= 0; index -= 1) {
    if (sortedCells[index].value <= 0) break
    streak += 1
  }
  return { streak, atWindowEdge: streak > 0 && streak >= sortedCells.length - 1 }
}

export function buildCalendarHeatmap(points: TimelinePoint[]): CalendarHeatmapData {
  if (!points.length) {
    return {
      weeks: [],
      maxValue: 0,
      totalValue: 0,
      activeDays: 0,
      currentStreak: 0,
      currentStreakAtWindowEdge: false,
      bestDay: null,
    }
  }

  const normalized = points
    .map((point) => {
      const date = parseIsoDay(point.date)
      if (!date) return null
      return {
        isoDate: formatIsoDay(date),
        date,
        value: Math.max(0, point.value || 0),
      }
    })
    .filter((point): point is { isoDate: string; date: Date; value: number } => Boolean(point))
    .sort((left, right) => left.date.getTime() - right.date.getTime())

  if (!normalized.length) {
    return {
      weeks: [],
      maxValue: 0,
      totalValue: 0,
      activeDays: 0,
      currentStreak: 0,
      currentStreakAtWindowEdge: false,
      bestDay: null,
    }
  }

  const valueByDay = new Map(normalized.map((item) => [item.isoDate, item.value]))
  const startDate = normalized[0].date
  const endDate = normalized[normalized.length - 1].date

  const calendarCells: CalendarCell[] = []
  const cursor = new Date(startDate)
  while (cursor.getTime() <= endDate.getTime()) {
    const isoDate = formatIsoDay(cursor)
    const value = valueByDay.get(isoDate) || 0
    calendarCells.push({
      key: isoDate,
      date: isoDate,
      dayOfMonth: cursor.getDate(),
      value,
      level: 0,
    })
    cursor.setDate(cursor.getDate() + 1)
  }

  const maxValue = Math.max(...calendarCells.map((cell) => cell.value), 0)
  const resolvedCells: CalendarCell[] = calendarCells.map((cell) => ({
    ...cell,
    level: getLevel(cell.value, maxValue),
  }))

  const leadingNulls = toMondayBasedWeekdayIndex(startDate)
  const paddedCells: Array<CalendarCell | null> = Array.from({ length: leadingNulls }, () => null)
  paddedCells.push(...resolvedCells)

  const trailingNulls = (7 - (paddedCells.length % 7)) % 7
  for (let index = 0; index < trailingNulls; index += 1) {
    paddedCells.push(null)
  }

  const totalValue = resolvedCells.reduce((sum, cell) => sum + cell.value, 0)
  const activeDays = resolvedCells.filter((cell) => cell.value > 0).length
  const bestDay = resolvedCells.reduce<CalendarCell | null>((best, cell) => {
    if (!best) return cell
    if (cell.value > best.value) return cell
    if (cell.value === best.value && cell.date < best.date) return cell
    return best
  }, null)

  return {
    weeks: chunkByWeek(paddedCells),
    maxValue,
    totalValue,
    activeDays,
    ...(({ streak, atWindowEdge }) => ({
      currentStreak: streak,
      currentStreakAtWindowEdge: atWindowEdge,
    }))(calcCurrentStreak(resolvedCells)),
    bestDay,
  }
}
