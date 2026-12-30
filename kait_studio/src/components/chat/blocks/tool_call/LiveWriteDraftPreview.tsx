/**
 * Write/edit face of the shared live draft strip.
 *
 * Shows the file being written as it grows: file name on the left, `+N` lines
 * on the right, code body auto-scrolling. Deliberately NOT a diff: the Diff
 * Review identity is canonical-result-owned (locked by registry/routing.test.ts
 * and liveEditDiffStreaming.test.ts), so this never parses the draft into diff
 * rows — it only mirrors the backend's streamed argument facts.
 */
import { formatDraftMeter, type LiveWriteDraft } from '../../utils/liveWriteDraft'
import { LiveDraftStrip } from './LiveDraftStrip'

function draftFileName(path: string): string {
  const segments = path.split(/[\\/]/).filter(Boolean)
  return segments[segments.length - 1] || path
}

export function LiveWriteDraftPreview({ draft }: { draft: LiveWriteDraft }) {
  return (
    <LiveDraftStrip
      text={draft.text}
      label={draft.path ? draftFileName(draft.path) : null}
      labelTitle={draft.path}
      meter={formatDraftMeter(draft.text)}
      testId="live-write-draft"
    />
  )
}

export default LiveWriteDraftPreview
