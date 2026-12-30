import { AlertCircle, Check, Info, X } from 'lucide-react'

interface ConnectorStatusToastProps {
  error: string | null
  success: string | null
  notice?: string | null
  className?: string
  dismissLabel?: string
  onDismissError?: () => void
  onDismissSuccess?: () => void
  onDismissNotice?: () => void
}

export function ConnectorStatusToast({
  error,
  success,
  notice,
  className,
  dismissLabel = 'Dismiss',
  onDismissError,
  onDismissSuccess,
  onDismissNotice,
}: ConnectorStatusToastProps) {
  if (!error && !success && !notice) return null

  const stackClassName = ['connector-feedback-stack', className].filter(Boolean).join(' ')

  const dismissButton = (onDismiss?: () => void) => (
    onDismiss ? (
      <button
        type="button"
        className="settings-toast__dismiss"
        onClick={onDismiss}
        aria-label={dismissLabel}
        title={dismissLabel}
      >
        <X size={14} aria-hidden="true" />
      </button>
    ) : null
  )

  return (
    <div className={stackClassName}>
      {error && (
        <div className="settings-toast settings-toast--error" role="alert" aria-atomic="true">
          <AlertCircle size={15} className="settings-toast__icon" aria-hidden="true" />
          <span className="settings-toast__message">{error}</span>
          {dismissButton(onDismissError)}
        </div>
      )}
      {success && (
        <div className="settings-toast settings-toast--success" role="status" aria-atomic="true">
          <Check size={15} className="settings-toast__icon" aria-hidden="true" />
          <span className="settings-toast__message">{success}</span>
          {dismissButton(onDismissSuccess)}
        </div>
      )}
      {notice && (
        <div className="settings-toast settings-toast--notice" role="status" aria-atomic="true">
          <Info size={15} className="settings-toast__icon" aria-hidden="true" />
          <span className="settings-toast__message">{notice}</span>
          {dismissButton(onDismissNotice)}
        </div>
      )}
    </div>
  )
}
