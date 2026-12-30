import { memo, useMemo } from 'react'

import ScriptNode from './ScriptNode'

interface SandboxNodeProps {
  data: {
    label?: string
    config?: {
      implementation?: {
        type?: string
        code?: string
      }
      [key: string]: unknown
    }
    isEntry?: boolean
    isTerminal?: boolean
  }
  selected?: boolean
  id: string
}

/**
 * Sandbox nodes share the established code-node geometry while adapting the
 * canonical nested implementation contract to ScriptNode's preview input.
 */
function SandboxNode({ data, ...props }: SandboxNodeProps) {
  const adaptedData = useMemo(() => ({
    ...data,
    label: data.label || 'Sandbox',
    config: {
      code: data.config?.implementation?.code,
    },
  }), [data])

  return <ScriptNode {...props} data={adaptedData} />
}

export default memo(SandboxNode)
