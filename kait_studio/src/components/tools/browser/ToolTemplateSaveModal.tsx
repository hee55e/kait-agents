import { useEffect, useState } from 'react'
import { BookmarkPlus, Loader2, Save, X } from 'lucide-react'
import { Modal } from '../../ui/Modal'

interface ToolTemplateSaveModalProps {
  open: boolean
  onClose: () => void
  onSubmit: (payload: { name: string; category: string; description?: string }) => Promise<void>
  defaultCategory?: string
}

function ToolTemplateSaveModal({
  open,
  onClose,
  onSubmit,
  defaultCategory = 'general',
}: ToolTemplateSaveModalProps) {
  const [name, setName] = useState('')
  const [category, setCategory] = useState(defaultCategory)
  const [description, setDescription] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!open) return
    setName('')
    setCategory(defaultCategory || 'general')
    setDescription('')
    setError(null)
    setSaving(false)
  }, [open, defaultCategory])

  const handleSubmit = async () => {
    const normalizedName = name.trim()
    const normalizedCategory = category.trim() || 'general'

    if (!normalizedName) {
      setError('Template name is required.')
      return
    }

    setSaving(true)
    setError(null)
    try {
      await onSubmit({
        name: normalizedName,
        category: normalizedCategory,
        description: description.trim() || undefined,
      })
      onClose()
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Failed to save template.'
      setError(message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="md"
      className="modal-solid !max-w-[560px] p-0 overflow-hidden border border-ide-border"
    >
      <div className="px-5 py-4 border-b border-ide-border flex items-center justify-between">
        <div className="flex items-center gap-2">
          <BookmarkPlus size={16} className="text-ide-accent" />
          <h3 className="text-sm font-semibold text-ide-text">Save Tool Template</h3>
        </div>
        <button
          onClick={onClose}
          className="p-1.5 rounded-md text-ide-muted hover:text-ide-text hover:bg-ide-hover transition-colors"
        >
          <X size={14} />
        </button>
      </div>

      <div className="px-5 py-4 space-y-3">
        <div>
          <label className="block text-xs text-ide-muted mb-1">Template Name</label>
          <input
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="e.g. Daily Dev Kit"
            className="w-full h-9 px-3 rounded-lg bg-ide-panel border border-ide-border text-sm text-ide-text focus:outline-none focus:border-ide-accent"
          />
        </div>

        <div>
          <label className="block text-xs text-ide-muted mb-1">Category</label>
          <input
            value={category}
            onChange={(event) => setCategory(event.target.value)}
            placeholder="e.g. engineering/backend"
            className="w-full h-9 px-3 rounded-lg bg-ide-panel border border-ide-border text-sm text-ide-text focus:outline-none focus:border-ide-accent"
          />
        </div>

        <div>
          <label className="block text-xs text-ide-muted mb-1">Description (Optional)</label>
          <textarea
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            placeholder="What is this template for?"
            rows={3}
            className="w-full px-3 py-2 rounded-lg bg-ide-panel border border-ide-border text-sm text-ide-text focus:outline-none focus:border-ide-accent resize-none"
          />
        </div>

        {error && (
          <div className="text-xs text-red-300 bg-red-500/10 border border-red-500/20 rounded-lg px-3 py-2">
            {error}
          </div>
        )}
      </div>

      <div className="px-5 py-3 border-t border-ide-border bg-ide-bg flex items-center justify-end gap-2">
        <button
          onClick={onClose}
          disabled={saving}
          className="h-9 px-3 text-xs rounded-lg text-ide-muted hover:text-ide-text hover:bg-ide-hover transition-colors disabled:opacity-50"
        >
          Cancel
        </button>
        <button
          onClick={handleSubmit}
          disabled={saving}
          className="h-9 px-4 text-xs rounded-lg bg-ide-accent text-white transition-colors flex items-center gap-2 disabled:opacity-60"
        >
          {saving ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />}
          Save Template
        </button>
      </div>
    </Modal>
  )
}

export default ToolTemplateSaveModal
