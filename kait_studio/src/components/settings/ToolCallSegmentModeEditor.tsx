import { memo } from 'react'
import { Check, RotateCcw, Sparkles } from 'lucide-react'
import clsx from 'clsx'
import {
  TOOL_CALL_SEGMENT_FAMILIES,
  TOOL_CALL_SEGMENT_MODES,
  TOOL_CALL_SEGMENT_PRESETS,
} from '../chat/blocks/tool_call/segmentModes'
import { useToolCallSegmentModeStore } from '../../stores/toolCallSegmentModeStore'
import { useTranslation } from '../../locales'

function ToolCallSegmentModeEditor() {
  const { t } = useTranslation()
  const modes = useToolCallSegmentModeStore((state) => state.modes)
  const activePresetId = useToolCallSegmentModeStore((state) => state.activePresetId)
  const setFamilyMode = useToolCallSegmentModeStore((state) => state.setFamilyMode)
  const applyPreset = useToolCallSegmentModeStore((state) => state.applyPreset)
  const resetModes = useToolCallSegmentModeStore((state) => state.resetModes)

  return (
    <div className="space-y-3">
      <div className="rounded-2xl border border-ide-border/70 p-4 space-y-3">
        <div className="flex items-start justify-between gap-3">
          <div>
            <div className="text-sm font-medium text-ide-text flex items-center gap-2">
              <Sparkles size={15} className="text-ide-accent" />
              {t('userSettings.segmentsPanel.surface.modeEditor.title')}
            </div>
            <div className="mt-1 text-xs text-ide-muted max-w-2xl">
              {t('userSettings.segmentsPanel.surface.modeEditor.subtitle')}
            </div>
          </div>
          <button
            type="button"
            onClick={resetModes}
            className="inline-flex items-center gap-1.5 rounded-lg border border-ide-border/70 px-3 py-2 text-[11px] text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text"
          >
            <RotateCcw size={12} />
            {t('userSettings.segmentsPanel.surface.modeEditor.reset')}
          </button>
        </div>

        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {TOOL_CALL_SEGMENT_PRESETS.map((preset) => {
            const isActive = activePresetId === preset.id
            return (
              <button
                key={preset.id}
                type="button"
                onClick={() => applyPreset(preset.id)}
                className={clsx(
                  'rounded-2xl border px-4 py-3 text-left transition-colors',
                  isActive
                    ? ''
                    : 'border-ide-border/70 hover:bg-ide-hover'
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-medium text-ide-text">{preset.label}</span>
                  {isActive && <Check size={14} className="text-ide-accent" />}
                </div>
                <div className="mt-1 text-[11px] leading-5 text-ide-muted">{preset.description}</div>
                <div className="mt-3 flex flex-wrap gap-1.5 text-[10px] text-ide-muted">
                  {TOOL_CALL_SEGMENT_FAMILIES.map((family) => (
                    <span key={`${preset.id}:${family.id}`} className="rounded-full border border-ide-border/70 px-2 py-0.5">
                      {family.shortLabel} {TOOL_CALL_SEGMENT_MODES.find((mode) => mode.id === preset.modes[family.id])?.label || preset.modes[family.id]}
                    </span>
                  ))}
                </div>
              </button>
            )
          })}
        </div>
      </div>

      <div className="grid gap-3 xl:grid-cols-2">
        {TOOL_CALL_SEGMENT_FAMILIES.map((family) => {
          const currentMode = modes[family.id]
          const currentModeDefinition = TOOL_CALL_SEGMENT_MODES.find((mode) => mode.id === currentMode)
          return (
            <div key={family.id} className="rounded-2xl border border-ide-border/70 p-4 space-y-3">
              <div>
                <div className="text-sm font-medium text-ide-text">{family.label}</div>
                <div className="mt-1 text-[11px] leading-5 text-ide-muted">{family.description}</div>
                <div className="mt-2 text-[10px]">Applies to · {family.appliesTo}</div>
              </div>

              <div className="flex flex-wrap gap-2">
                {TOOL_CALL_SEGMENT_MODES.map((mode) => {
                  const isSelected = currentMode === mode.id
                  return (
                    <button
                      key={`${family.id}-${mode.id}`}
                      type="button"
                      onClick={() => setFamilyMode(family.id, mode.id)}
                      className={clsx(
                        'rounded-lg border px-3 py-2 text-xs transition-colors',
                        isSelected
                          ? 'text-ide-accent'
                          : 'border-ide-border/70 text-ide-muted hover:text-ide-text hover:bg-ide-hover'
                      )}
                    >
                      {mode.label}
                    </button>
                  )
                })}
              </div>

              <div className="rounded-xl border border-ide-border/70 px-3 py-2 text-[11px] text-ide-muted">
                {currentModeDefinition?.description || currentMode}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}

export default memo(ToolCallSegmentModeEditor)
