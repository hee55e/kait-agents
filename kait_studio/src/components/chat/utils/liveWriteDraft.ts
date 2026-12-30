/**
 * Write/edit adapter over the shared live tool-argument projection.
 *
 * The decoding lives in liveToolArguments.ts; this file only declares what
 * write/edit arguments *mean* (action + path are identity, content/new_string
 * is the body) and shapes them for the filesystem tool style.
 *
 * The draft stays a preview surface and is never turned into a diff payload —
 * that contract is locked in liveEditDiffStreaming.test.ts.
 */

import { projectLiveArguments, type LiveArgumentSpec } from './liveToolArguments'

export { countDraftLines, formatDraftMeter } from './liveToolArguments'

export interface LiveWriteDraft {
  action: string | null
  path: string | null
  text: string
  fieldComplete: boolean
}

export const WRITE_DRAFT_SPEC: LiveArgumentSpec = {
  headerKeys: ['action', 'path'],
  bodyKeys: ['content', 'new_string'],
}

export function extractLiveWriteDraft(
  partialArguments: unknown,
  fallbackArguments?: unknown
): LiveWriteDraft | null {
  const projection = projectLiveArguments(partialArguments, WRITE_DRAFT_SPEC, fallbackArguments)
  if (!projection) return null

  return {
    action: projection.header.action ?? null,
    path: projection.header.path ?? null,
    text: projection.body?.text ?? '',
    fieldComplete: projection.body?.complete ?? false,
  }
}
