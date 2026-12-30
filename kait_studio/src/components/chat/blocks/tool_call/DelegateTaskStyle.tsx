import { memo, type Dispatch, type SetStateAction } from 'react'
import DelegationBaseStyle, { type DelegationStyleBlock } from './DelegationBaseStyle'

interface DelegateTaskStyleProps {
  block: DelegationStyleBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

function DelegateTaskStyle({ block, expanded, setExpanded }: DelegateTaskStyleProps) {
  return (
    <DelegationBaseStyle
      variant="delegate_task"
      block={block}
      expanded={expanded}
      setExpanded={setExpanded}
    />
  )
}

export default memo(DelegateTaskStyle)
