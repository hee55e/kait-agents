import PropertyField from '../PropertyField'
import PropertySection from '../PropertySection'
import { useTranslation } from '../../../locales'

/** Processor type */
interface Processor {
  processor_id: string
  name: string
  processor_type: string
  description?: string
}

/** Node data */
interface NodeData {
  processorId?: string
  [key: string]: unknown
}

/** Component props */
interface ProcessorRefSectionProps {
  expanded: boolean
  onToggle: () => void
  localData: NodeData
  processors: Processor[]
}

/**
 * ProcessorRefSection - Processor 참조 노드 Info 섹션
 */
function ProcessorRefSection({
  expanded,
  onToggle,
  localData,
  processors,
}: ProcessorRefSectionProps) {
  const { t } = useTranslation()
  // processorId가 있는 노드만 표시 (드래그로 Create된 processor 참조)
  const hasProcessorId = !!localData.processorId

  if (!hasProcessorId) {
    return null
  }

  const processorId = localData.processorId
  const proc = processors.find(p => p.processor_id === processorId)

  return (
    <PropertySection
      title={t('properties.processorRef.title')}
      expanded={expanded}
      onToggle={onToggle}
    >
      {proc ? (
        <>
          <PropertyField label={t('properties.processorRef.processor')}>
            <div className="text-sm text-ide-text">{proc.name}</div>
          </PropertyField>
          <PropertyField label={t('properties.processorRef.type')}>
            <span className="px-2 py-0.5 text-xs text-ide-accent rounded">
              {proc.processor_type}
            </span>
          </PropertyField>
          {proc.description && (
            <div className="text-xs text-ide-muted">{proc.description}</div>
          )}
        </>
      ) : (
        <PropertyField label={t('properties.processorRef.processorId')}>
          <div className="text-xs text-ide-muted font-mono truncate">
            {processorId}
          </div>
        </PropertyField>
      )}

      <div className="text-xs text-ide-muted mt-2 pt-2 border-t border-ide-border">
        {t('properties.processorRef.editHint')}</div>
    </PropertySection>
  )
}

export default ProcessorRefSection
