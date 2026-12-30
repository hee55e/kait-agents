import type { ToolSlotConfigMap } from '../../utils/eventToBlocks'

export interface ToolSlotConfigLookupTool {
  source?: string | null
  slot_config?: ToolSlotConfigMap | null
  [key: string]: unknown
}

export type ToolSlotConfigLookup = (toolName: string) => ToolSlotConfigLookupTool | null | undefined

export function resolveCustomToolSlotConfig(
  getToolByName: ToolSlotConfigLookup | null | undefined,
  toolName: string,
): ToolSlotConfigMap | null {
  const tool = getToolByName?.(toolName)
  if (!tool || tool.source !== 'custom') return null
  return tool.slot_config || null
}
