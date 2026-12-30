import type { SlashCommandDefinition } from './types'

const randomNodePosition = () => ({
  x: Math.random() * 300 + 150,
  y: Math.random() * 200 + 100,
})

const LLM_COMMAND: SlashCommandDefinition = {
  name: 'llm',
  summary: 'Add an LLM node to the graph',
  usage: '/llm',
  execute: (context) => {
    context.addNode({
      nodeType: 'llm',
      label: 'New LLM',
      position: randomNodePosition(),
    })
    return { message: 'Added an LLM node.' }
  },
}

const TOOL_COMMAND: SlashCommandDefinition = {
  name: 'tool',
  summary: 'Add a Tool node to the graph',
  usage: '/tool',
  execute: (context) => {
    context.addNode({
      nodeType: 'tool',
      label: 'New Tool',
      position: randomNodePosition(),
    })
    return { message: 'Added a Tool node.' }
  },
}

const EXPORT_COMMAND: SlashCommandDefinition = {
  name: 'export',
  summary: 'Print current graph JSON',
  usage: '/export',
  execute: (context) => {
    const pipeline = context.exportGraph()
    return {
      message: `Current graph:\n\`\`\`json\n${JSON.stringify(pipeline, null, 2)}\n\`\`\``,
    }
  },
}

const CLEAR_COMMAND: SlashCommandDefinition = {
  name: 'clear',
  summary: 'Reset chat messages for current session',
  usage: '/clear',
  execute: (context) => {
    context.clearChat()
    return { message: 'Chat has been reset.' }
  },
}

const DEBUG_COMMAND: SlashCommandDefinition = {
  name: 'debug',
  summary: 'Toggle debug mode',
  usage: '/debug',
  execute: (context) => {
    const nextMode = !context.debugMode
    context.setDebugMode(() => nextMode)
    return { message: `Debug mode: ${nextMode ? 'ON' : 'OFF'}` }
  },
}

export const HELP_COMMAND_NAME = 'help'
export const HELP_COMMAND_ALIASES = ['?']

export const SLASH_COMMAND_REGISTRY: readonly SlashCommandDefinition[] = [
  {
    name: HELP_COMMAND_NAME,
    aliases: HELP_COMMAND_ALIASES,
    summary: 'Show available commands',
    usage: '/help [command]',
    execute: () => ({ message: '' }),
  },
  LLM_COMMAND,
  TOOL_COMMAND,
  EXPORT_COMMAND,
  CLEAR_COMMAND,
  DEBUG_COMMAND,
]
