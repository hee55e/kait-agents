/**
 * ToolCallStyleEditor - UI for customizing tool_call segment styles
 *
 * Features:
 * - CSS variable sliders and color pickers
 * - Monaco editor for advanced CSS
 * - Preset management (save/load/delete)
 * - Live preview
 */
import { memo, useState, useCallback, useEffect, useMemo, lazy, Suspense } from 'react'
import {
  ChevronDown,
  ChevronRight,
  Loader2,
  RotateCcw,
  Save,
  Trash2,
  Palette,
  Code,
  Eye,
  Check,
  X,
} from 'lucide-react'
import clsx from 'clsx'
import useSegmentStyles, {
  StyleVariable,
  VariableGroup,
  BuiltinPreset,
  UserPreset,
} from '../../hooks/useSegmentStyles'
import useSegmentPreferences from '../../hooks/useSegmentPreferences'
import ToolCallSegmentModeEditor from './ToolCallSegmentModeEditor'
import SegmentLivePreviewStrip from './SegmentLivePreviewStrip'
import { useTranslation, type TranslationKey, type UseTranslationReturn } from '../../locales'

// Lazy load Monaco editor
const MonacoEditor = lazy(() => import('@monaco-editor/react'))

const SEGMENT_TYPE = 'tool_call'

const GROUP_DESCRIPTIONS: Record<string, { title?: string; description: string }> = {
  background: {
    title: 'Segment frame',
    description: 'Adjust the outer shell, surface color, and the overall frame around tool blocks.',
  },
  status: {
    title: 'Execution details',
    description: 'Tune completion, running, and state emphasis for execution results.',
  },
  spacing: {
    title: 'Density & spacing',
    description: 'Control how compact or relaxed tool execution blocks feel in chat.',
  },
  typography: {
    title: 'Typography',
    description: 'Refine readability for titles, summaries, and body content.',
  },
  header: {
    title: 'Header row',
    description: 'Customize the title row, icon rhythm, and top-level chrome treatment.',
  },
  result: {
    title: 'Result surface',
    description: 'Shape the panel that appears when execution details expand.',
  },
  diff: {
    title: 'File diff feel',
    description: 'Reserve this area for code-review-like surfaces when diff controls are available.',
  },
  app: {
    title: 'Embedded apps',
    description: 'Use when iframe and app-host block styling is exposed here later.',
  },
}

const GROUP_TRANSLATION_KEYS: Partial<Record<string, { title: TranslationKey; description: TranslationKey }>> = {
  background: {
    title: 'userSettings.segmentsPanel.surface.styleEditor.groups.background.title',
    description: 'userSettings.segmentsPanel.surface.styleEditor.groups.background.description',
  },
  status: {
    title: 'userSettings.segmentsPanel.surface.styleEditor.groups.status.title',
    description: 'userSettings.segmentsPanel.surface.styleEditor.groups.status.description',
  },
  spacing: {
    title: 'userSettings.segmentsPanel.surface.styleEditor.groups.spacing.title',
    description: 'userSettings.segmentsPanel.surface.styleEditor.groups.spacing.description',
  },
  typography: {
    title: 'userSettings.segmentsPanel.surface.styleEditor.groups.typography.title',
    description: 'userSettings.segmentsPanel.surface.styleEditor.groups.typography.description',
  },
  header: {
    title: 'userSettings.segmentsPanel.surface.styleEditor.groups.header.title',
    description: 'userSettings.segmentsPanel.surface.styleEditor.groups.header.description',
  },
  result: {
    title: 'userSettings.segmentsPanel.surface.styleEditor.groups.result.title',
    description: 'userSettings.segmentsPanel.surface.styleEditor.groups.result.description',
  },
  diff: {
    title: 'userSettings.segmentsPanel.surface.styleEditor.groups.diff.title',
    description: 'userSettings.segmentsPanel.surface.styleEditor.groups.diff.description',
  },
  app: {
    title: 'userSettings.segmentsPanel.surface.styleEditor.groups.app.title',
    description: 'userSettings.segmentsPanel.surface.styleEditor.groups.app.description',
  },
}

function getGroupMetadata(group: VariableGroup, t: UseTranslationReturn['t']): { title: string; description: string } {
  const keys = GROUP_TRANSLATION_KEYS[group.id]
  return {
    title: keys ? t(keys.title) : group.label,
    description: keys ? t(keys.description) : group.label,
  }
}

// ============================================================
// Sub-components
// ============================================================

/** Color picker input */
function ColorInput({
  value,
  onChange,
  disabled,
}: {
  value: string
  onChange: (value: string) => void
  disabled?: boolean
}) {
  const [inputValue, setInputValue] = useState(value)

  useEffect(() => {
    setInputValue(value)
  }, [value])

  const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    setInputValue(e.target.value)
    onChange(e.target.value)
  }

  const handleTextChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    setInputValue(e.target.value)
  }

  const handleTextBlur = () => {
    if (inputValue !== value) {
      onChange(inputValue)
    }
  }

  // Check if value is a CSS variable reference
  const isVarRef = value.startsWith('var(')

  return (
    <div className="flex items-center gap-2">
      <input
        type="color"
        value={isVarRef ? '#888888' : value}
        onChange={handleChange}
        disabled={disabled || isVarRef}
        className={clsx(
          'w-8 h-8 rounded cursor-pointer border border-ide-border',
          disabled && 'opacity-50 cursor-not-allowed'
        )}
      />
      <input
        type="text"
        value={inputValue}
        onChange={handleTextChange}
        onBlur={handleTextBlur}
        disabled={disabled}
        className={clsx(
          'flex-1 px-2 py-1 text-xs bg-ide-bg border border-ide-border rounded',
          'focus:outline-none focus:border-ide-accent',
          disabled && 'opacity-50 cursor-not-allowed'
        )}
        placeholder="#000000"
      />
    </div>
  )
}

/** Slider input */
function SliderInput({
  value,
  min,
  max,
  step,
  unit,
  onChange,
  disabled,
}: {
  value: string
  min: number
  max: number
  step: number
  unit: string
  onChange: (value: string) => void
  disabled?: boolean
}) {
  const numValue = parseFloat(value) || min

  const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const newValue = e.target.value
    onChange(unit ? `${newValue}${unit}` : newValue)
  }

  return (
    <div className="flex items-center gap-3">
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={numValue}
        onChange={handleChange}
        disabled={disabled}
        className={clsx(
          'flex-1 h-2 bg-ide-border rounded-lg appearance-none cursor-pointer',
          'accent-ide-accent',
          disabled && 'opacity-50 cursor-not-allowed'
        )}
      />
      <span className="text-xs text-ide-muted min-w-[3rem] text-right">
        {numValue}
        {unit}
      </span>
    </div>
  )
}

/** Select input */
function SelectInput({
  value,
  options,
  onChange,
  disabled,
}: {
  value: string
  options: Array<{ value: string; label: string }>
  onChange: (value: string) => void
  disabled?: boolean
}) {
  return (
    <select
      value={value}
      onChange={(e) => onChange(e.target.value)}
      disabled={disabled}
      className={clsx(
        'w-full px-2 py-1.5 text-xs bg-ide-bg border border-ide-border rounded',
        'focus:outline-none focus:border-ide-accent',
        disabled && 'opacity-50 cursor-not-allowed'
      )}
    >
      {options.map((opt) => (
        <option key={opt.value} value={opt.value}>
          {opt.label}
        </option>
      ))}
    </select>
  )
}

/** Variable editor row */
function VariableEditor({
  variable,
  value,
  onChange,
  disabled,
}: {
  variable: StyleVariable
  value: string
  onChange: (name: string, value: string) => void
  disabled?: boolean
}) {
  const handleChange = (newValue: string) => {
    onChange(variable.name, newValue)
  }

  return (
    <div className="flex flex-col gap-1.5 py-2">
      <label className="text-xs text-ide-text font-medium">{variable.label}</label>
      {variable.type === 'color' && (
        <ColorInput value={value || variable.default} onChange={handleChange} disabled={disabled} />
      )}
      {variable.type === 'slider' && (
        <SliderInput
          value={value || variable.default}
          min={variable.min || 0}
          max={variable.max || 100}
          step={variable.step || 1}
          unit={variable.unit || ''}
          onChange={handleChange}
          disabled={disabled}
        />
      )}
      {variable.type === 'select' && variable.options && (
        <SelectInput
          value={value || variable.default}
          options={variable.options}
          onChange={handleChange}
          disabled={disabled}
        />
      )}
    </div>
  )
}

// ============================================================
// Main Component
// ============================================================

function ToolCallStyleEditor() {
  const { t } = useTranslation()
  const { preferences, schema: segmentTemplateSchema } = useSegmentPreferences()
  const {
    styles,
    schema,
    builtinPresets,
    userPresets,
    loading,
    error,
    updateStyle,
    resetStyle,
    savePreset,
    applyPreset,
    deletePreset,
    getEffectiveVariables,
  } = useSegmentStyles()

  const [expandedGroups, setExpandedGroups] = useState<Set<string>>(new Set(['background', 'status']))
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [showPreview, setShowPreview] = useState(true)
  const [updating, setUpdating] = useState(false)
  const [saveModalOpen, setSaveModalOpen] = useState(false)
  const [presetName, setPresetName] = useState('')

  // Local state for editing
  const [localVariables, setLocalVariables] = useState<Record<string, string>>({})
  const [localCustomCss, setLocalCustomCss] = useState('')
  const [isDirty, setIsDirty] = useState(false)

  const typeSchema = schema[SEGMENT_TYPE]
  const currentStyle = styles[SEGMENT_TYPE]
  const typeBuiltinPresets = builtinPresets[SEGMENT_TYPE] || []
  const typeUserPresets = userPresets.filter((p) => p.segmentType === SEGMENT_TYPE)

  // Initialize local state from server state
  useEffect(() => {
    if (currentStyle) {
      setLocalVariables(currentStyle.variables || {})
      setLocalCustomCss(currentStyle.customCss || '')
    }
  }, [currentStyle])

  // Get effective variables (defaults + user overrides)
  const effectiveVariables = useMemo(() => {
    const defaults = getEffectiveVariables(SEGMENT_TYPE)
    return { ...defaults, ...localVariables }
  }, [getEffectiveVariables, localVariables])

  const toggleGroup = (groupId: string) => {
    setExpandedGroups((prev) => {
      const next = new Set(prev)
      if (next.has(groupId)) {
        next.delete(groupId)
      } else {
        next.add(groupId)
      }
      return next
    })
  }

  const handleVariableChange = useCallback((name: string, value: string) => {
    setLocalVariables((prev) => ({ ...prev, [name]: value }))
    setIsDirty(true)
  }, [])

  const handleCustomCssChange = useCallback((value: string | undefined) => {
    setLocalCustomCss(value || '')
    setIsDirty(true)
  }, [])

  const handleSave = async () => {
    setUpdating(true)
    try {
      await updateStyle(SEGMENT_TYPE, {
        variables: localVariables,
        customCss: localCustomCss,
      })
      setIsDirty(false)
    } catch (err) {
      console.error('Failed to save style:', err)
    } finally {
      setUpdating(false)
    }
  }

  const handleReset = async () => {
    if (!confirm('Reset all styles to default?')) return
    setUpdating(true)
    try {
      await resetStyle(SEGMENT_TYPE)
      setLocalVariables({})
      setLocalCustomCss('')
      setIsDirty(false)
    } catch (err) {
      console.error('Failed to reset style:', err)
    } finally {
      setUpdating(false)
    }
  }

  const handleApplyPreset = async (preset: BuiltinPreset | UserPreset) => {
    setUpdating(true)
    try {
      await applyPreset(SEGMENT_TYPE, preset)
      setLocalVariables(preset.variables || {})
      setLocalCustomCss('customCss' in preset ? preset.customCss : '')
      setIsDirty(false)
    } catch (err) {
      console.error('Failed to apply preset:', err)
    } finally {
      setUpdating(false)
    }
  }

  const handleSavePreset = async () => {
    if (!presetName.trim()) return
    setUpdating(true)
    try {
      await savePreset({
        name: presetName.trim(),
        segmentType: SEGMENT_TYPE,
        variables: localVariables,
        customCss: localCustomCss,
      })
      setSaveModalOpen(false)
      setPresetName('')
    } catch (err) {
      console.error('Failed to save preset:', err)
    } finally {
      setUpdating(false)
    }
  }

  const handleDeletePreset = async (presetId: string) => {
    if (!confirm('Delete this preset?')) return
    try {
      await deletePreset(presetId)
    } catch (err) {
      console.error('Failed to delete preset:', err)
    }
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center py-8">
        <Loader2 className="w-5 h-5 animate-spin text-ide-muted" />
        <span className="ml-2 text-sm text-ide-muted">{t('userSettings.segmentsPanel.loading')}</span>
      </div>
    )
  }

  if (error) {
    return (
      <div className="p-4 bg-red-500/10 rounded-lg text-sm text-red-400">
        {t('userSettings.segmentsPanel.errorPrefix')} {error}
      </div>
    )
  }

  if (!typeSchema) {
    return (
      <div className="p-4 bg-ide-bg rounded-lg text-sm text-ide-muted">
        Style customization not available for this segment type.
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h3 className="text-sm font-medium text-ide-text flex items-center gap-2">
            <Palette size={16} className="text-ide-accent" />
            Tool Call Style Customization
          </h3>
          <p className="text-xs text-ide-muted mt-1 max-w-2xl">
            {t('userSettings.segmentsPanel.surface.styleEditor.subtitle')}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {isDirty && (
            <button
              onClick={handleSave}
              disabled={updating}
              className={clsx(
                'flex items-center gap-1.5 px-3 py-1.5 rounded text-xs',
                'text-ide-accent transition-colors'
              )}
            >
              {updating ? <Loader2 size={12} className="animate-spin" /> : <Save size={12} />}
              Save
            </button>
          )}
          <button
            onClick={handleReset}
            disabled={updating}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded text-xs
              bg-ide-panel hover:bg-ide-hover text-ide-muted hover:text-ide-text transition-colors"
            title={t('userSettings.segmentsPanel.actions.reset')}
          >
            <RotateCcw size={12} />
            Reset
          </button>
        </div>
      </div>

      <div className="rounded-xl border border-ide-border/70 px-3 py-2 text-[11px] text-ide-muted">
        {t('userSettings.segmentsPanel.surface.styleEditor.intro')}
      </div>

      <ToolCallSegmentModeEditor />

      {/* Presets */}
      <div className="p-3 bg-ide-panel rounded-lg border border-ide-border">
        <div className="text-xs font-medium text-ide-text mb-2">{t('userSettings.segmentsPanel.surface.styleEditor.presets')}</div>
        <div className="flex flex-wrap gap-2">
          {/* Built-in presets */}
          {typeBuiltinPresets.map((preset) => (
            <button
              key={preset.id}
              onClick={() => handleApplyPreset(preset)}
              disabled={updating}
              className={clsx(
                'px-3 py-1.5 rounded text-xs transition-colors',
                'bg-ide-bg hover:bg-ide-hover text-ide-muted hover:text-ide-text',
                'border border-ide-border'
              )}
              title={preset.description}
            >
              {preset.name}
            </button>
          ))}

          {/* User presets */}
          {typeUserPresets.map((preset) => (
            <div key={preset.id} className="flex items-center gap-1">
              <button
                onClick={() => handleApplyPreset(preset)}
                disabled={updating}
                className={clsx(
                  'px-3 py-1.5 rounded-l text-xs transition-colors',
                  'bg-purple-500/20 text-purple-400 hover:bg-purple-500/30',
                  'border border-purple-500/50'
                )}
              >
                {preset.name}
              </button>
              <button
                onClick={() => handleDeletePreset(preset.id)}
                className="px-1.5 py-1.5 rounded-r text-xs transition-colors
                  bg-red-500/10 text-red-400 hover:bg-red-500/20
                  border border-l-0 border-red-500/30"
                title={t('common.delete')}
              >
                <Trash2 size={12} />
              </button>
            </div>
          ))}

          {/* Save new preset */}
          <button
            onClick={() => setSaveModalOpen(true)}
            className="px-3 py-1.5 rounded text-xs transition-colors
              bg-green-500/10 text-green-400 hover:bg-green-500/20
              border border-green-500/30 border-dashed"
          >
            + Save Current
          </button>
        </div>
      </div>

      {/* Variable Groups */}
      <div className="space-y-2">
        {typeSchema.variable_groups.map((group: VariableGroup) => {
          const isExpanded = expandedGroups.has(group.id)
          const metadata = getGroupMetadata(group, t)

          return (
            <div key={group.id} className="border border-ide-border rounded-lg overflow-hidden">
              <button
                onClick={() => toggleGroup(group.id)}
                className="w-full flex items-center gap-2 px-4 py-2 bg-ide-panel hover:bg-ide-hover transition-colors"
              >
                {isExpanded ? (
                  <ChevronDown size={14} className="text-ide-muted" />
                ) : (
                  <ChevronRight size={14} className="text-ide-muted" />
                )}
                <div className="min-w-0 text-left">
                  <div className="text-sm font-medium text-ide-text">{metadata.title}</div>
                  <div className="text-[11px] text-ide-muted truncate">{metadata.description}</div>
                </div>
                <span className="ml-auto text-xs text-ide-muted">{group.variables.length} controls</span>
              </button>

              {isExpanded && (
                <div className="px-4 py-2 bg-ide-bg divide-y divide-ide-border/50">
                  {group.variables.map((variable: StyleVariable) => (
                    <VariableEditor
                      key={variable.name}
                      variable={variable}
                      value={localVariables[variable.name] || ''}
                      onChange={handleVariableChange}
                      disabled={updating}
                    />
                  ))}
                </div>
              )}
            </div>
          )
        })}
      </div>

      {/* Advanced CSS */}
      <div className="border border-ide-border rounded-lg overflow-hidden">
        <button
          onClick={() => setShowAdvanced(!showAdvanced)}
          className="w-full flex items-center gap-2 px-4 py-2 bg-ide-panel hover:bg-ide-hover transition-colors"
        >
          {showAdvanced ? (
            <ChevronDown size={14} className="text-ide-muted" />
          ) : (
            <ChevronRight size={14} className="text-ide-muted" />
          )}
          <Code size={14} className="text-ide-accent" />
          <span className="text-sm font-medium text-ide-text">{t('userSettings.segmentsPanel.surface.styleEditor.advanced')}</span>
        </button>

        {showAdvanced && (
          <div className="h-[200px] border-t border-ide-border">
            <Suspense
              fallback={
                <div className="flex items-center justify-center h-full">
                  <Loader2 className="w-5 h-5 animate-spin text-ide-muted" />
                </div>
              }
            >
              <MonacoEditor
                height="100%"
                language="css"
                theme="vs-dark"
                value={localCustomCss}
                onChange={handleCustomCssChange}
                options={{
                  minimap: { enabled: false },
                  fontSize: 12,
                  lineNumbers: 'off',
                  folding: false,
                  scrollBeyondLastLine: false,
                  wordWrap: 'on',
                  padding: { top: 8 },
                }}
              />
            </Suspense>
          </div>
        )}
      </div>

      {/* Preview */}
      <div className="border border-ide-border rounded-lg overflow-hidden">
        <button
          onClick={() => setShowPreview(!showPreview)}
          className="w-full flex items-center gap-2 px-4 py-2 bg-ide-panel hover:bg-ide-hover transition-colors"
        >
          {showPreview ? (
            <ChevronDown size={14} className="text-ide-muted" />
          ) : (
            <ChevronRight size={14} className="text-ide-muted" />
          )}
          <Eye size={14} className="text-green-400" />
          <span className="text-sm font-medium text-ide-text">{t('userSettings.segmentsPanel.surface.styleEditor.livePreview')}</span>
        </button>

        {showPreview && (
          <div className="p-4 bg-ide-bg space-y-2">
            <div className="text-[11px] text-ide-muted">
              {t('userSettings.segmentsPanel.surface.styleEditor.previewNote')}
            </div>
            <SegmentLivePreviewStrip
              preferences={preferences}
              schema={segmentTemplateSchema}
              previewVariables={effectiveVariables}
            />
          </div>
        )}
      </div>

      {/* Save Preset Modal */}
      {saveModalOpen && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
          <div className="bg-ide-panel border border-ide-border rounded-lg p-4 w-80">
            <h4 className="text-sm font-medium text-ide-text mb-3">{t('userSettings.segmentsPanel.surface.styleEditor.presets')}</h4>
            <input
              type="text"
              value={presetName}
              onChange={(e) => setPresetName(e.target.value)}
              placeholder={t('userSettings.segmentsPanel.surface.styleEditor.presets')}
              className="w-full px-3 py-2 text-sm bg-ide-bg border border-ide-border rounded
                focus:outline-none focus:border-ide-accent"
              autoFocus
            />
            <div className="flex justify-end gap-2 mt-4">
              <button
                onClick={() => {
                  setSaveModalOpen(false)
                  setPresetName('')
                }}
                className="px-3 py-1.5 rounded text-xs bg-ide-bg hover:bg-ide-hover
                  text-ide-muted hover:text-ide-text transition-colors"
              >
                <X size={12} className="inline mr-1" />
                Cancel
              </button>
              <button
                onClick={handleSavePreset}
                disabled={!presetName.trim() || updating}
                className={clsx(
                  'px-3 py-1.5 rounded text-xs transition-colors',
                  'bg-green-500/20 text-green-400 hover:bg-green-500/30',
                  (!presetName.trim() || updating) && 'opacity-50 cursor-not-allowed'
                )}
              >
                {updating ? (
                  <Loader2 size={12} className="inline mr-1 animate-spin" />
                ) : (
                  <Check size={12} className="inline mr-1" />
                )}
                Save
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

export default memo(ToolCallStyleEditor)
