import type { DashboardSectionId } from '../config/dashboardSections'
import ActivityTimelineCard from '../cards/ActivityTimelineCard'
import OverviewNavigatorCard from '../cards/OverviewNavigatorCard'
import OverviewVisualAssetsCard from '../cards/OverviewVisualAssetsCard'
import UsageSnapshotCard from '../cards/UsageSnapshotCard'
import OverviewProfileHero from '../cards/OverviewProfileHero'

interface OverviewSectionProps {
  user: Record<string, unknown> | null
  onSelectSection: (sectionId: DashboardSectionId) => void
}

export default function OverviewSection({ user, onSelectSection }: OverviewSectionProps) {
  return (
    <div className="dashboard-bento-grid">
      <OverviewProfileHero user={user} />
      <UsageSnapshotCard />
      <ActivityTimelineCard />
      <OverviewNavigatorCard onSelectSection={onSelectSection} />
      <OverviewVisualAssetsCard />
    </div>
  )
}
