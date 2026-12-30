import { Loader2, Save, Trash2 } from 'lucide-react'
import clsx from 'clsx'

import { useTranslation } from '../../../locales'
import type { WorldEditorState } from './worldTypes'

interface WorldSaveBarProps {
  className?: string
  editor: WorldEditorState
  selectedBindingSetName: string | null
  actionPending: boolean
  onDelete: (bindingSetName: string) => Promise<void> | void
  onSave: () => Promise<void> | void
}

export function WorldSaveBar({
  className,
  editor,
  selectedBindingSetName,
  actionPending,
  onDelete,
  onSave,
}: WorldSaveBarProps) {
  const { t } = useTranslation()
  const hasDeleteTarget = editor.mode === 'existing' && Boolean(selectedBindingSetName)

  return (
    <footer className={clsx('world-connector-savebar settings-save-bar settings-save-bar--embedded', className)}>
      <div className="world-connector-savebar-copy">
        <span className="world-connector-savebar-eyebrow">{t('worldConnector.context.saveEyebrow')}</span>
        <span className="settings-save-hint">{t('worldConnector.sections.editor.subtitle')}</span>
      </div>
      <div className="world-connector-savebar-actions">
        {hasDeleteTarget && selectedBindingSetName && (
          <button
            type="button"
            className="btn-secondary-sm text-ide-error hover:text-ide-error"
            onClick={() => void onDelete(selectedBindingSetName)}
            disabled={actionPending}
          >
            <Trash2 size={14} />
            <span>{t('worldConnector.actions.delete')}</span>
          </button>
        )}
        <button type="button" className="settings-save-btn" onClick={() => void onSave()} disabled={actionPending}>
          {actionPending ? (
            <>
              <Loader2 size={14} className="animate-spin" />
              <span>{t('worldConnector.actions.saving')}</span>
            </>
          ) : (
            <>
              <Save size={14} />
              <span>{t('worldConnector.actions.save')}</span>
            </>
          )}
        </button>
      </div>
    </footer>
  )
}
