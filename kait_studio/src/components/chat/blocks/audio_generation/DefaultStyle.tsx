import { memo } from 'react'
import { Music } from 'lucide-react'
import GenericDataBlock from '../common/GenericDataBlock'

const getIcon = () => <Music size={14} />

const DefaultStyle = ({ block }: { block: any }) => {
  return (
    <GenericDataBlock 
      block={block} 
      label="Audio" 
      icon={getIcon()}
    />
  )
}

export default memo(DefaultStyle)
