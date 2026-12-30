import { memo } from 'react'
import { Image } from 'lucide-react'
import GenericDataBlock from '../common/GenericDataBlock'

const getIcon = () => <Image size={14} />

const DefaultStyle = ({ block }: { block: any }) => {
  return (
    <GenericDataBlock 
      block={block} 
      label="Image" 
      icon={getIcon()}
    />
  )
}

export default memo(DefaultStyle)
