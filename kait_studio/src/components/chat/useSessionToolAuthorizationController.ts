import { isAxiosError } from 'axios'
import { useCallback, useEffect, useMemo, useState } from 'react'

import type {
  SessionToolAuthorizationDocument,
  SessionToolAuthorizationEffectiveRequest,
  SessionToolAuthorizationEffectiveResponse,
} from '../../api/sessionToolAuthorization.contract'
import type { ToolAuthorizationRule } from '../../api/executorConfig.contract'
import { useTranslation } from '../../locales'
import type { SessionToolAuthorizationResource } from '../../resources/sessionToolAuthorizationResource'
import { authorizationRuleIdentity, validateAuthorizationRules } from '../connectors/shared/toolAuthorizationModel'

export interface SessionToolAuthorizationController {
  sessionId: string
  opened: boolean
  document: SessionToolAuthorizationDocument | null
  rules: ToolAuthorizationRule[]
  loading: boolean
  saving: boolean
  staleConflict: boolean
  error: string | null
  dirty: boolean
  validationError: string | null
  open: () => void
  reload: () => Promise<void>
  setRules: (rules: ToolAuthorizationRule[]) => void
  save: () => Promise<boolean>
  saveRules: (rules: ToolAuthorizationRule[]) => Promise<boolean>
  previewEffective: (
    request: SessionToolAuthorizationEffectiveRequest,
    options?: { signal?: AbortSignal; force?: boolean; ttlMs?: number },
  ) => Promise<SessionToolAuthorizationEffectiveResponse>
}

interface UseSessionToolAuthorizationControllerOptions {
  sessionId: string | null | undefined
  resource: SessionToolAuthorizationResource
}

function normalizeSessionId(sessionId: string | null | undefined): string {
  return typeof sessionId === 'string' ? sessionId.trim() : ''
}

function canonicalRules(rules: ToolAuthorizationRule[]): ToolAuthorizationRule[] {
  return rules
    .map((rule) => ({
      ...(rule.connector_instance_id ? { connector_instance_id: rule.connector_instance_id.trim().toLowerCase() } : {}),
      ...(rule.tool_name ? { tool_name: rule.tool_name.trim().toLowerCase() } : {}),
      ...(rule.action ? { action: rule.action.trim().toLowerCase() } : {}),
      effect: rule.effect,
    }))
    .sort((left, right) => authorizationRuleIdentity(left).localeCompare(authorizationRuleIdentity(right)))
}

function revisionConflict(error: unknown): boolean {
  return isAxiosError(error) && error.response?.status === 409
}

export function useSessionToolAuthorizationController({
  sessionId: rawSessionId,
  resource,
}: UseSessionToolAuthorizationControllerOptions): SessionToolAuthorizationController {
  const { t } = useTranslation()
  const sessionId = normalizeSessionId(rawSessionId)
  const [opened, setOpened] = useState(false)
  const [document, setDocument] = useState<SessionToolAuthorizationDocument | null>(null)
  const [rules, setRulesState] = useState<ToolAuthorizationRule[]>([])
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [staleConflict, setStaleConflict] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const applyDocument = useCallback((next: SessionToolAuthorizationDocument) => {
    setDocument(next)
    setRulesState(next.rules)
    setStaleConflict(false)
  }, [])

  const reload = useCallback(async () => {
    if (!sessionId) return
    setLoading(true)
    setError(null)
    try {
      applyDocument(await resource.load(sessionId, { force: true }))
    } catch (loadError) {
      console.error('[SessionToolAuthorization] Failed to load session policy:', loadError)
      setError(t('chat.toolPolicy.errors.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [applyDocument, resource, sessionId, t])

  useEffect(() => {
    setDocument(null)
    setRulesState(previous => previous.length === 0 ? previous : [])
    setError(null)
    setStaleConflict(false)
    setOpened(false)
  }, [sessionId])

  useEffect(() => {
    if (!opened || !sessionId || document || loading) return
    setLoading(true)
    resource.load(sessionId)
      .then(applyDocument)
      .catch((loadError) => {
        console.error('[SessionToolAuthorization] Failed to lazily open session policy:', loadError)
        setError(t('chat.toolPolicy.errors.loadFailed'))
      })
      .finally(() => setLoading(false))
  }, [applyDocument, document, loading, opened, resource, sessionId, t])

  const normalizedRules = useMemo(() => canonicalRules(rules), [rules])
  const validationError = useMemo(() => validateAuthorizationRules(normalizedRules), [normalizedRules])
  const dirty = useMemo(() => {
    if (!document) return false
    return JSON.stringify(normalizedRules) !== JSON.stringify(canonicalRules(document.rules))
  }, [document, normalizedRules])

  const setRules = useCallback((nextRules: ToolAuthorizationRule[]) => {
    setRulesState(nextRules)
    setError(null)
    setStaleConflict(false)
  }, [])

  const saveRules = useCallback(async (nextRules: ToolAuthorizationRule[]): Promise<boolean> => {
    if (!sessionId || !document) return false
    const canonicalNextRules = canonicalRules(nextRules)
    if (validateAuthorizationRules(canonicalNextRules)) return false
    setSaving(true)
    setError(null)
    setStaleConflict(false)
    try {
      applyDocument(await resource.update(sessionId, {
        expected_revision: document.revision,
        rules: canonicalNextRules,
      }))
      return true
    } catch (saveError) {
      console.error('[SessionToolAuthorization] Failed to save session policy:', saveError)
      if (revisionConflict(saveError)) {
        resource.invalidate(sessionId)
        setStaleConflict(true)
        setError(t('chat.toolPolicy.errors.staleWrite'))
      } else {
        setError(t('chat.toolPolicy.errors.saveFailed'))
      }
      return false
    } finally {
      setSaving(false)
    }
  }, [applyDocument, document, resource, sessionId, t])

  const save = useCallback(async (): Promise<boolean> => {
    if (validationError || !dirty) return false
    return saveRules(normalizedRules)
  }, [dirty, normalizedRules, saveRules, validationError])

  const previewEffective = useCallback((
    request: SessionToolAuthorizationEffectiveRequest,
    options?: { signal?: AbortSignal; force?: boolean; ttlMs?: number },
  ) => {
    if (!sessionId) return Promise.reject(new Error('sessionId is required'))
    return resource.resolveEffective(sessionId, request, options)
  }, [resource, sessionId])

  const open = useCallback(() => setOpened(true), [])

  return {
    sessionId,
    opened,
    document,
    rules,
    loading,
    saving,
    staleConflict,
    error,
    dirty,
    validationError,
    open,
    reload,
    setRules,
    save,
    saveRules,
    previewEffective,
  }
}
