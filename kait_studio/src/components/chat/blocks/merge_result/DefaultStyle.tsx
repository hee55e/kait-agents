import { memo } from 'react'
import { Database } from 'lucide-react'
import GenericDataBlock from '../common/GenericDataBlock'

const getIcon = () => <Database size={14} />

const DefaultStyle = ({ block }: { block: any }) => {
  return (
    <GenericDataBlock 
      block={block} 
      label="Merge Result" 
      icon={getIcon()}
    />
  )
}

export default memo(DefaultStyle)
