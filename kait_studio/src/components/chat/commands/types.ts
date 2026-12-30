export interface NodePosition {
  x: number
  y: number
}

export interface AddNodeParams {
  nodeType: string
  label: string
  position: NodePosition
}

export interface SlashCommandContext {
  addNode: (params: AddNodeParams) => void
  exportGraph: () => Record<string, unknown>
  clearChat: () => void
  setDebugMode: (updater: (prev: boolean) => boolean) => void
  debugMode: boolean
}

export interface SlashCommandResult {
  message: string
}

export interface SlashCommandDefinition {
  name: string
  aliases?: string[]
  summary: string
  usage: string
  execute: (context: SlashCommandContext, args: string[]) => SlashCommandResult
}

export interface ParsedSlashCommand {
  name: string
  args: string[]
}
