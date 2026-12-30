import { memo } from 'react'
import { Video } from 'lucide-react'
import GenericDataBlock from '../common/GenericDataBlock'

const getIcon = () => <Video size={14} />

const DefaultStyle = ({ block }: { block: any }) => {
  return (
    <GenericDataBlock 
      block={block} 
      label="Video" 
      icon={getIcon()}
    />
  )
}

export default memo(DefaultStyle)
