import { memo, useEffect, useRef, useState, type FormEvent } from 'react'

import { Modal, ModalBody, ModalFooter } from '../../../ui/Modal'

interface BookmarkInputModalProps {
  open: boolean
  title: string
  message?: string
  label: string
  placeholder?: string
  initialValue: string
  confirmText: string
  busy?: boolean
  onClose: () => void
  onSubmit: (value: string) => void | Promise<void>
}

function BookmarkInputModal({
  open,
  title,
  message,
  label,
  placeholder,
  initialValue,
  confirmText,
  busy = false,
  onClose,
  onSubmit,
}: BookmarkInputModalProps) {
  const [value, setValue] = useState(initialValue)
  const inputRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    if (!open) return
    const timeoutId = window.setTimeout(() => {
      inputRef.current?.focus()
      inputRef.current?.select()
    }, 0)
    return () => window.clearTimeout(timeoutId)
  }, [open])

  const trimmedValue = value.trim()

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (busy || !trimmedValue) return
    await onSubmit(trimmedValue)
  }

  return (
    <Modal
      open={open}
      onClose={busy ? undefined : onClose}
      title={title}
      size="sm"
      closeOnOverlay={!busy}
      closeOnEsc={!busy}
      showCloseButton={!busy}
    >
      <form onSubmit={handleSubmit}>
        <ModalBody className="space-y-3">
          {message ? <p className="text-sm text-ide-muted">{message}</p> : null}
          <label className="flex flex-col gap-2 text-sm text-ide-text">
            <span>{label}</span>
            <input
              ref={inputRef}
              type="text"
              value={value}
              onChange={(event) => setValue(event.target.value)}
              placeholder={placeholder}
              className="w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text outline-none focus:border-ide-accent"
              disabled={busy}
            />
          </label>
        </ModalBody>
        <ModalFooter>
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            className="rounded-lg border border-ide-border px-3 py-2 text-sm text-ide-muted hover:bg-ide-hover hover:text-ide-text disabled:cursor-not-allowed disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={busy || !trimmedValue}
            className="rounded-lg bg-ide-accent px-3 py-2 text-sm text-white hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busy ? 'Saving...' : confirmText}
          </button>
        </ModalFooter>
      </form>
    </Modal>
  )
}

export default memo(BookmarkInputModal)
