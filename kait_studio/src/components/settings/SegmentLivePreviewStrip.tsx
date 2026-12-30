import { memo, useMemo } from 'react'
import { AppWindow, FileDiff, Wrench, type LucideIcon } from 'lucide-react'
import clsx from 'clsx'

import type { SegmentPreferences, SegmentTemplateSchema, TemplateOption } from '../../api/executorConfig.contract'
import { useTranslation } from '../../locales'
import { segmentRegistry } from '../chat/blocks/registry/index'
import {
  buildToolCallBadgeClassName,
  resolveToolCallStatusTone,
} from '../chat/blocks/tool_call/segmentChrome'
import {
  resolveToolCallSegmentChrome,
  TOOL_CALL_SEGMENT_MODES,
  type ToolCallSegmentFamily,
} from '../chat/blocks/tool_call/segmentModes'
import {
  buildToolCallFamilyRootClassName,
  ToolCallFamilyCanvas,
} from '../chat/blocks/tool_call/toolCallVisualGrammar'
import { useToolCallSegmentModeStore } from '../../stores/toolCallSegmentModeStore'

interface SegmentLivePreviewStripProps {
  preferences: SegmentPreferences
  schema: SegmentTemplateSchema | null
  previewVariables?: Record<string, string>
}

interface PreviewSlotDefinition {
  id: 'execution' | 'diff' | 'app'
  titleKey: 'userSettings.segmentsPanel.preview.defaultTitle' | 'userSettings.segmentsPanel.preview.diffTitle' | 'userSettings.segmentsPanel.preview.appTitle'
  defaultSummaryKey:
    | 'userSettings.segmentsPanel.preview.defaultSummary'
    | 'userSettings.segmentsPanel.preview.diffSummary'
    | 'userSettings.segmentsPanel.preview.appSummary'
  preferenceKey: string
  fallbackTemplate: string
  family: ToolCallSegmentFamily
  icon: LucideIcon
  addBadge?: string
  removeBadge?: string
}

interface ToolCallTemplateMeta {
  label?: string
  description?: string
  features?: string[]
}

interface ResolvedPreviewTemplateState {
  currentTemplate: string
  currentTemplateLabel: string
  summary: string
  featureLabels: string[]
}

const TOOL_CALL_MANIFEST = segmentRegistry.getManifest('tool_call') as {
  templates?: Record<string, ToolCallTemplateMeta>
} | null

const PREVIEW_SLOTS: PreviewSlotDefinition[] = [
  {
    id: 'execution',
    titleKey: 'userSettings.segmentsPanel.preview.defaultTitle',
    defaultSummaryKey: 'userSettings.segmentsPanel.preview.defaultSummary',
    preferenceKey: 'tool_call',
    fallbackTemplate: 'default',
    family: 'execution',
    icon: Wrench,
  },
  {
    id: 'diff',
    titleKey: 'userSettings.segmentsPanel.preview.diffTitle',
    defaultSummaryKey: 'userSettings.segmentsPanel.preview.diffSummary',
    preferenceKey: 'tool_call:edit_file',
    fallbackTemplate: 'diff',
    family: 'mutator',
    icon: FileDiff,
    addBadge: '+4',
    removeBadge: '-1',
  },
  {
    id: 'app',
    titleKey: 'userSettings.segmentsPanel.preview.appTitle',
    defaultSummaryKey: 'userSettings.segmentsPanel.preview.appSummary',
    preferenceKey: 'tool_call:manage_app',
    fallbackTemplate: 'app',
    family: 'execution',
    icon: AppWindow,
  },
]

function humanizeToken(value: string): string {
  return value
    .split(/[_\-\s]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

function resolveSchemaTemplateOption(
  options: TemplateOption[] | undefined,
  templateName: string
): TemplateOption | null {
  if (!Array.isArray(options)) return null
  return options.find((option) => option?.name === templateName) || null
}

function resolvePreviewTemplateState(
  slot: PreviewSlotDefinition,
  preferences: SegmentPreferences,
  schema: SegmentTemplateSchema | null,
  defaultSummary: string
): ResolvedPreviewTemplateState {
  const schemaType = schema?.types?.[slot.preferenceKey]
  const manifestTemplates = TOOL_CALL_MANIFEST?.templates || {}
  const validTemplates = new Set<string>([
    slot.fallbackTemplate,
    ...Object.keys(manifestTemplates),
    ...(schemaType?.templates || []).map((template) => template.name).filter(Boolean),
  ])

  const defaultTemplate = schemaType?.default_template || slot.fallbackTemplate
  const requestedTemplate = preferences[slot.preferenceKey] || preferences.tool_call || defaultTemplate
  const currentTemplate = validTemplates.has(requestedTemplate) ? requestedTemplate : defaultTemplate

  const schemaOption = resolveSchemaTemplateOption(schemaType?.templates, currentTemplate)
  const manifestTemplate = manifestTemplates[currentTemplate]
  const currentTemplateLabel = schemaOption?.display_name || manifestTemplate?.label || humanizeToken(currentTemplate)
  const summary = (
    currentTemplate === slot.fallbackTemplate
      ? defaultSummary
      : schemaOption?.description || manifestTemplate?.description || defaultSummary
  )

  const featureLabels = Array.isArray(manifestTemplate?.features)
    ? manifestTemplate.features.slice(0, 2).map(humanizeToken)
    : []

  return {
    currentTemplate,
    currentTemplateLabel,
    summary,
    featureLabels,
  }
}

function SegmentLivePreviewStrip({ preferences, schema, previewVariables }: SegmentLivePreviewStripProps) {
  const { t } = useTranslation()
  const modes = useToolCallSegmentModeStore((state) => state.modes)

  const previewVariableStyle = useMemo<Record<string, string> | undefined>(() => {
    if (!previewVariables) return undefined
    return Object.entries(previewVariables).reduce<Record<string, string>>((acc, [name, value]) => {
      acc[name] = value
      return acc
    }, {})
  }, [previewVariables])

  const previewStates = useMemo(
    () => PREVIEW_SLOTS.map((slot) => ({
      slot,
      state: resolvePreviewTemplateState(slot, preferences, schema, t(slot.defaultSummaryKey)),
    })),
    [preferences, schema, t]
  )

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <div>
          <div className="text-sm font-medium text-ide-text">{t('userSettings.segmentsPanel.preview.title')}</div>
          <div className="text-xs text-ide-muted">{t('userSettings.segmentsPanel.preview.subtitle')}</div>
        </div>
        <span className="text-xs text-ide-muted">
          {t('userSettings.segmentsPanel.preview.badge')}
        </span>
      </div>

      <div className="space-y-2">
        {previewStates.map(({ slot, state }) => {
          const Icon = slot.icon
          const mode = modes[slot.family]
          const modeLabel = TOOL_CALL_SEGMENT_MODES.find((entry) => entry.id === mode)?.label || humanizeToken(mode)
          const chrome = resolveToolCallSegmentChrome(mode)
          const statusTone = resolveToolCallStatusTone('done')
          const detailSignals = state.featureLabels.length > 0
            ? state.featureLabels
            : [`Template ${state.currentTemplateLabel}`, `Mode ${modeLabel}`]

          return (
            <div
              key={slot.id}
              className={clsx(
                'tool-call-block overflow-hidden',
                buildToolCallFamilyRootClassName(chrome, slot.family, 'done')
              )}
              data-segment-family={slot.family}
              data-segment-mode={mode}
              style={{
                ...(previewVariableStyle || {}),
                boxShadow: 'var(--tool-shadow, none)',
                fontSize: 'var(--tool-font-size, inherit)',
              }}
            >
              <div
                className="tool-call-header flex items-start gap-2 px-3 py-2"
                style={{
                  backgroundColor: 'var(--tool-header-bg, transparent)',
                }}
              >
                <div className={chrome.iconWrapClassName}>
                  <div className={clsx(chrome.iconShellClassName, statusTone.iconShellClassName)}>
                    <Icon size={chrome.iconGraphicSize} className={clsx(chrome.iconGraphicClassName, statusTone.fallbackToolIconClassName)} />
                  </div>
                </div>

                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5 min-w-0 flex-wrap">
                    <span className="tool-call-name text-xs font-medium text-ide-text">
                      {t(slot.titleKey)}
                    </span>
                    <span className="inline-flex items-center rounded-full border border-ide-border/70 px-1.5 py-0.5 text-[10px] leading-none text-ide-muted">
                      {state.currentTemplateLabel}
                    </span>
                    <span className="inline-flex items-center rounded-full border border-ide-border/70 px-1.5 py-0.5 text-[10px] leading-none text-ide-muted">
                      {modeLabel}
                    </span>
                    {slot.addBadge && (
                      <span className={buildToolCallBadgeClassName(chrome, 'add')}>{slot.addBadge}</span>
                    )}
                    {slot.removeBadge && (
                      <span className={buildToolCallBadgeClassName(chrome, 'remove')}>{slot.removeBadge}</span>
                    )}
                  </div>

                  <div className="tool-call-muted mt-1 text-[11px] leading-5 text-ide-muted">
                    {state.summary}
                  </div>
                </div>

                <ToolCallFamilyCanvas family={slot.family} status="done" className="mt-0.5" />
              </div>

              <div
                className={clsx('tool-call-result px-3 py-2', chrome.previewShellClassName)}
                style={{
                  backgroundColor: 'var(--tool-result-bg, transparent)',
                }}
              >
                <div className="flex flex-wrap gap-1.5 text-[10px] leading-none text-ide-muted">
                  {detailSignals.map((signal) => (
                    <span
                      key={`${slot.id}:${signal}`}
                      className="inline-flex items-center rounded-full border border-ide-border/60 px-1.5 py-0.5"
                    >
                      {signal}
                    </span>
                  ))}
                </div>
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}

export default memo(SegmentLivePreviewStrip)
