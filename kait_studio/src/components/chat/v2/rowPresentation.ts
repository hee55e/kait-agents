/**
 * v2 row presentation — icon + label resolution per DESIGN.md G3.1/G3.2.
 * Pure mapping from block facts to presentation; identity comes from the icon,
 * color carries only state.
 */
import {
  BookOpen,
  Brain,
  FileText,
  Globe,
  Image,
  Layers,
  Search,
  Terminal,
  Users,
  Wand2,
  Wrench,
  Zap,
  type LucideIcon,
} from 'lucide-react'
import type { ChatBlock } from '../utils/messageHelpers'

export type TimelineNodeKind = 'icon' | 'dot'

export interface RowPresentation {
  node: TimelineNodeKind
  icon: LucideIcon
  label: string
  activeLabel: string
}

const TOOL_ICON_RULES: Array<[RegExp, LucideIcon]> = [
  [/terminal|shell|command|execute/i, Terminal],
  [/file|read|write|edit|directory|glob|fs/i, FileText],
  [/browser|web|navigate|url|fetch|http/i, Globe],
  [/search|grep|find|discover/i, Search],
  [/delegate|agent|worker|network/i, Users],
  [/corpus|memory|knowledge/i, BookOpen],
  [/generate|image|video|media/i, Image],
  [/skill/i, Wand2],
  [/trigger|wake|schedule/i, Zap],
]

export function resolveToolIcon(toolName: string): LucideIcon {
  for (const [pattern, icon] of TOOL_ICON_RULES) {
    if (pattern.test(toolName)) return icon
  }
  return Wrench
}

export function titleCaseToolName(toolName?: string): string {
  if (!toolName) return 'Tool'
  return toolName
    .replace(/[_-]+/g, ' ')
    .trim()
    .replace(/\b\w/g, (char) => char.toUpperCase())
}

export function resolveRowPresentation(
  block: ChatBlock,
  labels: { thinkingActive: string; thinkingDone: string }
): RowPresentation {
  const record = block as unknown as Record<string, unknown>
  const type = String(block.type || '')

  if (type === 'thinking') {
    return {
      node: 'dot',
      icon: Brain,
      label: labels.thinkingDone,
      activeLabel: labels.thinkingActive,
    }
  }

  if (type === 'parallel_container') {
    return { node: 'icon', icon: Layers, label: 'Parallel', activeLabel: 'Parallel' }
  }

  if (type === 'processor_start') {
    const name = typeof record.processorName === 'string' && record.processorName.trim()
      ? record.processorName.trim()
      : 'Processor'
    return { node: 'dot', icon: Zap, label: name, activeLabel: name }
  }

  const toolName = typeof record.toolName === 'string' ? record.toolName : ''
  const label = titleCaseToolName(toolName)
  return {
    node: 'icon',
    icon: resolveToolIcon(toolName),
    label,
    activeLabel: label,
  }
}
