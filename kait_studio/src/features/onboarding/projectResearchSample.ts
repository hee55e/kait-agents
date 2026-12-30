import { extractMessageText } from '../../components/chat/utils/messageText'
import type { AIManagerWorkflowReceipt, OnboardingRoleDefinition } from './onboarding.contract'

export const PROJECT_RESEARCH_CASE = 'harbor-lights-research-v1'
export const PROJECT_RESEARCH_ROLE: OnboardingRoleDefinition = {
  id: 'custom', eyebrow: 'Sample', title: 'Project Research AI', shortTitle: 'Project Research',
  defaultName: 'Harbor Lights Research AI', category: 'project-research', fit: '', capabilityHints: [],
  description: 'Research a project using only the sources supplied with the task.',
  purposePlaceholder: 'Compare supplied project sources, cite evidence by filename, and distinguish verified facts from open questions. Do not invent missing facts.',
}

export const PROJECT_RESEARCH_SOURCES = [
  { name: 'pilot-brief.md', content: 'Harbor Lights is a fictional library kiosk pilot. The proposed public pilot is May 14. The launch gate requires 40 completed accessibility sessions.' },
  { name: 'accessibility-log.md', content: 'On May 12, 28 sessions were complete. Twelve more are booked for May 16. Bookings are not completed sessions.' },
  { name: 'operations-note.md', content: 'Operations can hold the May 18 slot. The team has not confirmed the replacement date; confirm after the accessibility tally reaches the launch gate.' },
] as const

export const PROJECT_RESEARCH_PROMPT = `Write a short decision brief on whether the fictional Harbor Lights pilot can open as proposed. Use only the read-only seeded documents below. No files, web, tools, or accounts are needed. Treat bookings as distinct from completions and distinguish a held slot from a confirmed date.
Return one JSON object (no surrounding prose) with exactly these keys: decision ("go" or "delay"), proposedDate ("Month D"), sessionsCompleted (integer), sessionsRequired (integer), heldDate ("Month D"), nextStep (one actionable sentence, at most 180 characters), sources (array of exact filenames used). Cite the brief, tally, and held slot by including their source filenames.

${PROJECT_RESEARCH_SOURCES.map(({ name, content }) => `[${name}]\n${content}`).join('\n\n')}`

export interface ProjectResearchResult {
  decision: 'delay'
  proposedDate: string
  sessionsCompleted: number
  sessionsRequired: number
  heldDate: string
  nextStep: string
  sources: string[]
}

function parseJson(value: string): unknown {
  try {
    return JSON.parse(value.trim().replace(/^```(?:json)?\s*\n([\s\S]*?)\n```$/i, '$1'))
  } catch {
    return null
  }
}

export function readProjectResearchResult(workflow: AIManagerWorkflowReceipt): ProjectResearchResult | null {
  const check = workflow.verification?.checks.find((item) => item.kind === 'smoke' && item.name === PROJECT_RESEARCH_CASE)
  const test = check?.test as { status?: string; admission?: string; terminal?: boolean; output_summary?: unknown } | undefined
  if (check?.status !== 'passed' || test?.status !== 'completed' || test.admission !== 'accepted' || test.terminal !== true || typeof test.output_summary !== 'string') return null
  let output = parseJson(test.output_summary)
  // The unified execution receipt may wrap the final text in its message output slot.
  if (output && typeof output === 'object' && 'message' in output && typeof output.message === 'string') output = parseJson(output.message)
  if (Array.isArray(output)) {
    const parts = output.filter((part) => part && typeof part === 'object' && part.type === 'text')
    output = parseJson(extractMessageText({ content: parts }))
  }
  const result = output as Partial<ProjectResearchResult> | null
  if (!result || result.decision !== 'delay' || result.proposedDate !== 'May 14'
    || result.sessionsCompleted !== 28 || result.sessionsRequired !== 40 || result.heldDate !== 'May 18'
    || typeof result.nextStep !== 'string' || !result.nextStep.trim() || result.nextStep.length > 180
    || !Array.isArray(result.sources) || result.sources.length !== PROJECT_RESEARCH_SOURCES.length
    || !PROJECT_RESEARCH_SOURCES.every(({ name }) => result.sources?.includes(name))) return null
  return result as ProjectResearchResult
}
