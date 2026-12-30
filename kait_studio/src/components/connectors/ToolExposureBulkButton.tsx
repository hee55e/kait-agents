import clsx from 'clsx'
import { Eye, EyeOff } from 'lucide-react'
import type { MouseEvent } from 'react'

import { useTranslation } from '../../locales'
import type { ConnectorToolExposureState } from './shared/toolExposurePolicy'

interface ToolExposureBulkButtonProps {
  state: ConnectorToolExposureState
  disabled?: boolean
  className?: string
  onClick: () => void
}

export default function ToolExposureBulkButton({
  state,
  disabled = false,
  className,
  onClick,
}: ToolExposureBulkButtonProps) {
  const { t } = useTranslation()
  const willFold = state === 'all-expanded'
  const actionLabel = willFold
    ? t('connectors.binding.exposureFoldAction')
    : t('connectors.binding.exposureExpandAction')
  const stateLabel = state === 'all-expanded'
    ? t('connectors.binding.exposureStateExpanded')
    : state === 'all-folded'
      ? t('connectors.binding.exposureStateFolded')
      : t('connectors.binding.exposureStateMixed')

  const handleClick = (event: MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation()
    onClick()
  }

  return (
    <button
      type="button"
      className={clsx(
        'tool-exposure-bulk-button',
        `tool-exposure-bulk-button--${state}`,
        className,
      )}
      data-exposure-state={state}
      aria-pressed={state === 'mixed' ? 'mixed' : state === 'all-expanded'}
      aria-label={actionLabel}
      title={`${stateLabel} · ${actionLabel}`}
      disabled={disabled}
      onClick={handleClick}
    >
      {willFold ? <EyeOff size={13} aria-hidden="true" /> : <Eye size={13} aria-hidden="true" />}
      <span className="tool-exposure-bulk-button-label">{actionLabel}</span>
      <span className="tool-exposure-bulk-button-state">{stateLabel}</span>
    </button>
  )
}
