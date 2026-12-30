import type { TraceNode } from './model/types'

const RUNNING_TRACE_STATUSES = new Set([
  'generating',
  'running',
  'pending',
  'queued',
  'in_progress',
  'in-progress',
  'streaming',
  'processing',
  'active',
])

const INTERRUPTED_TRACE_STATUSES = new Set([
  'interrupted',
  'cancelled',
  'canceled',
  'aborted',
])

const ERROR_TRACE_STATUSES = new Set([
  'error',
  'failed',
  'failure',
  'timeout',
])

export function normalizeTraceStatus(status: unknown): string {
  return typeof status === 'string' ? status.trim().toLowerCase() : ''
}

export function isRunningTraceStatus(status: unknown): boolean {
  return RUNNING_TRACE_STATUSES.has(normalizeTraceStatus(status))
}

export function isInterruptedTraceStatus(status: unknown): boolean {
  return INTERRUPTED_TRACE_STATUSES.has(normalizeTraceStatus(status))
}

export function isErrorTraceStatus(status: unknown): boolean {
  return ERROR_TRACE_STATUSES.has(normalizeTraceStatus(status))
}

export function isRunningTraceNode(node: Pick<TraceNode, 'metadata'>): boolean {
  return isRunningTraceStatus(node.metadata?.status)
}
