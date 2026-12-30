import type { ViewportAppDetail } from '../../../api/uiRuntime.contract'
import type { ViewportInstanceState } from '../../../stores/viewportStore'

import type { ArtifactType } from './ArtifactSkeleton'

const VIEWPORT_APP_ARTIFACT_TYPES = new Set<ArtifactType>([
  'html',
  'react',
  'svg',
  'mermaid',
  'code',
  'app',
])

export function resolveViewportAppArtifactType(type: string): ArtifactType {
  return VIEWPORT_APP_ARTIFACT_TYPES.has(type as ArtifactType) ? type as ArtifactType : 'html'
}

export function projectViewportAppDetail(detail: ViewportAppDetail): ViewportInstanceState {
  const artifactType = resolveViewportAppArtifactType(detail.type)
  return {
    app_id: detail.app_id,
    viewport_id: detail.viewport_id || undefined,
    content: detail.code,
    title: detail.title,
    styles: detail.styles,
    language: detail.language,
    artifactType,
    artifact_type: artifactType,
    version: detail.version,
    persisted_at: detail.persisted_at,
    isStreaming: false,
  }
}
