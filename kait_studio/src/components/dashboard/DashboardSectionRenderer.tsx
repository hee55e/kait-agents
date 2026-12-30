import type { DashboardSectionId } from './config/dashboardSections'
import AccountSection from './sections/AccountSection'
import AISection from './sections/AISection'
import CostSection from './sections/CostSection'
import DeveloperSection from './sections/DeveloperSection'
import OverviewSection from './sections/OverviewSection'
import SecuritySection from './sections/SecuritySection'
import UsageSection from './sections/UsageSection'

interface DashboardSectionRendererProps {
  sectionId: DashboardSectionId
  user: Record<string, unknown> | null
  onUserUpdated: (user: Record<string, unknown>) => void
  onSelectSection: (sectionId: DashboardSectionId) => void
}

export default function DashboardSectionRenderer({
  sectionId,
  user,
  onUserUpdated,
  onSelectSection,
}: DashboardSectionRendererProps) {
  if (sectionId === 'usage') {
    return <UsageSection />
  }
  if (sectionId === 'cost') {
    return <CostSection user={user} />
  }
  if (sectionId === 'account') {
    return <AccountSection user={user} onUserUpdated={onUserUpdated} />
  }
  if (sectionId === 'ai') {
    return <AISection />
  }
  if (sectionId === 'security') {
    return <SecuritySection />
  }
  if (sectionId === 'developer') {
    return <DeveloperSection user={user} />
  }
  return <OverviewSection user={user} onSelectSection={onSelectSection} />
}
