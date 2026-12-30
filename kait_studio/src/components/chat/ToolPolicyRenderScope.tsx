import { createContext, useContext, useMemo, type ReactNode } from 'react'

import type { BlockData } from './BlockRenderer'
import type { ToolPolicyTarget } from './ToolPolicyTrigger'

const ToolPolicyRenderScopeContext = createContext<ToolPolicyTarget | null>(null)

function normalizeText(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim().toLowerCase()
  return normalized || null
}

function isUuid(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(value.trim())
}

function blockRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
}

function parseArguments(value: unknown): Record<string, unknown> | null {
  const record = blockRecord(value)
  if (record) return record
  if (typeof value !== 'string' || !value.trim()) return null
  try {
    return blockRecord(JSON.parse(value))
  } catch {
    return null
  }
}

function resolveToolName(block: BlockData): string | null {
  return normalizeText(block.toolName) || normalizeText(block.tool_name) || normalizeText(block.name)
}

function resolveVerifiedAction(block: BlockData): string | null {
  const direct = normalizeText(block.action)
  if (direct) return direct
  const argumentsRecord = parseArguments(block.arguments)
  const partialArguments = parseArguments(block.partialArguments)
  return normalizeText(argumentsRecord?.action) || normalizeText(partialArguments?.action)
}

function resolveVerifiedConnectorInstanceId(block: BlockData): string | null {
  const candidates = [
    block.connectorInstanceId,
    block.connector_instance_id,
    block.connectorProfileInstanceId,
    block.connector_profile_instance_id,
  ]
  for (const candidate of candidates) {
    if (isUuid(candidate)) return candidate.trim().toLowerCase()
  }
  return null
}

export function ToolPolicyRenderScope({
  block,
  sessionId,
  children,
}: {
  block: BlockData
  sessionId?: string | null
  children: ReactNode
}) {
  const value = useMemo<ToolPolicyTarget>(() => ({
    sessionId: typeof sessionId === 'string' ? sessionId.trim() || null : null,
    toolName: resolveToolName(block),
    action: resolveVerifiedAction(block),
    connectorInstanceId: resolveVerifiedConnectorInstanceId(block),
  }), [block, sessionId])

  return <ToolPolicyRenderScopeContext.Provider value={value}>{children}</ToolPolicyRenderScopeContext.Provider>
}

export function useToolPolicyRenderScope(): ToolPolicyTarget {
  return useContext(ToolPolicyRenderScopeContext) || {}
}
