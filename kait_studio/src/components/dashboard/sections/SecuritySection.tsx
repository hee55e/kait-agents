import ApiKeysCard from '../cards/ApiKeysCard'
import EnvSecretsCard from '../cards/EnvSecretsCard'
import SecurityOverviewCard from '../cards/SecurityOverviewCard'

export default function SecuritySection() {
  return (
    <div className="dashboard-bento-grid">
      <div className="dashboard-col-12">
        <SecurityOverviewCard />
      </div>
      <div className="dashboard-col-7">
        <EnvSecretsCard />
      </div>
      <div className="dashboard-col-5">
        <ApiKeysCard />
      </div>
    </div>
  )
}
