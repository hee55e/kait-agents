/**
 * ProcessorSkillQuickBinding - standalone SkillBrowserModal host for the
 * processor node's "N Skills" segment.
 *
 * The processor-owned binding controller is shared with connector-associated
 * Skill controls so both surfaces write through the canonical Skill API and
 * ProcessorUnit.config.skills contract.
 */
import { shallow } from 'zustand/shallow'

import useStore from '../../stores/useStore'
import SkillBrowserModal from '../skills/SkillBrowserModal'
import { useProcessorSkillBindingController } from './useProcessorSkillBindingController'

interface SkillBindingStore {
  processorSkillBindingProcessorId: string | null
  closeProcessorSkillBinding: () => void
}

interface HostProps {
  processorId: string
  onClose: () => void
}

function ProcessorSkillQuickBindingHost({ processorId, onClose }: HostProps) {
  const binding = useProcessorSkillBindingController(processorId)

  return (
    <SkillBrowserModal
      open
      processorId={processorId}
      skills={binding.skills}
      workDomains={binding.workDomains}
      loading={binding.loading}
      error={binding.error}
      statusMessage={binding.statusMessage}
      limitations={binding.limitations}
      pendingSkillName={binding.pendingSkillName}
      pendingSkillNames={binding.pendingSkillNames}
      bulkPending={binding.bulkPending}
      isSkillActive={binding.isSkillActive}
      onToggleSkill={binding.toggleSkill}
      onBulkToggleSkills={binding.toggleSkillsBulk}
      onRefresh={binding.refresh}
      onClose={onClose}
    />
  )
}

export default function ProcessorSkillQuickBinding() {
  const { processorId, close } = useStore(
    (state) => ({
      processorId: ((state as unknown as SkillBindingStore).processorSkillBindingProcessorId || null) as string | null,
      close: (state as unknown as SkillBindingStore).closeProcessorSkillBinding,
    }),
    shallow,
  )

  if (!processorId) return null
  return <ProcessorSkillQuickBindingHost key={processorId} processorId={processorId} onClose={close} />
}
