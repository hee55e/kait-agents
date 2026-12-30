import type { LucideIcon } from 'lucide-react'
import { Activity, Bot, ChartNoAxesCombined, Code2, ShieldCheck, UserCircle2, Wallet } from 'lucide-react'
import type { TranslationKey } from '../../../locales'

export type DashboardSectionId = 'overview' | 'usage' | 'cost' | 'account' | 'ai' | 'security' | 'developer'

export interface DashboardSectionDefinition {
  id: DashboardSectionId
  titleKey: TranslationKey
  descriptionKey: TranslationKey
  icon: LucideIcon
}

export const DASHBOARD_SECTIONS: readonly DashboardSectionDefinition[] = Object.freeze([
  {
    id: 'overview',
    titleKey: 'dashboard.sections.overview.title',
    descriptionKey: 'dashboard.sections.overview.description',
    icon: ChartNoAxesCombined,
  },
  {
    id: 'usage',
    titleKey: 'dashboard.sections.usage.title',
    descriptionKey: 'dashboard.sections.usage.description',
    icon: Activity,
  },
  {
    id: 'cost',
    titleKey: 'dashboard.sections.cost.title',
    descriptionKey: 'dashboard.sections.cost.description',
    icon: Wallet,
  },
  {
    id: 'account',
    titleKey: 'dashboard.sections.account.title',
    descriptionKey: 'dashboard.sections.account.description',
    icon: UserCircle2,
  },
  {
    id: 'ai',
    titleKey: 'dashboard.sections.ai.title',
    descriptionKey: 'dashboard.sections.ai.description',
    icon: Bot,
  },
  {
    id: 'security',
    titleKey: 'dashboard.sections.security.title',
    descriptionKey: 'dashboard.sections.security.description',
    icon: ShieldCheck,
  },
  {
    id: 'developer',
    titleKey: 'dashboard.sections.developer.title',
    descriptionKey: 'dashboard.sections.developer.description',
    icon: Code2,
  },
])

const SECTION_ID_SET = new Set<DashboardSectionId>(DASHBOARD_SECTIONS.map((section) => section.id))

export const DEFAULT_DASHBOARD_SECTION: DashboardSectionId = 'overview'

export function isDashboardSectionId(value: unknown): value is DashboardSectionId {
  return typeof value === 'string' && SECTION_ID_SET.has(value as DashboardSectionId)
}
