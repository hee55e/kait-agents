import clsx from 'clsx'
import type { ChangeEvent } from 'react'

import { useTranslation } from '../../../locales'
import type { WorldEditorFieldChange, WorldEditorState } from './worldTypes'

interface WorldBindingSetEditorProps {
  className?: string
  editor: WorldEditorState
  actionPending?: boolean
  onFieldChange: WorldEditorFieldChange
}

export function WorldBindingSetEditor({
  className,
  editor,
  onFieldChange,
}: WorldBindingSetEditorProps) {
  const { t } = useTranslation()

  return (
    <section className={clsx('settings-group', className)}>
      <div className="settings-group-label">{t('worldConnector.sections.editor.title')}</div>
      <div className="world-connector-section-body world-connector-editor-body">
        <div className="world-connector-editor-hint">
          {editor.mode === 'existing'
            ? t('worldConnector.sections.editor.existingHint')
            : t('worldConnector.sections.editor.newHint')}
        </div>

        <div className="world-connector-form-grid">
          <label className="world-connector-field" htmlFor="world-binding-set-name">
            <span id="world-binding-set-name-label">{t('worldConnector.fields.name')}</span>
            <input
              id="world-binding-set-name"
              aria-labelledby="world-binding-set-name-label"
              type="text"
              value={editor.name}
              onChange={(event: ChangeEvent<HTMLInputElement>) => onFieldChange('name', event.target.value)}
              readOnly={editor.mode === 'existing'}
              className="settings-input w-full font-mono"
            />
            <small>{editor.mode === 'existing' ? t('worldConnector.fields.nameReadonlyHint') : t('worldConnector.fields.nameHint')}</small>
          </label>

          <label className="world-connector-field" htmlFor="world-binding-set-display-name">
            <span id="world-binding-set-display-name-label">{t('worldConnector.fields.displayName')}</span>
            <input
              id="world-binding-set-display-name"
              aria-labelledby="world-binding-set-display-name-label"
              type="text"
              value={editor.displayName}
              onChange={(event: ChangeEvent<HTMLInputElement>) => onFieldChange('displayName', event.target.value)}
              className="settings-input w-full"
            />
          </label>

          <label className="world-connector-field world-connector-field--wide" htmlFor="world-binding-set-description">
            <span id="world-binding-set-description-label">{t('worldConnector.fields.description')}</span>
            <input
              id="world-binding-set-description"
              aria-labelledby="world-binding-set-description-label"
              type="text"
              value={editor.description}
              onChange={(event: ChangeEvent<HTMLInputElement>) => onFieldChange('description', event.target.value)}
              className="settings-input w-full"
            />
          </label>
        </div>

        <div className="world-connector-toggle-grid">
          <div className="settings-row world-connector-toggle-row">
            <div className="settings-row-content">
              <div className="settings-row-title">{t('worldConnector.fields.defaultToggle')}</div>
              <div className="settings-row-subtitle">{t('worldConnector.fields.defaultToggleHelp')}</div>
            </div>
            <label className="settings-toggle">
              <input
                type="checkbox"
                checked={editor.isDefault}
                onChange={(event) => onFieldChange('isDefault', event.target.checked)}
              />
              <span className="settings-toggle-knob" />
            </label>
          </div>
          <div className="settings-row world-connector-toggle-row">
            <div className="settings-row-content">
              <div className="settings-row-title">{t('worldConnector.fields.activeToggle')}</div>
              <div className="settings-row-subtitle">{t('worldConnector.fields.activeToggleHelp')}</div>
            </div>
            <label className="settings-toggle">
              <input
                type="checkbox"
                checked={editor.isActive}
                onChange={(event) => onFieldChange('isActive', event.target.checked)}
              />
              <span className="settings-toggle-knob" />
            </label>
          </div>
        </div>
      </div>
    </section>
  )
}
