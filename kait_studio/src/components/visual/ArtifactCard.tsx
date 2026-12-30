import { memo, useMemo } from 'react'

import ArtifactStyle, {
  type ArtifactBlock,
  type ArtifactData,
  type ArtifactType,
} from '../chat/blocks/tool_call/ArtifactStyle'

type VisualArtifactData = ArtifactData & {
  artifactType?: ArtifactType | 'app'
}

interface ArtifactCardProps {
  data: VisualArtifactData | null
  interactive?: boolean
}

function normalizeArtifactType(value: unknown): ArtifactType {
  if (typeof value !== 'string') return 'html'
  return (value === 'app' ? 'react' : value) as ArtifactType
}

function ArtifactCard({ data, interactive = true }: ArtifactCardProps) {
  const artifactBlock = useMemo<ArtifactBlock | null>(() => {
    if (!data) return null

    const artifactType = normalizeArtifactType(data.artifact_type || data.artifactType)
    const content = typeof data.content === 'string' ? data.content : undefined
    const title = typeof data.title === 'string' ? data.title : 'Artifact'
    const styles = typeof data.styles === 'string' ? data.styles : ''
    const language = typeof data.language === 'string' ? data.language : 'javascript'

    return {
      status: 'completed',
      artifactData: {
        ...data,
        artifact_type: artifactType,
        title,
        content,
        styles,
        language,
      },
      arguments: {
        artifact_type: artifactType,
        content,
        title,
        styles,
        language,
      },
    }
  }, [data])

  if (!artifactBlock) return null

  const content = <ArtifactStyle block={artifactBlock} />
  if (interactive) return content

  return <div className="pointer-events-none">{content}</div>
}

export default memo(ArtifactCard)
