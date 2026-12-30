import { AlertCircle, Power, Star, Trash2 } from 'lucide-react'
import clsx from 'clsx'

import { useTranslation } from '../../../locales'
import { formatBindingSetLabel } from './worldModel'
import type { WorldActionScope, WorldBindingSet } from './worldTypes'

interface WorldBindingSetListProps {
  className?: string
  bindingSets: WorldBindingSet[]
  selectedBindingSetName: string | null
  editorMode: 'new' | 'existing'
  actionPending: boolean
  onSelect: (bindingSetName: string) => Promise<void> | void
  onActivate: (scope: WorldActionScope, bindingSetName: string) => Promise<void> | void

  processorActivationLabel?: string
  onDelete: (bindingSetName: string) => Promise<void> | void
}

export function WorldBindingSetList({
  className,
  bindingSets,
  selectedBindingSetName,
  editorMode,
  actionPending,
  onSelect,
  onActivate,

  processorActivationLabel,
  onDelete,
}: WorldBindingSetListProps) {
  const { t } = useTranslation()

  return (
    <section className={clsx('settings-group', className)}>
      <div className="settings-group-label">{t('worldConnector.sections.bindingSets.title')}</div>
      <div className="world-connector-section-body">
        {bindingSets.length === 0 ? (
          <div className="settings-empty settings-empty--muted">
            <AlertCircle size={16} className="settings-empty-icon" />
            <div className="settings-empty-text">{t('worldConnector.sections.bindingSets.empty')}</div>
          </div>
        ) : (
          <div className="world-connector-binding-list">
            {bindingSets.map((bindingSet) => {
              const isSelected = bindingSet.name === selectedBindingSetName && editorMode === 'existing'
              return (
                <article
                  key={bindingSet.name}
                  className={clsx('settings-row world-connector-binding-row', isSelected && 'world-connector-binding-row--selected')}
                >
                  <div className="settings-row-content">
                    <div className="world-connector-binding-titleline">
                      <div className="settings-row-title">{formatBindingSetLabel(bindingSet)}</div>
                      {bindingSet.is_default && (
                        <span className="world-connector-badge world-connector-badge--default">
                          {t('worldConnector.badges.default')}
                        </span>
                      )}
                      {bindingSet.is_active && (
                        <span className="world-connector-badge world-connector-badge--active">
                          {t('worldConnector.badges.active')}
                        </span>
                      )}
                    </div>
                    <div className="settings-row-subtitle">
                      <span className="font-mono">{bindingSet.name}</span>
                      {bindingSet.description ? ` · ${bindingSet.description}` : ''}
                    </div>
                  </div>
                  <div className="settings-row-actions world-connector-binding-actions">
                    <button
                      type="button"
                      className="btn-secondary-sm world-connector-binding-action world-connector-binding-action--select"
                      onClick={() => void onSelect(bindingSet.name)}
                      disabled={actionPending}
                    >
                      {isSelected ? t('worldConnector.actions.selected') : t('worldConnector.actions.select')}
                    </button>
                    <button
                      type="button"
                      className="btn-secondary-sm world-connector-binding-action world-connector-binding-action--default flex items-center gap-1.5"
                      onClick={() => void onActivate('user_default', bindingSet.name)}
                      disabled={actionPending}
                    >
                      <Star size={13} />
                      <span>{t('worldConnector.actions.activateUserDefault')}</span>
                    </button>
                    <button
                      type="button"
                      className="btn-secondary-sm world-connector-binding-action world-connector-binding-action--processor flex items-center gap-1.5"
                      onClick={() => void onActivate('processor', bindingSet.name)}
                      disabled={actionPending}
                    >
                      <Power size={13} />
                      <span>{processorActivationLabel || t('worldConnector.actions.activateProcessor')}</span>
                    </button>
                    <button
                      type="button"
                      className="btn-secondary-sm world-connector-binding-action world-connector-binding-action--delete flex items-center gap-1.5 text-ide-error hover:text-ide-error"
                      onClick={() => void onDelete(bindingSet.name)}
                      disabled={actionPending}
                    >
                      <Trash2 size={13} />
                      <span>{t('worldConnector.actions.delete')}</span>
                    </button>
                  </div>
                </article>
              )
            })}
          </div>
        )}
        <p className="world-connector-note">{t('worldConnector.processorScopeNote')}</p>
      </div>
    </section>
  )
}
