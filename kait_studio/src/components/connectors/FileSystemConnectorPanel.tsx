import { useState, useEffect, useCallback, type ChangeEvent, type KeyboardEvent } from 'react'
import {
  FolderOpen,
  Plus,
  Trash2,
  Loader2,
  Save,
  Shield,
  FolderLock,
  HardDrive,
  RefreshCw,
  CircleSlash,
  SlidersHorizontal,
} from 'lucide-react'
import clsx from 'clsx'
import { useTranslation, type TranslationKey } from '../../locales'
import { ConnectorStatusToast } from './shared/ConnectorStatusToast'
import { useConnectorFeedback } from './shared/useConnectorFeedback'
import {
  FILESYSTEM_CONFIG_ENV_KEY,
  FILESYSTEM_DEFAULT_MAX_OUTPUT_CHARS,
  FILESYSTEM_MAX_MAX_OUTPUT_CHARS,
  FILESYSTEM_MIN_MAX_OUTPUT_CHARS,
  buildFilesystemConfigPayload,
  buildFilesystemEditorState,
  serializeFilesystemConfig,
  type FilesystemDangerousActionsState,
  type FilesystemPolicyValue,
} from './shared/filesystemConfigContract'
import { loadFilesystemConfigFromConnectorEnv } from './shared/filesystemConfigStore'
import { upsertConnectorEnvVariables } from './shared/userEnvStore'
import { getConnectorApiErrorMessage } from './shared/apiError'

/**
 * FileSystemConnectorPanel Types
 */
interface DangerousAction {
  key: keyof FilesystemDangerousActionsState
  labelKey: TranslationKey
  descriptionKey: TranslationKey
}

interface PolicyOption {
  value: FilesystemPolicyValue
  labelKey: TranslationKey
}
/**
 * Dangerous Action Policies
 */
const DANGEROUS_ACTIONS: DangerousAction[] = [
  {
    key: 'delete',
    labelKey: 'filesystemConnector.dangerousActions.delete.label',
    descriptionKey: 'filesystemConnector.dangerousActions.delete.description',
  },
  {
    key: 'rmtree',
    labelKey: 'filesystemConnector.dangerousActions.rmtree.label',
    descriptionKey: 'filesystemConnector.dangerousActions.rmtree.description',
  },
  {
    key: 'overwrite',
    labelKey: 'filesystemConnector.dangerousActions.overwrite.label',
    descriptionKey: 'filesystemConnector.dangerousActions.overwrite.description',
  },
]

const POLICY_OPTIONS: PolicyOption[] = [
  { value: 'allow', labelKey: 'filesystemConnector.policy.allow' },
  { value: 'ask', labelKey: 'filesystemConnector.policy.ask' },
  { value: 'deny', labelKey: 'filesystemConnector.policy.deny' },
]

/**
 * FileSystemConnectorPanel
 * iOS Settings Group style filesystem access configuration.
 */
function FileSystemConnectorPanel({ embedded = false }: { embedded?: boolean }) {
  const { t } = useTranslation()
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [loadFailed, setLoadFailed] = useState(false)
  const { error, success, clearError, clearAll, showError, showSuccess } = useConnectorFeedback()

  // Configuration state
  const [allowedPaths, setAllowedPaths] = useState<string[]>([])
  const [readOnly, setReadOnly] = useState(false)
  const [unrestricted, setUnrestricted] = useState(false)
  const [dangerousActions, setDangerousActions] = useState<FilesystemDangerousActionsState>({
    delete: 'ask',
    rmtree: 'ask',
    overwrite: 'allow',
  })
  const [maxOutputChars, setMaxOutputChars] = useState('')

  // New path input
  const [newPath, setNewPath] = useState('')

  // Load configuration
  const loadConfig = useCallback(async () => {
    try {
      setLoading(true)
      setLoadFailed(false)
      clearError()

      const normalizedConfig = await loadFilesystemConfigFromConnectorEnv()
      const editorState = buildFilesystemEditorState(normalizedConfig)
      setAllowedPaths(editorState.allowedPaths)
      setReadOnly(editorState.readOnly)
      setUnrestricted(editorState.unrestricted)
      setDangerousActions(editorState.dangerousActions)
      setMaxOutputChars(editorState.maxOutputChars)
    } catch (err) {
      setLoadFailed(true)
      console.error('Failed to load filesystem config:', err)
      showError(t('filesystemConnector.messages.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [clearError, showError, t])

  useEffect(() => {
    loadConfig()
  }, [loadConfig])

  // Save configuration
  const handleSave = async () => {
    if (loading || loadFailed) return
    try {
      setSaving(true)
      clearAll()

      const config = buildFilesystemConfigPayload({
        allowedPaths,
        readOnly,
        unrestricted,
        dangerousActions,
        maxOutputChars,
      })
      const configJson = serializeFilesystemConfig(config)

      await upsertConnectorEnvVariables([
        {
          key: FILESYSTEM_CONFIG_ENV_KEY,
          value: configJson,
        },
      ])

      showSuccess(t('filesystemConnector.messages.saved'), 3000)
    } catch (err) {
      console.error('Failed to save filesystem config:', err)
      showError(getConnectorApiErrorMessage(err, t('filesystemConnector.messages.saveFailed')))
    } finally {
      setSaving(false)
    }
  }

  // Add path
  const handleAddPath = () => {
    const trimmed = newPath.trim()
    if (!trimmed) return

    // Duplicate check
    if (allowedPaths.some((p) => p.toLowerCase() === trimmed.toLowerCase())) {
      showError(t('filesystemConnector.messages.pathExists'), 2000)
      return
    }

    setAllowedPaths((prev) => [...prev, trimmed])
    setNewPath('')
  }

  // Remove path
  const handleRemovePath = (index: number) => {
    setAllowedPaths((prev) => prev.filter((_, i) => i !== index))
  }

  // Change dangerous action policy
  const handleActionPolicyChange = (
    action: keyof FilesystemDangerousActionsState,
    value: FilesystemPolicyValue,
  ) => {
    setDangerousActions((prev) => ({ ...prev, [action]: value }))
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center py-8">
        <Loader2 size={24} className="animate-spin text-ide-accent" />
      </div>
    )
  }

  // A failed read is not an empty configuration. Never let fallback editor
  // defaults replace an authoritative policy that we have not loaded.
  if (loadFailed) {
    return (
      <div className={clsx('settings-section', embedded && 'pt-0')}>
        <ConnectorStatusToast error={error} success={success} />
        <button onClick={loadConfig} className="btn-secondary">
          <RefreshCw size={14} />
          {t('common.refresh')}
        </button>
      </div>
    )
  }

  return (
    <div className={clsx('settings-section', embedded && 'pt-0')}>
      {/* Section Header */}
      {!embedded && (
        <div className="settings-section-header">
          <div className="settings-section-icon settings-section-icon--blue">
            <HardDrive size={18} />
          </div>
          <div className="flex-1">
            <div className="settings-section-title">{t('filesystemConnector.title')}</div>
            <div className="settings-section-subtitle">{t('filesystemConnector.subtitle')}</div>
          </div>
          <button onClick={loadConfig} className="btn-icon" title={t('common.refresh')}>
            <RefreshCw size={14} />
          </button>
        </div>
      )}

      <ConnectorStatusToast error={error} success={success} />

      {/* Read-Only Toggle Group */}
      <div className="settings-group mb-4">
        <div className="settings-row">
          <div className="settings-row-icon settings-row-icon--subtle">
            <FolderLock size={16} />
          </div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t('filesystemConnector.sections.readOnly.title')}</div>
            <div className="settings-row-subtitle">{t('filesystemConnector.sections.readOnly.subtitle')}</div>
          </div>
          <label className="settings-toggle">
            <input
              type="checkbox"
              checked={readOnly}
              onChange={(e: ChangeEvent<HTMLInputElement>) => setReadOnly(e.target.checked)}
            />
            <span className="settings-toggle-knob" />
          </label>
        </div>
      </div>

      {/* Unrestricted Toggle Group */}
      <div className="settings-group mb-4">
        <div className="settings-row">
          <div className="settings-row-icon settings-row-icon--subtle">
            <HardDrive size={16} />
          </div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t('filesystemConnector.sections.unrestricted.title')}</div>
            <div className="settings-row-subtitle">{t('filesystemConnector.sections.unrestricted.subtitle')}</div>
          </div>
          <label className="settings-toggle">
            <input
              type="checkbox"
              checked={unrestricted}
              onChange={(e: ChangeEvent<HTMLInputElement>) => setUnrestricted(e.target.checked)}
            />
            <span className="settings-toggle-knob" />
          </label>
        </div>
      </div>

      {/* Allowed Directories Group */}
      <div className="settings-group mb-4">
        <div className="settings-group-label">
          <FolderOpen size={12} className="inline mr-1.5" />
          {t('filesystemConnector.sections.allowedPaths.title')}
          {unrestricted ? ` (${t('filesystemConnector.sections.allowedPaths.disabledHint')})` : ''}
        </div>

        {allowedPaths.length === 0 ? (
          <div className="settings-empty settings-empty--muted">
            <CircleSlash size={16} className="settings-empty-icon" />
            <div className="settings-empty-text">{t('filesystemConnector.sections.allowedPaths.empty')}</div>
          </div>
        ) : (
          allowedPaths.map((path, index) => (
            <div key={index} className="settings-path-item">
              <FolderOpen size={14} className="settings-path-icon" />
              <span className="settings-path-text">{path}</span>
              <button
                onClick={() => handleRemovePath(index)}
                disabled={unrestricted}
                className="settings-path-remove"
              >
                <Trash2 size={14} />
              </button>
            </div>
          ))
        )}

        {/* Add Path Input */}
        <div className="settings-add-row">
          <input
            type="text"
            value={newPath}
            onChange={(e: ChangeEvent<HTMLInputElement>) => setNewPath(e.target.value)}
            onKeyDown={(e: KeyboardEvent<HTMLInputElement>) => e.key === 'Enter' && handleAddPath()}
            placeholder={t('filesystemConnector.sections.allowedPaths.placeholder')}
            disabled={unrestricted}
            className="settings-input flex-1 font-mono"
          />
          <button
            onClick={handleAddPath}
            disabled={unrestricted || !newPath.trim()}
            className="settings-add-btn"
          >
            <Plus size={16} />
          </button>
        </div>
      </div>

      {/* Dangerous Actions Group */}
      <div className="settings-group">
        <div className="settings-group-label">
          <Shield size={12} className="inline mr-1.5" />
          {t('filesystemConnector.sections.dangerousPolicy.title')}
        </div>

        {DANGEROUS_ACTIONS.map((action) => (
          <div
            key={action.key}
            className={clsx('settings-row', readOnly && 'settings-row--disabled')}
          >
            <div className="settings-row-content">
              <div className="settings-row-title">{t(action.labelKey)}</div>
              <div className="settings-row-subtitle">{t(action.descriptionKey)}</div>
            </div>
            <select
              value={dangerousActions[action.key]}
              onChange={(e: ChangeEvent<HTMLSelectElement>) =>
                handleActionPolicyChange(action.key, e.target.value as FilesystemPolicyValue)
              }
              disabled={readOnly}
              className="settings-select"
            >
              {POLICY_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {t(opt.labelKey)}
                </option>
              ))}
            </select>
          </div>
        ))}
      </div>


      {/* Advanced Output Limits Group */}
      <details className="settings-group mb-4">
        <summary className="settings-group-label cursor-pointer select-none">
          <SlidersHorizontal size={12} className="inline mr-1.5" />
          {t('filesystemConnector.sections.advanced.title')}
        </summary>
        <div className="settings-row settings-row--stacked">
          <div className="settings-row-content">
            <div className="settings-row-title">{t('filesystemConnector.sections.maxOutputChars.title')}</div>
            <div className="settings-row-subtitle">
              {t('filesystemConnector.sections.maxOutputChars.subtitle', {
                defaultValue: FILESYSTEM_DEFAULT_MAX_OUTPUT_CHARS.toLocaleString(),
                minimum: FILESYSTEM_MIN_MAX_OUTPUT_CHARS.toLocaleString(),
                maximum: FILESYSTEM_MAX_MAX_OUTPUT_CHARS.toLocaleString(),
              })}
            </div>
          </div>
          <input
            type="number"
            min={FILESYSTEM_MIN_MAX_OUTPUT_CHARS}
            max={FILESYSTEM_MAX_MAX_OUTPUT_CHARS}
            step={1024}
            value={maxOutputChars}
            onChange={(e: ChangeEvent<HTMLInputElement>) => setMaxOutputChars(e.target.value)}
            placeholder={String(FILESYSTEM_DEFAULT_MAX_OUTPUT_CHARS)}
            className="settings-input mt-2 w-full font-mono"
          />
          <div className="settings-row-subtitle mt-2">
            {t('filesystemConnector.sections.maxOutputChars.emptyPreservesDefault')}
          </div>
        </div>
      </details>

      {/* Floating Save Bar */}
      <div className="settings-save-bar settings-save-bar--embedded">
        <span className="settings-save-hint">{t('filesystemConnector.saveBar.hint')}</span>
        <button onClick={handleSave} disabled={saving} className="settings-save-btn">
          {saving ? (
            <>
              <Loader2 size={14} className="animate-spin" />
              {t('filesystemConnector.saveBar.saving')}
            </>
          ) : (
            <>
              <Save size={14} />
              {t('filesystemConnector.saveBar.save')}
            </>
          )}
        </button>
      </div>
    </div>
  )
}

export default FileSystemConnectorPanel
