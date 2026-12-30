import ProfileCard from '../cards/ProfileCard'
import SocialAuthCard from '../cards/SocialAuthCard'
import TokenCard from '../cards/TokenCard'

interface AccountSectionProps {
  user: Record<string, unknown> | null
  onUserUpdated: (user: Record<string, unknown>) => void
}

export default function AccountSection({ user, onUserUpdated }: AccountSectionProps) {
  return (
    <div className="dashboard-bento-grid">
      <div className="dashboard-col-9">
        <ProfileCard user={user} onUserUpdated={onUserUpdated} />
      </div>
      <div className="dashboard-col-3">
        <TokenCard />
      </div>
      <div className="dashboard-col-12">
        <SocialAuthCard />
      </div>
    </div>
  )
}
