import { useTranslation } from '../../../../locales'
import { WorldBindingSetEditor } from '../WorldBindingSetEditor'
import { WorldBindingSetList } from '../WorldBindingSetList'
import type { WorldBindingSet, WorldEditorFieldChange, WorldEditorState, WorldActionScope } from '../worldTypes'

interface WorldBindingSetsTabProps {
  bindingSets: WorldBindingSet[]
  selectedBindingSetName: string | null
  editor: WorldEditorState
  actionPending: boolean
  onSelect: (bindingSetName: string) => Promise<void> | void
  onActivate: (scope: WorldActionScope, bindingSetName: string) => Promise<void> | void

  processorActivationLabel?: string
  onDelete: (bindingSetName: string) => Promise<void> | void
  onFieldChange: WorldEditorFieldChange
}

export function WorldBindingSetsTab({
  bindingSets,
  selectedBindingSetName,
  editor,
  actionPending,
  onSelect,
  onActivate,

  processorActivationLabel,
  onDelete,
  onFieldChange,
}: WorldBindingSetsTabProps) {
  const { t } = useTranslation()

  return (
    <div className="world-workbench-tab-stack">
      <div className="world-workbench-tab-heading">
        <div>
          <span className="world-workbench-tab-eyebrow">{t('worldConnector.workbench.bindingSetsEyebrow')}</span>
          <h3>{t('worldConnector.workbench.bindingSetsTitle')}</h3>
        </div>
        <p>{t('worldConnector.workbench.bindingSetsDescription')}</p>
      </div>
      <div className="world-binding-sets-layout">
        <WorldBindingSetList
          className="world-connector-binding-sets"
          bindingSets={bindingSets}
          selectedBindingSetName={selectedBindingSetName}
          editorMode={editor.mode}
          actionPending={actionPending}
          onSelect={onSelect}
          onActivate={onActivate}

          processorActivationLabel={processorActivationLabel}
          onDelete={onDelete}
        />
        <WorldBindingSetEditor
          className="world-connector-editor"
          editor={editor}
          actionPending={actionPending}
          onFieldChange={onFieldChange}
        />
      </div>
    </div>
  )
}
