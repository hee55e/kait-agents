import { useState, type FormEvent } from 'react'
import { CheckCircle2, Loader2 } from 'lucide-react'

import { useTranslation } from '../../locales'

interface ErrorLedgerAckFormProps {
  fingerprint: string
  pending: boolean
  error: string | null
  onSubmit: (note: string, action: string | null) => Promise<void>
}

/**
 * The ack surface, worded so it cannot be mistaken for "resolved".
 *
 * The note is required in the markup, in the button state and on the server.
 * That redundancy is deliberate: the note is the only thing a later recurrence
 * can contradict, so an ack without one would record nothing at all.
 */
function ErrorLedgerAckForm({ fingerprint, pending, error, onSubmit }: ErrorLedgerAckFormProps) {
  const { t } = useTranslation()
  const [note, setNote] = useState('')
  const [action, setAction] = useState('')

  const trimmedNote = note.trim()
  const canSubmit = trimmedNote.length > 0 && !pending

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault()
    if (!canSubmit) return
    try {
      await onSubmit(trimmedNote, action.trim() || null)
      setNote('')
      setAction('')
    } catch {
      // The hook owns the error message; the form keeps the typed note so the
      // owner does not have to write the action description twice.
    }
  }

  return (
    <form className="error-ledger-ack" onSubmit={handleSubmit}>
      <div className="error-ledger-ack__headline">
        <CheckCircle2 size={13} />
        <span>{t('errorLedger.ack.headline')}</span>
      </div>
      <p className="error-ledger-ack__disclaimer">{t('errorLedger.ack.disclaimer')}</p>

      <label className="error-ledger-ack__label" htmlFor={`ack-note-${fingerprint}`}>
        {t('errorLedger.ack.noteLabel')}
        <span className="error-ledger-ack__required">{t('errorLedger.ack.required')}</span>
      </label>
      <textarea
        id={`ack-note-${fingerprint}`}
        className="error-ledger-ack__textarea"
        value={note}
        onChange={(event) => setNote(event.target.value)}
        placeholder={t('errorLedger.ack.notePlaceholder')}
        rows={3}
        required
      />

      <label className="error-ledger-ack__label" htmlFor={`ack-action-${fingerprint}`}>
        {t('errorLedger.ack.actionLabel')}
      </label>
      <input
        id={`ack-action-${fingerprint}`}
        className="error-ledger-ack__input"
        value={action}
        onChange={(event) => setAction(event.target.value)}
        placeholder={t('errorLedger.ack.actionPlaceholder')}
        maxLength={120}
      />

      {error ? <p className="error-ledger-ack__error">{error}</p> : null}

      <div className="error-ledger-ack__footer">
        <button type="submit" className="error-ledger-ack__submit" disabled={!canSubmit}>
          {pending ? <Loader2 size={13} className="error-ledger-spin" /> : <CheckCircle2 size={13} />}
          {t('errorLedger.ack.submit')}
        </button>
        {trimmedNote.length === 0 ? (
          <span className="error-ledger-ack__hint">{t('errorLedger.ack.noteRequiredHint')}</span>
        ) : null}
      </div>
    </form>
  )
}

export default ErrorLedgerAckForm
