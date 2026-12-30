import { memo, type Dispatch, type SetStateAction } from 'react'
import DelegationBaseStyle, { type DelegationStyleBlock } from './DelegationBaseStyle'

interface FetchDelegationResultStyleProps {
  block: DelegationStyleBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

function FetchDelegationResultStyle({ block, expanded, setExpanded }: FetchDelegationResultStyleProps) {
  return (
    <DelegationBaseStyle
      variant="fetch_delegation_result"
      block={block}
      expanded={expanded}
      setExpanded={setExpanded}
    />
  )
}

export default memo(FetchDelegationResultStyle)
