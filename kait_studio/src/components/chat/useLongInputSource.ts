import { useCallback, useEffect, useMemo, useState } from 'react'
import apiClient from '../../api/client'
import type { ParsedLongInputMessage } from './longInputManifest'

function isNonNegativeInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0
}

function utf8ByteLength(value: string): number {
  return new TextEncoder().encode(value).byteLength
}

export function isConsistentHistoryRangeResponse(
  response: Awaited<ReturnType<typeof apiClient.getMessageLongInputRange>>,
  options: {
    messageId: string
    expectedOffset: number
    expectedHandle: string
    expectedRevision: number
    expectedTotalChars: number
    expectedTotalUtf8Bytes: number
    requestedMaxChars: number
  },
): boolean {
  const {
    messageId,
    expectedOffset,
    expectedHandle,
    expectedRevision,
    expectedTotalChars,
    expectedTotalUtf8Bytes,
    requestedMaxChars,
  } = options
  if (
    response.schema !== 'kait.long_input_history_read.v1'
    || response.message_id !== messageId
    || response.handle !== expectedHandle
    || response.revision !== expectedRevision
    || response.range?.unit !== 'unicode_code_point'
    || response.total_chars !== expectedTotalChars
    || response.total_utf8_bytes !== expectedTotalUtf8Bytes
    || typeof response.text !== 'string'
    || typeof response.eof !== 'boolean'
    || !isNonNegativeInteger(response.range?.start)
    || !isNonNegativeInteger(response.range?.end)
    || !isNonNegativeInteger(response.returned_chars)
    || !isNonNegativeInteger(response.returned_utf8_bytes)
    || !isNonNegativeInteger(response.max_chars_applied)
    || response.range.start !== expectedOffset
    || response.range.end < response.range.start
    || response.range.end > expectedTotalChars
    || response.max_chars_applied < 1
    || response.max_chars_applied > requestedMaxChars
  ) {
    return false
  }

  const returnedChars = Array.from(response.text).length
  const returnedUtf8Bytes = utf8ByteLength(response.text)
  if (
    response.range.end - response.range.start !== returnedChars
    || response.returned_chars !== returnedChars
    || response.returned_utf8_bytes !== returnedUtf8Bytes
    || response.returned_chars > response.max_chars_applied
    || response.returned_utf8_bytes > expectedTotalUtf8Bytes
  ) {
    return false
  }

  if (response.eof) {
    return response.range.end === expectedTotalChars && response.next_offset === null
  }

  return response.range.end > response.range.start
    && response.range.end < expectedTotalChars
    && response.next_offset === response.range.end
}

export async function loadCompleteLongInputSource(
  messageId: string,
  parsed: ParsedLongInputMessage,
  signal?: AbortSignal,
): Promise<string> {
  const chunks: string[] = []
  let nextOffset = 0

  while (nextOffset < parsed.manifest.total_chars) {
    const response = await apiClient.getMessageLongInputRange(messageId, {
      offset: nextOffset,
      maxChars: 60_000,
      signal,
    })
    if (!isConsistentHistoryRangeResponse(response, {
      messageId,
      expectedOffset: nextOffset,
      expectedHandle: parsed.manifest.handle,
      expectedRevision: parsed.manifest.revision,
      expectedTotalChars: parsed.manifest.total_chars,
      expectedTotalUtf8Bytes: parsed.manifest.total_utf8_bytes,
      requestedMaxChars: 60_000,
    })) {
      throw new Error('long_input_manifest_mismatch')
    }
    signal?.throwIfAborted()
    chunks.push(response.text)
    if (response.eof) return chunks.join('')
    if (response.next_offset === null || response.next_offset <= nextOffset) {
      throw new Error('long_input_nonprogressing_page')
    }
    nextOffset = response.next_offset
  }

  return chunks.join('')
}


// One message/revision-scoped read shared by reader, copy and edit. Never cache globally.
export function useLongInputSource(messageId: string | undefined, parsed: ParsedLongInputMessage | null) {
  const resource = useMemo(() => ({
    text: null as string | null,
    pending: null as Promise<string> | null,
    controller: null as AbortController | null,
  }), [messageId, parsed])
  const [state, setState] = useState({ resource, loading: false, error: null as unknown })
  useEffect(() => () => resource.controller?.abort(), [resource])

  const load = useCallback((): Promise<string> => {
    if (resource.text !== null) return Promise.resolve(resource.text)
    if (resource.pending) return resource.pending
    if (!messageId || !parsed) return Promise.reject(new Error('long_input_unavailable'))
    const controller = new AbortController()
    resource.controller = controller
    setState({ resource, loading: true, error: null })
    resource.pending = loadCompleteLongInputSource(messageId, parsed, controller.signal)
      .then((text) => {
        controller.signal.throwIfAborted()
        resource.text = text
        setState({ resource, loading: false, error: null })
        return text
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setState({ resource, loading: false, error })
        throw error
      })
      .finally(() => { resource.pending = null })
    return resource.pending
  }, [messageId, parsed, resource])

  return {
    load,
    text: resource.text,
    loading: state.resource === resource && state.loading,
    error: state.resource === resource ? state.error : null,
  }
}

export type LongInputSource = ReturnType<typeof useLongInputSource>
