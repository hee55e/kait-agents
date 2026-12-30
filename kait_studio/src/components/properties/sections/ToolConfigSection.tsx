import { useState, type ChangeEvent } from 'react'
import PropertyField from '../PropertyField'
import PropertySection from '../PropertySection'
import ExpandedEditorModal, { ExpandEditorButton } from '../../common/ExpandedEditorModal'
import { useTranslation } from '../../../locales'

/** Schema property */
interface SchemaProperty {
  type?: string
  description?: string
  default?: unknown
}

/** Tool manifest */
interface ToolManifest {
  inputs?: {
    properties?: Record<string, SchemaProperty>
    required?: string[]
  }
}

/** Tool type */
interface Tool {
  name: string
  display_name?: string
}

/** Node schema expression */
interface ExpressionGuide {
  expressions: Array<{
    pattern: string
    description?: string
  }>
}

/** Node schema */
interface NodeSchema {
  expression_guide?: ExpressionGuide
}

/** Node data */
interface NodeData {
  nodeType?: string
  processorId?: string
  tool_name?: string
  tool_config?: Record<string, unknown>
  [key: string]: unknown
}

/** Component props */
interface ToolConfigSectionProps {
  expanded: boolean
  onToggle: () => void
  localData: NodeData
  handleChange: (field: string, value: unknown) => void
  handleNestedChange: (parent: string, field: string, value: unknown) => void
  tools: Tool[]
  manifest: ToolManifest | null
  nodeSchema: NodeSchema | null
}

/**
 * ToolConfigSection - Tool 노드 Settings 섹션
 */
function ToolConfigSection({
  expanded,
  onToggle,
  localData,
  handleChange,
  handleNestedChange,
  tools,
  manifest,
  nodeSchema,
}: ToolConfigSectionProps) {
  const { t } = useTranslation()
  const [toolConfigExpanded, setToolConfigExpanded] = useState(false)
  // tool_node만 표시
  const isToolNode = localData.nodeType === 'tool_node' && !localData.processorId

  if (!isToolNode) {
    return null
  }

  return (
    <PropertySection
      title={t('properties.toolConfig.title')}
      expanded={expanded}
      onToggle={onToggle}
    >
      <PropertyField label={t('properties.toolConfig.tool')}>
        <select
          value={localData.tool_name || ''}
          onChange={(e: ChangeEvent<HTMLSelectElement>) => handleChange('tool_name', e.target.value)}
          className="w-full bg-ide-panel border border-ide-border rounded px-2 py-1.5 text-sm text-ide-text focus:outline-none focus:border-ide-accent"
        >
          <option value="">{t('properties.toolConfig.selectTool')}</option>
          {(Array.isArray(tools) ? tools : []).map((t) => (
            <option key={t.name} value={t.name}>
              {t.display_name || t.name}
            </option>
          ))}
        </select>
      </PropertyField>

      {/* Expression Guide */}
      {nodeSchema?.expression_guide && (
        <div className="p-2 bg-ide-panel rounded border border-ide-border text-xs">
          <div className="text-ide-muted mb-1">{t('properties.toolConfig.expression')}</div>
          <div className="text-ide-text font-mono space-y-0.5">
            {nodeSchema.expression_guide.expressions.slice(0, 3).map((exp) => (
              <div key={exp.pattern}>
                <span className="text-ide-accent">{exp.pattern}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Tool Inputs - 동적 필드 */}
      {localData.tool_name && manifest?.inputs?.properties && (
        <div className="space-y-2">
          <div className="text-xs text-ide-muted">{t('properties.toolConfig.toolInputs')}</div>
          {Object.entries(manifest.inputs.properties).map(([key, schema]) => (
            <PropertyField
              key={key}
              label={key}
              helper={`${schema.description || ''} ${manifest.inputs?.required?.includes(key) ? t('properties.toolConfig.requiredSuffix') : ''}`}
            >
              <input
                type="text"
                value={(localData.tool_config?.[key] as string) ?? ''}
                placeholder={schema.default !== undefined ? String(schema.default) : `${schema.type}`}
                onChange={(e: ChangeEvent<HTMLInputElement>) => handleNestedChange('tool_config', key, e.target.value)}
                className="w-full bg-ide-panel border border-ide-border rounded px-2 py-1.5 text-sm text-ide-text font-mono focus:outline-none focus:border-ide-accent"
              />
            </PropertyField>
          ))}
        </div>
      )}

      {/* Fallback: JSON Editor */}
      {localData.tool_name && !manifest?.inputs?.properties && (
        <PropertyField label={t('properties.toolConfig.configJson')}>
          <div className="mb-1 flex justify-end">
            <ExpandEditorButton
              onClick={() => setToolConfigExpanded(true)}
              title={t('common.expandEditor')}
            />
          </div>
          <textarea
            value={JSON.stringify(localData.tool_config || {}, null, 2)}
            onChange={(e: ChangeEvent<HTMLTextAreaElement>) => {
              try {
                const config = JSON.parse(e.target.value)
                handleChange('tool_config', config)
              } catch {
                // Invalid JSON, ignore
              }
            }}
            rows={6}
            className="w-full bg-ide-panel border border-ide-border rounded px-2 py-1.5 text-sm text-ide-text font-mono focus:outline-none focus:border-ide-accent"
          />
          <ExpandedEditorModal
            open={toolConfigExpanded}
            onClose={() => setToolConfigExpanded(false)}
            title={t('properties.toolConfig.configJson')}
            subtitle={t('properties.toolConfig.fallbackEditorSubtitle')}
            closeLabel={t('common.close')}
          >
            <textarea
              value={JSON.stringify(localData.tool_config || {}, null, 2)}
              onChange={(e: ChangeEvent<HTMLTextAreaElement>) => {
                try {
                  const config = JSON.parse(e.target.value)
                  handleChange('tool_config', config)
                } catch {
                  // Invalid JSON, ignore
                }
              }}
              rows={20}
              className="input h-full min-h-[420px] resize-none font-mono text-sm leading-relaxed"
            />
          </ExpandedEditorModal>
        </PropertyField>
      )}
    </PropertySection>
  )
}

export default ToolConfigSection
