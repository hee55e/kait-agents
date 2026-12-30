import { memo, type ReactNode } from 'react'
import clsx from 'clsx'

import { useTranslation } from '../../locales'
import type { ActivityBarVisibilityMode } from '../../stores/uiStore'

export interface ActivityBarHostProps {
  children: ReactNode
  mode: ActivityBarVisibilityMode
  interactionLocked?: boolean
}

function ActivityBarHost({
  children,
  mode,
  interactionLocked = false,
}: ActivityBarHostProps) {
  const { t } = useTranslation()

  if (mode === 'hidden') return null

  const autoHide = mode === 'auto-hide'
  const edgeTriggerLabel = t('activityBar.visibility.edgeTrigger')

  const host = (
    <div
      data-bento-region={autoHide ? 'nav-overlay' : 'nav'}
      data-activity-bar-mode={mode}
      data-activity-bar-layer={autoHide ? 'shell-overlay' : 'layout'}
      className={clsx(
        'activity-bar-host layout-zone-surface',
        autoHide ? 'activity-bar-host--auto-hide' : 'activity-bar-host--pinned',
      )}
      style={interactionLocked ? { pointerEvents: 'none' } : undefined}
    >
      {autoHide ? (
        <button
          type="button"
          className="activity-bar-host__edge-trigger"
          aria-label={edgeTriggerLabel}
          title={edgeTriggerLabel}
        />
      ) : null}
      <div className="activity-bar-host__surface">
        {children}
      </div>
    </div>
  )

  return host
}

export default memo(ActivityBarHost)
