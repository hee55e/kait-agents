import type { AIManagerCatalogItem, OnboardingRoleDefinition, OnboardingRoleId } from './onboarding.contract'

export const ONBOARDING_ROLE_ORDER: OnboardingRoleId[] = [
  'partner',
  'assistant',
  'worker',
  'orchestrator',
  'designer',
  'custom',
]

export const ONBOARDING_ROLES: Record<OnboardingRoleId, OnboardingRoleDefinition> = {
  partner: {
    id: 'partner',
    eyebrow: 'Recommended first AI',
    title: 'Thinking partner',
    shortTitle: 'Partner',
    description: 'A dependable collaborator for decisions, writing, and clear next actions.',
    fit: 'Broad enough for a first AI, but still accountable to one goal.',
    defaultName: 'Partner AI',
    category: 'ai_os.partner',
    purposePlaceholder: 'Help me clarify decisions, retain useful context, and turn discussion into verified next actions.',
    capabilityHints: ['web', 'corpus', 'plan'],
  },
  assistant: {
    id: 'assistant',
    eyebrow: 'Routine operator',
    title: 'Practical assistant',
    shortTitle: 'Assistant',
    description: 'A lightweight operator for schedules, messages, reminders, and coordination.',
    fit: 'Best for repeated personal or work routines.',
    defaultName: 'Assistant AI',
    category: 'ai_os.assistant',
    purposePlaceholder: 'Keep routine work organized, surface deadlines, and prepare the next action without losing context.',
    capabilityHints: ['plan', 'session', 'connector'],
  },
  worker: {
    id: 'worker',
    eyebrow: 'Execution mode',
    title: 'Focused worker',
    shortTitle: 'Worker',
    description: 'A task AI for code, files, commands, and concrete delivery.',
    fit: 'Use when completed work and verification matter most.',
    defaultName: 'Worker AI',
    category: 'ai_os.worker',
    purposePlaceholder: 'Complete bounded implementation tasks, verify the result, and report evidence and remaining risk.',
    capabilityHints: ['shell', 'file', 'plan'],
  },
  orchestrator: {
    id: 'orchestrator',
    eyebrow: 'Multi-AI control',
    title: 'Orchestrator',
    shortTitle: 'Orchestrator',
    description: 'A coordinator for delegation, sessions, and larger execution paths.',
    fit: 'Use when one AI must keep several workers coherent.',
    defaultName: 'Orchestrator AI',
    category: 'ai_os.orchestrator',
    purposePlaceholder: 'Decompose larger goals, assign bounded work, preserve decisions, and integrate evidence into one result.',
    capabilityHints: ['ai_network', 'plan', 'session'],
  },
  designer: {
    id: 'designer',
    eyebrow: 'Visual structure',
    title: 'Design architect',
    shortTitle: 'Designer',
    description: 'A product design AI for hierarchy, copy, layout, and visual repair.',
    fit: 'Use when interfaces, content, or brand structure matter most.',
    defaultName: 'Designer AI',
    category: 'ai_os.design',
    purposePlaceholder: 'Turn unclear product intent into a coherent experience, implement the real owner, and verify the rendered result.',
    capabilityHints: ['browser', 'file', 'generate'],
  },
  custom: {
    id: 'custom',
    eyebrow: 'Start from intent',
    title: 'Custom AI',
    shortTitle: 'Custom',
    description: 'A minimal role preset that leaves the mission and capabilities to you.',
    fit: 'Choose this when the job already has a precise boundary.',
    defaultName: 'Custom AI',
    category: 'ai_os.custom',
    purposePlaceholder: 'Describe the job, the decisions this AI owns, and how a successful first run should be proven.',
    capabilityHints: [],
  },
}

export function getRoleById(roleId: OnboardingRoleId): OnboardingRoleDefinition {
  return ONBOARDING_ROLES[roleId]
}

export function compileRoleCapabilitySelection(
  role: OnboardingRoleDefinition,
  catalog: AIManagerCatalogItem[],
): string[] {
  const available = catalog.filter((item) => item.kind === 'tool' && item.id)
  const selected: string[] = []
  for (const hint of role.capabilityHints) {
    const match = available.find((item) => {
      const haystack = `${item.id} ${item.name} ${(item.tags || []).join(' ')}`.toLowerCase()
      return haystack.includes(hint.toLowerCase())
    })
    if (match?.id && !selected.includes(match.id)) selected.push(match.id)
  }
  return selected.slice(0, 4)
}
