import clsx from 'clsx'
import { Eye, EyeOff, Paperclip, X } from 'lucide-react'

export interface AttachmentRowChipItem {
  attachment_id: string
  label: string
  enabled: boolean
  live?: boolean
  removable?: boolean
  previewSrc?: string | null
}

interface AttachmentRowChipsProps {
  rows: AttachmentRowChipItem[]
  onToggle: (attachmentId: string) => void
  onRemove?: (attachmentId: string) => void
}

export function AttachmentRowChips({ rows, onToggle, onRemove }: AttachmentRowChipsProps) {
  if (rows.length === 0) return null

  return (
    <div className="mt-2 flex flex-wrap gap-1.5">
      {rows.map((row) => (
        <div key={row.attachment_id} className={clsx('viewport-binding-file-chip', !row.enabled && 'opacity-60')}>
          {row.previewSrc ? (
            <img
              src={row.previewSrc}
              alt="attachment preview"
              className="w-8 h-8 rounded object-cover border border-ide-border"
            />
          ) : (
            <Paperclip size={10} />
          )}
          <span className="truncate max-w-[180px]">
            {row.label}
            {row.live ? ' (live)' : ''}
          </span>
          <button
            type="button"
            onClick={() => onToggle(row.attachment_id)}
            className={clsx('hover:text-ide-accent', row.enabled ? 'text-ide-accent' : 'text-ide-muted')}
            title={row.enabled ? 'Disable for this turn' : 'Enable for this turn'}
          >
            {row.enabled ? <Eye size={10} /> : <EyeOff size={10} />}
          </button>
          {row.removable && onRemove ? (
            <button type="button" onClick={() => onRemove(row.attachment_id)} className="hover:text-ide-error">
              <X size={10} />
            </button>
          ) : null}
        </div>
      ))}
    </div>
  )
}
