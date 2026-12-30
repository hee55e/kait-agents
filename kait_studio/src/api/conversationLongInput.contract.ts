export interface LongInputProjectionTextRange {
  start: number
  end: number
  text: string
}

export interface LongInputOffsetRange {
  start: number
  end: number
}

export interface LongInputProjectionPayload {
  schema: 'kait.long_input_projection.v1'
  handle: string
  revision: number
  total_chars: number
  total_utf8_bytes: number
  projected_ranges: LongInputProjectionTextRange[]
  omitted_ranges: LongInputOffsetRange[]
  reader?: {
    tool?: string
    availability?: string
    instruction?: string
  }
}

export interface LongInputAssetManifest {
  schema: 'kait.long_input_asset.v1'
  handle: string
  revision: number
  state: 'active'
  media_type: 'text/plain'
  encoding: 'utf-8'
  total_chars: number
  total_utf8_bytes: number
  projection: {
    schema: 'kait.long_input_projection.v1'
    projected_ranges: LongInputOffsetRange[]
    omitted_ranges: LongInputOffsetRange[]
  }
  reader?: {
    tool?: string
    availability?: string
  }
}

export interface MessageLongInputRangeResponse {
  schema: 'kait.long_input_history_read.v1'
  message_id: string
  handle: string
  revision: number
  range: {
    unit: 'unicode_code_point'
    start: number
    end: number
  }
  text: string
  total_chars: number
  total_utf8_bytes: number
  returned_chars: number
  returned_utf8_bytes: number
  next_offset: number | null
  eof: boolean
  max_chars_applied: number
}

export interface MessageLongInputRangeOptions {
  offset?: number
  maxChars?: number
  signal?: AbortSignal
}
