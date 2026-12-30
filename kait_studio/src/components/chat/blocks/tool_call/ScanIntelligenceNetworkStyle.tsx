import { memo, type Dispatch, type SetStateAction } from 'react'
import DelegationBaseStyle, { type DelegationStyleBlock } from './DelegationBaseStyle'

interface ScanIntelligenceNetworkStyleProps {
  block: DelegationStyleBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

function ScanIntelligenceNetworkStyle({ block, expanded, setExpanded }: ScanIntelligenceNetworkStyleProps) {
  return (
    <DelegationBaseStyle
      variant="scan_intelligence_network"
      block={block}
      expanded={expanded}
      setExpanded={setExpanded}
    />
  )
}

export default memo(ScanIntelligenceNetworkStyle)
