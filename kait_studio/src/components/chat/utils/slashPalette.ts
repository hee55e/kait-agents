import type { SlashCommandDefinition } from '../commands'

const SLASH_QUERY_PATTERN = /^\/([^\s]*)$/

const normalize = (value: string): string => value.trim().toLowerCase()

const startsWithScore = (value: string, query: string): number => {
  if (!query) return 0
  if (value.startsWith(query)) return 0
  const idx = value.indexOf(query)
  return idx >= 0 ? idx + 10 : Number.POSITIVE_INFINITY
}

export function extractSlashSearchQuery(input: string): string | null {
  const trimmed = input.trim()
  if (!trimmed.startsWith('/')) return null
  const matched = trimmed.match(SLASH_QUERY_PATTERN)
  if (!matched) return null
  return normalize(matched[1] || '')
}

export function filterSlashCommands(
  commands: readonly SlashCommandDefinition[],
  query: string
): SlashCommandDefinition[] {
  const normalizedQuery = normalize(query)
  if (!normalizedQuery) {
    return [...commands].sort((a, b) => a.name.localeCompare(b.name))
  }

  const scored = commands
    .map((command) => {
      const name = normalize(command.name)
      const aliasValues = Array.isArray(command.aliases) ? command.aliases.map(normalize) : []

      const nameScore = startsWithScore(name, normalizedQuery)
      const aliasScore = aliasValues.length
        ? Math.min(...aliasValues.map((alias) => startsWithScore(alias, normalizedQuery)))
        : Number.POSITIVE_INFINITY
      const score = Math.min(nameScore, aliasScore)

      if (!Number.isFinite(score)) return null
      return { command, score }
    })
    .filter((item): item is { command: SlashCommandDefinition; score: number } => item !== null)

  return scored
    .sort((a, b) => {
      if (a.score !== b.score) return a.score - b.score
      return a.command.name.localeCompare(b.command.name)
    })
    .map((item) => item.command)
}

export function getNextSlashHighlightIndex(
  currentIndex: number,
  direction: 'up' | 'down',
  total: number
): number {
  if (total <= 0) return -1
  if (currentIndex < 0 || currentIndex >= total) {
    return direction === 'down' ? 0 : total - 1
  }
  if (direction === 'down') {
    return (currentIndex + 1) % total
  }
  return (currentIndex - 1 + total) % total
}

export function buildSlashCommandInput(command: SlashCommandDefinition): string {
  return `/${command.name} `
}

