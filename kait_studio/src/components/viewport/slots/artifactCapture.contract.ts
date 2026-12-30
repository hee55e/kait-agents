export type ArtifactCaptureState = 'ready' | 'error' | 'timeout'

export interface ArtifactCaptureResult {
  state: ArtifactCaptureState
  error?: string
}

export interface ArtifactCaptureControls {
  captureMode?: boolean
  captureTimeoutMs?: number
  onCaptureStateChange?: (result: ArtifactCaptureResult) => void
}
