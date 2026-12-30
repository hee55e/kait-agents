import ProfileActivityRhythm from './ProfileActivityRhythm'
import ProfileAIPatterns from './ProfileAIPatterns'
import ProfileInsightsPanel from './ProfileInsightsPanel'
import ProfileSummaryStrip from './ProfileSummaryStrip'
import type { ProfileMetricsProjection, ProfileMetricsState } from './profileMetricsTypes'

interface ProfileMetricsSurfaceProps {
  state: ProfileMetricsState
  projection: ProfileMetricsProjection | null
}

export default function ProfileMetricsSurface({ state, projection }: ProfileMetricsSurfaceProps) {
  // Metrics are an optional enhancement. Never reserve visible space for loading/error;
  // render only after real dashboard data has arrived.
  if (state.status !== 'ready' || !projection) return null

  return (
    <div className="space-y-4">
      <ProfileSummaryStrip items={projection.summaryItems} />
      <ProfileActivityRhythm days={projection.activityDays} />
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(260px,0.82fr)]">
        <ProfileInsightsPanel insights={projection.insights} />
        <ProfileAIPatterns topAis={projection.topAis} />
      </div>
    </div>
  )
}
