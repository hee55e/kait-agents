import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import clsx from 'clsx'

import { useTranslation } from '../../locales'
import type { ColorStyle, Theme, Texture } from '../../stores/uiStore'
import {
  buildDiffAppearanceFromControls,
  buildDiffAppearancePreviewVars,
  deriveDiffAppearanceControlState,
  resolveDiffAppearanceSettings,
  type DiffAppearanceMode,
  type DiffAppearanceSettings,
} from '../../theme/diffAppearanceContract'

interface DiffAppearanceSectionProps {
  theme: Theme
  colorStyle: ColorStyle
  texture: Texture
  diffAppearance: DiffAppearanceSettings
  setDiffAppearanceMode: (mode: DiffAppearanceMode) => void
  setDiffAppearanceInsertedBaseColor: (color: string) => void
  setDiffAppearanceRemovedBaseColor: (color: string) => void
  setDiffAppearanceTextHighlightIntensity: (value: number) => void
  setDiffAppearanceLineHighlightIntensity: (value: number) => void
  setDiffAppearanceGutterTintIntensity: (value: number) => void
  setDiffAppearanceUnchangedRegionTintIntensity: (value: number) => void
  setDiffAppearanceHighContrast: (enabled: boolean) => void
  setDiffAppearanceAutoContrastText: (enabled: boolean) => void
  containerClassName?: string
  optionGridClassName?: string
}

interface IntensityControlProps {
  label: string
  description: string
  value: number
  onChange: (value: number) => void
}

interface ToggleControlProps {
  label: string
  description: string
  checked: boolean
  onChange: (checked: boolean) => void
}

const DIFF_COLOR_COMMIT_DEBOUNCE_MS = 160

function IntensityControl({ label, description, value, onChange }: IntensityControlProps) {
  return (
    <div className="settings-diff-control-row">
      <div className="settings-diff-control-copy">
        <div className="settings-diff-control-title">{label}</div>
        <div className="settings-diff-control-description">{description}</div>
      </div>
      <div className="settings-diff-control-value">
        <span className="settings-diff-value-chip">{value}%</span>
        <input
          type="range"
          min={0}
          max={100}
          step={1}
          value={value}
          onChange={(event) => onChange(Number(event.currentTarget.value))}
          className="settings-diff-range settings-range-track"
          style={{ accentColor: 'var(--accent-primary)' }}
        />
      </div>
    </div>
  )
}

function ToggleControl({ label, description, checked, onChange }: ToggleControlProps) {
  return (
    <label className="settings-diff-control-row settings-diff-toggle-row">
      <input
        type="checkbox"
        checked={checked}
        onChange={(event) => onChange(event.currentTarget.checked)}
        className="settings-diff-checkbox"
      />
      <div className="settings-diff-control-copy">
        <div className="settings-diff-control-title">{label}</div>
        <div className="settings-diff-control-description">{description}</div>
      </div>
    </label>
  )
}

function DiffAppearanceSection({
  theme,
  colorStyle,
  texture,
  diffAppearance,
  setDiffAppearanceMode,
  setDiffAppearanceInsertedBaseColor,
  setDiffAppearanceRemovedBaseColor,
  setDiffAppearanceTextHighlightIntensity,
  setDiffAppearanceLineHighlightIntensity,
  setDiffAppearanceGutterTintIntensity,
  setDiffAppearanceUnchangedRegionTintIntensity,
  setDiffAppearanceHighContrast,
  setDiffAppearanceAutoContrastText,
  containerClassName,
  optionGridClassName,
}: DiffAppearanceSectionProps) {
  const { t } = useTranslation()

  const resolvedDiffAppearance = useMemo(
    () => resolveDiffAppearanceSettings({
      settings: diffAppearance,
      theme,
      colorStyle,
      root: typeof document !== 'undefined' ? document.documentElement : null,
    }),
    [colorStyle, diffAppearance, texture, theme]
  )
  const controls = useMemo(
    () => deriveDiffAppearanceControlState(resolvedDiffAppearance.settings, resolvedDiffAppearance.ambient),
    [resolvedDiffAppearance]
  )
  const [draftInsertedBaseColor, setDraftInsertedBaseColor] = useState(controls.insertedBaseColor)
  const [draftRemovedBaseColor, setDraftRemovedBaseColor] = useState(controls.removedBaseColor)
  const insertedCommitTimerRef = useRef<number | null>(null)
  const removedCommitTimerRef = useRef<number | null>(null)

  useEffect(() => {
    setDraftInsertedBaseColor(controls.insertedBaseColor)
  }, [controls.insertedBaseColor])

  useEffect(() => {
    setDraftRemovedBaseColor(controls.removedBaseColor)
  }, [controls.removedBaseColor])

  useEffect(() => () => {
    if (insertedCommitTimerRef.current !== null) {
      window.clearTimeout(insertedCommitTimerRef.current)
    }
    if (removedCommitTimerRef.current !== null) {
      window.clearTimeout(removedCommitTimerRef.current)
    }
  }, [])

  const scheduleInsertedBaseColorCommit = useCallback((color: string) => {
    if (insertedCommitTimerRef.current !== null) {
      window.clearTimeout(insertedCommitTimerRef.current)
    }
    insertedCommitTimerRef.current = window.setTimeout(() => {
      insertedCommitTimerRef.current = null
      setDiffAppearanceInsertedBaseColor(color)
    }, DIFF_COLOR_COMMIT_DEBOUNCE_MS)
  }, [setDiffAppearanceInsertedBaseColor])

  const scheduleRemovedBaseColorCommit = useCallback((color: string) => {
    if (removedCommitTimerRef.current !== null) {
      window.clearTimeout(removedCommitTimerRef.current)
    }
    removedCommitTimerRef.current = window.setTimeout(() => {
      removedCommitTimerRef.current = null
      setDiffAppearanceRemovedBaseColor(color)
    }, DIFF_COLOR_COMMIT_DEBOUNCE_MS)
  }, [setDiffAppearanceRemovedBaseColor])

  const flushInsertedBaseColorCommit = useCallback((color?: string) => {
    if (insertedCommitTimerRef.current !== null) {
      window.clearTimeout(insertedCommitTimerRef.current)
      insertedCommitTimerRef.current = null
    }
    const nextColor = color ?? draftInsertedBaseColor
    if (nextColor !== controls.insertedBaseColor) {
      setDiffAppearanceInsertedBaseColor(nextColor)
    }
  }, [controls.insertedBaseColor, draftInsertedBaseColor, setDiffAppearanceInsertedBaseColor])

  const flushRemovedBaseColorCommit = useCallback((color?: string) => {
    if (removedCommitTimerRef.current !== null) {
      window.clearTimeout(removedCommitTimerRef.current)
      removedCommitTimerRef.current = null
    }
    const nextColor = color ?? draftRemovedBaseColor
    if (nextColor !== controls.removedBaseColor) {
      setDiffAppearanceRemovedBaseColor(nextColor)
    }
  }, [controls.removedBaseColor, draftRemovedBaseColor, setDiffAppearanceRemovedBaseColor])

  const effectiveControls = useMemo(
    () => ({
      ...controls,
      insertedBaseColor: draftInsertedBaseColor,
      removedBaseColor: draftRemovedBaseColor,
    }),
    [controls, draftInsertedBaseColor, draftRemovedBaseColor]
  )
  const previewResolvedDiffAppearance = useMemo(() => {
    if (
      effectiveControls.insertedBaseColor === controls.insertedBaseColor
      && effectiveControls.removedBaseColor === controls.removedBaseColor
    ) {
      return resolvedDiffAppearance
    }

    const previewSettings = buildDiffAppearanceFromControls({
      mode: 'custom',
      controls: effectiveControls,
      ambient: resolvedDiffAppearance.ambient,
      useHighContrastDiff: resolvedDiffAppearance.settings.useHighContrastDiff,
      autoContrastText: resolvedDiffAppearance.settings.autoContrastText,
    })

    return resolveDiffAppearanceSettings({
      settings: previewSettings,
      theme,
      colorStyle,
      root: typeof document !== 'undefined' ? document.documentElement : null,
    })
  }, [colorStyle, controls.insertedBaseColor, controls.removedBaseColor, effectiveControls, resolvedDiffAppearance, theme])
  const previewVars = useMemo(
    () => buildDiffAppearancePreviewVars(previewResolvedDiffAppearance) as CSSProperties,
    [previewResolvedDiffAppearance]
  )

  const activeModeLabel = diffAppearance.mode === 'custom'
    ? t('userSettings.appearance.diffEditor.modes.custom')
    : t('userSettings.appearance.diffEditor.modes.themeDefault')

  return (
    <div className={clsx('settings-diff-section', containerClassName)}>
      <div className="settings-diff-header">
        <div className="settings-diff-header__copy">
          <h3>{t('userSettings.appearance.diffEditor.title')}</h3>
          <p>{t('userSettings.appearance.diffEditor.description')}</p>
        </div>
        <span className="settings-diff-mode-chip">{activeModeLabel}</span>
      </div>

      <div className="settings-diff-preview" style={previewVars}>
        <div className="settings-diff-preview__header">
          <div>
            <div className="settings-diff-preview__title">
              {t('userSettings.appearance.diffEditor.preview.title')}
            </div>
            <div className="settings-diff-preview__description">
              {t('userSettings.appearance.diffEditor.preview.description')}
            </div>
          </div>
          {previewResolvedDiffAppearance.accessibilityFallbackApplied ? (
            <span className="settings-diff-mode-chip settings-diff-mode-chip--fallback">
              {t('userSettings.appearance.diffEditor.preview.accessibilityAdjusted')}
            </span>
          ) : null}
        </div>

        <div
          className="settings-diff-preview__editor"
          style={{
            backgroundColor: 'var(--diff-appearance-editor-background)',
            borderColor: 'var(--diff-appearance-panel-border)',
            color: 'var(--diff-appearance-editor-foreground)',
          }}
        >
          <div
            className="settings-diff-preview__toolbar"
            style={{
              backgroundColor: 'var(--diff-appearance-panel-background)',
              borderColor: 'var(--diff-appearance-panel-border)',
              color: 'var(--diff-appearance-editor-muted-foreground)',
            }}
          >
            <span>{t('userSettings.appearance.diffEditor.preview.fixtureLabel')}</span>
            <span>{activeModeLabel}</span>
          </div>

          <div className="settings-diff-preview__code">
            <div
              className="settings-diff-preview__line"
              style={{
                backgroundColor: 'var(--diff-appearance-inserted-line-background)',
                boxShadow: 'inset 3px 0 0 var(--diff-appearance-gutter-inserted-background)',
              }}
            >
              <span style={{ color: 'var(--diff-appearance-editor-muted-foreground)' }}>18</span>
              <span>{t('userSettings.appearance.diffEditor.preview.addedLine')}</span>
            </div>

            <div
              className="settings-diff-preview__line"
              style={{
                backgroundColor: 'var(--diff-appearance-removed-line-background)',
                boxShadow: 'inset 3px 0 0 var(--diff-appearance-gutter-removed-background)',
              }}
            >
              <span style={{ color: 'var(--diff-appearance-editor-muted-foreground)' }}>19</span>
              <span>{t('userSettings.appearance.diffEditor.preview.removedLine')}</span>
            </div>

            <div className="settings-diff-preview__line settings-diff-preview__line--inline">
              <span style={{ color: 'var(--diff-appearance-editor-muted-foreground)' }}>20</span>
              <span className="settings-diff-preview__inline-flow">
                <span>{t('userSettings.appearance.diffEditor.preview.inlinePrefix')}</span>
                <span
                  className="settings-diff-preview__inline-token"
                  style={{
                    backgroundColor: 'var(--diff-appearance-removed-text-background)',
                    boxShadow: 'inset 0 0 0 1px var(--diff-appearance-removed-text-border)',
                  }}
                >
                  oldValue
                </span>
                <span
                  className="settings-diff-preview__inline-token"
                  style={{
                    backgroundColor: 'var(--diff-appearance-inserted-text-background)',
                    boxShadow: 'inset 0 0 0 1px var(--diff-appearance-inserted-text-border)',
                  }}
                >
                  newValue
                </span>
              </span>
            </div>

            <div
              className="settings-diff-preview__block"
              style={{
                backgroundColor: 'var(--diff-appearance-unchanged-region-background)',
                color: 'var(--diff-appearance-unchanged-region-foreground)',
                boxShadow: 'inset 0 0 0 1px var(--diff-appearance-unchanged-region-shadow)',
              }}
            >
              {t('userSettings.appearance.diffEditor.preview.unchangedBlock')}
            </div>

            <div
              className="settings-diff-preview__block settings-diff-preview__block--moved"
              style={{
                borderColor: 'var(--diff-appearance-moved-border)',
                boxShadow: 'inset 0 0 0 1px var(--diff-appearance-moved-active-border)',
              }}
            >
              <div style={{ color: 'var(--diff-appearance-editor-muted-foreground)' }}>
                {t('userSettings.appearance.diffEditor.preview.movedBlock')}
              </div>
            </div>
          </div>
        </div>
      </div>

      <div className="settings-diff-controls">
        <div className={clsx('settings-diff-mode-grid', optionGridClassName)}>
          <button
            type="button"
            onClick={() => setDiffAppearanceMode('theme-default')}
            className={clsx(
              'settings-diff-mode-card',
              diffAppearance.mode === 'theme-default' && 'settings-diff-mode-card--active'
            )}
          >
            <span>{t('userSettings.appearance.diffEditor.modes.themeDefault')}</span>
            <p>{t('userSettings.appearance.diffEditor.modes.themeDefaultDescription')}</p>
          </button>
          <button
            type="button"
            onClick={() => setDiffAppearanceMode('custom')}
            className={clsx(
              'settings-diff-mode-card',
              diffAppearance.mode === 'custom' && 'settings-diff-mode-card--active'
            )}
          >
            <span>{t('userSettings.appearance.diffEditor.modes.custom')}</span>
            <p>{t('userSettings.appearance.diffEditor.modes.customDescription')}</p>
          </button>
        </div>

        <div className="settings-diff-color-grid">
          <label className="settings-diff-color-row settings-diff-color-row--inserted">
            <div className="settings-diff-control-copy">
              <div className="settings-diff-control-title">
                {t('userSettings.appearance.diffEditor.fields.addedColor.label')}
              </div>
              <div className="settings-diff-control-description">
                {t('userSettings.appearance.diffEditor.fields.addedColor.description')}
              </div>
            </div>
            <div className="settings-diff-color-control">
              <span
                className="settings-diff-color-swatch"
                style={{ '--settings-diff-swatch-color': effectiveControls.insertedBaseColor } as CSSProperties}
              >
                <input
                  type="color"
                  value={effectiveControls.insertedBaseColor}
                  onChange={(event) => {
                    const nextColor = event.currentTarget.value
                    setDraftInsertedBaseColor(nextColor)
                    scheduleInsertedBaseColorCommit(nextColor)
                  }}
                  onBlur={(event) => flushInsertedBaseColorCommit(event.currentTarget.value)}
                  className="settings-diff-color-input"
                  aria-label={t('userSettings.appearance.diffEditor.fields.addedColor.label')}
                />
              </span>
              <code className="settings-diff-color-code">{effectiveControls.insertedBaseColor}</code>
            </div>
          </label>

          <label className="settings-diff-color-row settings-diff-color-row--removed">
            <div className="settings-diff-control-copy">
              <div className="settings-diff-control-title">
                {t('userSettings.appearance.diffEditor.fields.removedColor.label')}
              </div>
              <div className="settings-diff-control-description">
                {t('userSettings.appearance.diffEditor.fields.removedColor.description')}
              </div>
            </div>
            <div className="settings-diff-color-control">
              <span
                className="settings-diff-color-swatch"
                style={{ '--settings-diff-swatch-color': effectiveControls.removedBaseColor } as CSSProperties}
              >
                <input
                  type="color"
                  value={effectiveControls.removedBaseColor}
                  onChange={(event) => {
                    const nextColor = event.currentTarget.value
                    setDraftRemovedBaseColor(nextColor)
                    scheduleRemovedBaseColorCommit(nextColor)
                  }}
                  onBlur={(event) => flushRemovedBaseColorCommit(event.currentTarget.value)}
                  className="settings-diff-color-input"
                  aria-label={t('userSettings.appearance.diffEditor.fields.removedColor.label')}
                />
              </span>
              <code className="settings-diff-color-code">{effectiveControls.removedBaseColor}</code>
            </div>
          </label>
        </div>

        <div className="settings-diff-control-group">
          <IntensityControl
            label={t('userSettings.appearance.diffEditor.fields.textIntensity.label')}
            description={t('userSettings.appearance.diffEditor.fields.textIntensity.description')}
            value={controls.textHighlightIntensity}
            onChange={setDiffAppearanceTextHighlightIntensity}
          />
          <IntensityControl
            label={t('userSettings.appearance.diffEditor.fields.lineIntensity.label')}
            description={t('userSettings.appearance.diffEditor.fields.lineIntensity.description')}
            value={controls.lineHighlightIntensity}
            onChange={setDiffAppearanceLineHighlightIntensity}
          />
          <IntensityControl
            label={t('userSettings.appearance.diffEditor.fields.gutterIntensity.label')}
            description={t('userSettings.appearance.diffEditor.fields.gutterIntensity.description')}
            value={controls.gutterTintIntensity}
            onChange={setDiffAppearanceGutterTintIntensity}
          />
          <IntensityControl
            label={t('userSettings.appearance.diffEditor.fields.unchangedIntensity.label')}
            description={t('userSettings.appearance.diffEditor.fields.unchangedIntensity.description')}
            value={controls.unchangedRegionTintIntensity}
            onChange={setDiffAppearanceUnchangedRegionTintIntensity}
          />
        </div>

        <div className="settings-diff-control-group settings-diff-control-group--toggles">
          <ToggleControl
            label={t('userSettings.appearance.diffEditor.fields.highContrast.label')}
            description={t('userSettings.appearance.diffEditor.fields.highContrast.description')}
            checked={previewResolvedDiffAppearance.settings.useHighContrastDiff}
            onChange={setDiffAppearanceHighContrast}
          />
          <ToggleControl
            label={t('userSettings.appearance.diffEditor.fields.autoContrast.label')}
            description={t('userSettings.appearance.diffEditor.fields.autoContrast.description')}
            checked={previewResolvedDiffAppearance.settings.autoContrastText}
            onChange={setDiffAppearanceAutoContrastText}
          />
        </div>
      </div>

      <div className="settings-diff-engine-hint">
        {t('userSettings.appearance.diffEditor.engineHint')}
      </div>
    </div>
  )
}

export default DiffAppearanceSection
