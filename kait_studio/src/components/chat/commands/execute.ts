import {
  HELP_COMMAND_ALIASES,
  HELP_COMMAND_NAME,
  SLASH_COMMAND_REGISTRY,
} from './registry'
import type {
  ParsedSlashCommand,
  SlashCommandContext,
  SlashCommandDefinition,
  SlashCommandResult,
} from './types'

const NORMALIZED_HELP_NAMES = new Set<string>([
  HELP_COMMAND_NAME,
  ...HELP_COMMAND_ALIASES,
])

const normalizeCommandName = (value: string): string => value.trim().toLowerCase()

const parseSlashCommand = (input: string): ParsedSlashCommand | null => {
  const trimmed = input.trim()
  if (!trimmed.startsWith('/')) return null

  const raw = trimmed.slice(1).trim()
  if (!raw) return null

  const [namePart, ...argParts] = raw.split(/\s+/)
  return {
    name: normalizeCommandName(namePart || ''),
    args: argParts,
  }
}

const matchesCommand = (command: SlashCommandDefinition, name: string): boolean => {
  if (command.name === name) return true
  if (!Array.isArray(command.aliases) || command.aliases.length === 0) return false
  return command.aliases.some((alias) => normalizeCommandName(alias) === name)
}

const resolveCommand = (name: string): SlashCommandDefinition | undefined =>
  SLASH_COMMAND_REGISTRY.find((command) => matchesCommand(command, name))

const formatCommandListLine = (command: SlashCommandDefinition): string =>
  `- \`${command.usage}\` - ${command.summary}`

const formatCommandAliases = (command: SlashCommandDefinition): string | null => {
  if (!command.aliases || command.aliases.length === 0) return null
  const aliases = command.aliases.map((alias) => `\`/${alias}\``).join(', ')
  return `- Aliases: ${aliases}`
}

const buildHelpMessage = (targetName?: string): string => {
  const normalizedTarget = normalizeCommandName(targetName || '')

  if (normalizedTarget) {
    const target = resolveCommand(normalizedTarget)
    if (!target) {
      return `Unknown command: /${normalizedTarget}\nTry \`/help\` to see all commands.`
    }

    const detailLines = [
      `**${target.usage}**`,
      `- ${target.summary}`,
    ]
    const aliases = formatCommandAliases(target)
    if (aliases) detailLines.push(aliases)
    return detailLines.join('\n')
  }

  const lines = [
    '**Available commands**',
    ...SLASH_COMMAND_REGISTRY.map(formatCommandListLine),
    '',
    'Tip: use `/help <command>` for details.',
  ]

  return lines.join('\n')
}

export const getSlashCommandRegistry = (): readonly SlashCommandDefinition[] =>
  SLASH_COMMAND_REGISTRY

export function processSlashCommand(
  commandInput: string,
  context: SlashCommandContext
): SlashCommandResult {
  const parsed = parseSlashCommand(commandInput)
  if (!parsed) {
    return { message: 'Invalid command format. Use `/help`.' }
  }

  if (NORMALIZED_HELP_NAMES.has(parsed.name)) {
    return { message: buildHelpMessage(parsed.args[0]) }
  }

  const command = resolveCommand(parsed.name)
  if (!command) {
    return {
      message: `Unknown command: /${parsed.name}\nTry \`/help\` to see available commands.`,
    }
  }

  return command.execute(context, parsed.args)
}
