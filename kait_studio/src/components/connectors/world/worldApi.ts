import apiClient from '../../../api/client'
import {
  isRecord,
  normalizeBindingSet,
  normalizeBindingSets,
  normalizeCapabilityRows,
  toNonEmptyString,
} from './worldModel'
import type { WorldBindingSet, WorldCapabilitiesSnapshot, WorldToolPayload } from './worldTypes'

export async function executeWorldAction(inputs: WorldToolPayload): Promise<Record<string, unknown>> {
  const response = await apiClient.executeUtcpTool('world', inputs)
  const payload = isRecord(response.output) ? response.output : {}
  const message = toNonEmptyString(payload.error) || response.error || 'World action failed'

  if (response.success === false || payload.success === false || payload.ok === false) {
    throw new Error(message)
  }

  return payload
}

export async function fetchWorldBindingSets(): Promise<WorldBindingSet[]> {
  const payload = await executeWorldAction({ action: 'list_binding_sets' })
  const data = isRecord(payload.data) ? payload.data : {}
  return normalizeBindingSets(data.binding_sets)
}

export async function fetchWorldCapabilities(bindingSetName?: string | null): Promise<WorldCapabilitiesSnapshot> {
  const payload = await executeWorldAction(
    bindingSetName
      ? { action: 'capabilities', binding_set: bindingSetName, options: { view: 'full' } }
      : { action: 'capabilities', options: { view: 'full' } },
  )
  const data = isRecord(payload.data) ? payload.data : {}

  return {
    bindingSet: normalizeBindingSet(data.binding_set),
    rows: normalizeCapabilityRows(data.paths),
  }
}

export async function fetchWorldBindingSet(bindingSetName: string): Promise<WorldBindingSet | null> {
  const payload = await executeWorldAction({ action: 'get_binding_set', binding_set: bindingSetName })
  return normalizeBindingSet(isRecord(payload.data) ? payload.data : null)
}
