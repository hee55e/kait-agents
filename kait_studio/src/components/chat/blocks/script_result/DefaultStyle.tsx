import { memo } from 'react'
import { Code } from 'lucide-react'
import GenericDataBlock from '../common/GenericDataBlock'

const getIcon = () => <Code size={14} />

const DefaultStyle = ({ block }: { block: any }) => {
  return (
    <GenericDataBlock 
      block={block} 
      label="Script Result" 
      icon={getIcon()}
    />
  )
}

export default memo(DefaultStyle)
