import { memo, useEffect, useRef, useState, type FormEvent } from 'react'

import { Modal, ModalBody, ModalFooter } from '../../../ui/Modal'

interface BookmarkEditorModalSubmitValue {
  title: string
  url: string
}

interface BookmarkEditorModalProps {
  open: boolean
  title: string
  message?: string
  initialTitle: string
  initialUrl: string
  confirmText: string
  busy?: boolean
  onClose: () => void
  onSubmit: (value: BookmarkEditorModalSubmitValue) => void | Promise<void>
}

function BookmarkEditorModal({
  open,
  title,
  message,
  initialTitle,
  initialUrl,
  confirmText,
  busy = false,
  onClose,
  onSubmit,
}: BookmarkEditorModalProps) {
  const [formState, setFormState] = useState({ title: initialTitle, url: initialUrl })
  const titleInputRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    setFormState({ title: initialTitle, url: initialUrl })
  }, [initialTitle, initialUrl, open])

  useEffect(() => {
    if (!open) return
    const timeoutId = window.setTimeout(() => {
      titleInputRef.current?.focus()
      titleInputRef.current?.select()
    }, 0)
    return () => window.clearTimeout(timeoutId)
  }, [open])

  const trimmedTitle = formState.title.trim()
  const trimmedUrl = formState.url.trim()

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (busy || !trimmedTitle || !trimmedUrl) return
    await onSubmit({ title: trimmedTitle, url: trimmedUrl })
  }

  return (
    <Modal
      open={open}
      onClose={busy ? undefined : onClose}
      title={title}
      size="md"
      closeOnOverlay={!busy}
      closeOnEsc={!busy}
      showCloseButton={!busy}
    >
      <form onSubmit={handleSubmit}>
        <ModalBody className="space-y-3">
          {message ? <p className="text-sm text-ide-muted">{message}</p> : null}
          <label className="flex flex-col gap-2 text-sm text-ide-text">
            <span>Title</span>
            <input
              ref={titleInputRef}
              type="text"
              value={formState.title}
              onChange={(event) => setFormState((current) => ({ ...current, title: event.target.value }))}
              className="w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text outline-none focus:border-ide-accent"
              disabled={busy}
              placeholder="Bookmark title"
            />
          </label>
          <label className="flex flex-col gap-2 text-sm text-ide-text">
            <span>URL</span>
            <input
              type="text"
              value={formState.url}
              onChange={(event) => setFormState((current) => ({ ...current, url: event.target.value }))}
              className="w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text outline-none focus:border-ide-accent"
              disabled={busy}
              placeholder="https://example.com"
              spellCheck={false}
              autoCapitalize="none"
              autoCorrect="off"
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
            disabled={busy || !trimmedTitle || !trimmedUrl}
            className="rounded-lg bg-ide-accent px-3 py-2 text-sm text-white hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busy ? 'Saving...' : confirmText}
          </button>
        </ModalFooter>
      </form>
    </Modal>
  )
}

export type { BookmarkEditorModalSubmitValue }

export default memo(BookmarkEditorModal)
