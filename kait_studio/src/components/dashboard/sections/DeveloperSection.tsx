import ErrorLedgerPanel from '../../error_ledger/ErrorLedgerPanel'
import BackendLogsCard from '../cards/BackendLogsCard'
import DesktopPerformanceCard from '../cards/DesktopPerformanceCard'
import DeveloperWorkbenchCard from '../cards/DeveloperWorkbenchCard'
import RuntimeMonitorCard from '../cards/RuntimeMonitorCard'
import RuntimeFlagsCard from '../cards/RuntimeFlagsCard'

interface DeveloperSectionProps {
  user: Record<string, unknown> | null
}

export default function DeveloperSection({ user }: DeveloperSectionProps) {
  const showRuntimeMonitor = user?.is_admin === true

  return (
    <div className="dashboard-bento-grid">
      {showRuntimeMonitor && (
        <div className="dashboard-col-12">
          <ErrorLedgerPanel />
        </div>
      )}
      <div className="dashboard-col-12">
        <RuntimeFlagsCard />
      </div>
      <div className="dashboard-col-12">
        <DeveloperWorkbenchCard />
      </div>
      <div className="dashboard-col-12">
        <DesktopPerformanceCard />
      </div>
      {showRuntimeMonitor && (
        <div className="dashboard-col-12">
          <RuntimeMonitorCard user={user} />
        </div>
      )}
      <div className="dashboard-col-12">
        <BackendLogsCard />
      </div>
    </div>
  )
}
