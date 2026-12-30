import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { isAxiosError } from 'axios'

import apiClient from '../../../../api/client'
import { useTranslation, type TranslationKey } from '../../../../locales'
import type { BlockTemplateProps } from '../../BlockRenderer'
import { extractToolAppArtifactPayload } from '../../utils/mcpApp'
import { buildToolAppInitializeResult } from './toolAppInitialize'

type JsonRpcId = string | number | null

interface JsonRpcError {
  code: number
  message: string
  data?: unknown
}

interface JsonRpcMessage {
  jsonrpc?: string
  id?: JsonRpcId
  method?: string
  params?: unknown
  result?: unknown
  error?: JsonRpcError
}

const PROTOCOL_VERSION = '2026-01-26'
const HOST_INFO = {
  name: 'KAIT Studio',
  version: '1.0.0',
}
const TOOL_APP_STATE_GET_METHOD = 'kait/tool-app-state/get'
const TOOL_APP_STATE_SET_METHOD = 'kait/tool-app-state/set'
const TOOL_APP_STATE_DELETE_METHOD = 'kait/tool-app-state/delete'
const toolAppKey = (suffix: string): TranslationKey => `toolSegments.toolApp.${suffix}` as TranslationKey

interface ToolAppLoadError {
  translationKey: TranslationKey
  cause?: unknown
}

class ToolAppResourceError extends Error {
  constructor(readonly translationKey: TranslationKey) {
    super(translationKey)
  }
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

function decodeBase64Utf8(value: string): string {
  const binary = atob(value)
  const bytes = Uint8Array.from(binary, (char) => char.charCodeAt(0))
  return new TextDecoder().decode(bytes)
}

function normalizeToolResult(result: unknown): Record<string, unknown> {
  const record = asRecord(result)
  if (record) return record
  if (typeof result === 'string') {
    return {
      content: [{ type: 'text', text: result }],
    }
  }
  return {
    content: [{ type: 'text', text: JSON.stringify(result ?? '') }],
  }
}

function extractResourceHtml(
  resourcesReadResult: unknown,
  expectedUri: string
): string | null {
  const resultRecord = asRecord(resourcesReadResult)
  if (!resultRecord) return null

  const contents = Array.isArray(resultRecord.contents)
    ? resultRecord.contents
    : null
  if (!contents || contents.length === 0) return null

  const entry =
    contents.find((item) => {
      const itemRecord = asRecord(item)
      if (!itemRecord) return false
      return itemRecord.uri === expectedUri
    }) || contents[0]

  const entryRecord = asRecord(entry)
  if (!entryRecord) return null

  const mimeType = typeof entryRecord.mimeType === 'string' ? entryRecord.mimeType : ''
  if (mimeType && !mimeType.includes('text/html')) {
    return null
  }

  if (typeof entryRecord.text === 'string') {
    return entryRecord.text
  }
  if (typeof entryRecord.blob === 'string') {
    try {
      return decodeBase64Utf8(entryRecord.blob)
    } catch {
      return null
    }
  }
  return null
}

function isJsonRpcRequest(message: JsonRpcMessage): boolean {
  return message.jsonrpc === '2.0' && typeof message.method === 'string'
}

function resolveHostTheme(): 'light' | 'dark' {
  if (typeof window === 'undefined') return 'light'
  const root = window.document?.documentElement
  if (root?.classList.contains('dark')) return 'dark'
  return window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

function isExternalHttpUri(uri: string): boolean {
  return /^https?:\/\//i.test(uri)
}

function isSafeExternalUrl(url: string): boolean {
  try {
    const parsed = new URL(url)
    return parsed.protocol === 'http:' || parsed.protocol === 'https:'
  } catch {
    return false
  }
}

function resolveBridgeErrorMessage(error: unknown, fallback: string): string {
  if (isAxiosError(error)) {
    const status = error.response?.status
    const errorBody = asRecord(error.response?.data)
    const detail =
      (typeof errorBody?.detail === 'string' && errorBody.detail) ||
      (typeof errorBody?.message === 'string' && errorBody.message) ||
      null
    if (detail && status) return `${detail} (HTTP ${status})`
    if (detail) return detail
    if (status) return `${fallback} (HTTP ${status})`
  }
  if (error instanceof Error && error.message) {
    return error.message
  }
  return fallback
}

function applyToolAppHtmlShims(html: string): string {
  const rewritten = html.replace(
    /window\.localStorage/g,
    '(window.__kaitLocalStorage||window.localStorage)'
  )

  if (rewritten.includes('__KAIT_TOOL_APP_SHIMS__')) {
    return rewritten
  }

  const shimScript = `<script id="__KAIT_TOOL_APP_SHIMS__">(function(){var g=window;try{var p='__kait_storage_probe__';g.localStorage.setItem(p,'1');g.localStorage.removeItem(p);return;}catch(_e){}var m=new Map();var s={getItem:function(k){k=String(k);return m.has(k)?m.get(k):null;},setItem:function(k,v){m.set(String(k),String(v));},removeItem:function(k){m.delete(String(k));},clear:function(){m.clear();},key:function(i){var a=Array.from(m.keys());return a[i]||null;}};Object.defineProperty(s,'length',{get:function(){return m.size;}});g.__kaitLocalStorage=s;try{Object.defineProperty(g,'localStorage',{value:s,configurable:true});}catch(_ignore){}})();</script>`

  if (/<head[^>]*>/i.test(rewritten)) {
    return rewritten.replace(/<head[^>]*>/i, (match) => `${match}\n${shimScript}`)
  }
  return `${shimScript}\n${rewritten}`
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => {
    window.setTimeout(resolve, ms)
  })
}

function ToolAppStyle({ block }: BlockTemplateProps) {
  const { t, locale } = useTranslation()
  const iframeRef = useRef<HTMLIFrameElement | null>(null)
  const initializedRef = useRef(false)
  const notifiedRef = useRef(false)

  const [html, setHtml] = useState<string>('')
  const [srcUrl, setSrcUrl] = useState<string>('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<ToolAppLoadError | null>(null)
  const [runtimeBridgeError, setRuntimeBridgeError] = useState<string | null>(null)

  const blockArtifactData = (block as { artifactData?: unknown }).artifactData
  const blockToolName = typeof block.toolName === 'string' ? block.toolName : undefined
  const toolAppPayload = useMemo(
    () => extractToolAppArtifactPayload(blockArtifactData, blockToolName),
    [blockArtifactData, blockToolName]
  )

  const postToView = useCallback((message: JsonRpcMessage) => {
    const targetWindow = iframeRef.current?.contentWindow
    if (!targetWindow) return
    targetWindow.postMessage(message, '*')
  }, [])

  const sendInitialToolNotifications = useCallback(() => {
    if (!initializedRef.current || notifiedRef.current || !toolAppPayload) return

    postToView({
      jsonrpc: '2.0',
      method: 'ui/notifications/tool-input',
      params: {
        arguments: toolAppPayload.input || {},
      },
    })
    postToView({
      jsonrpc: '2.0',
      method: 'ui/notifications/tool-result',
      params: normalizeToolResult(toolAppPayload.result),
    })
    notifiedRef.current = true
  }, [toolAppPayload, postToView])

  useEffect(() => {
    initializedRef.current = false
    notifiedRef.current = false
  }, [toolAppPayload?.toolCallId, toolAppPayload?.resourceUri, toolAppPayload?.toolName])

  useEffect(() => {
    if (!toolAppPayload) {
      setError({ translationKey: toolAppKey('errors.payloadNotFound') })
      setLoading(false)
      setHtml('')
      setSrcUrl('')
      setRuntimeBridgeError(null)
      return
    }

    let cancelled = false
    const run = async () => {
      setLoading(true)
      setError(null)
      setRuntimeBridgeError(null)

      try {
        if (isExternalHttpUri(toolAppPayload.resourceUri)) {
          if (!cancelled) {
            setSrcUrl(toolAppPayload.resourceUri)
            setHtml('')
            setLoading(false)
          }
          return
        }

        const maxAttempts = 2
        let resolvedHtml: string | null = null
        let lastFetchError: unknown = null

        for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
          try {
            const bridgeResponse = await apiClient.bridgeToolApp(
              toolAppPayload.toolName,
              'resources/read',
              { uri: toolAppPayload.resourceUri }
            )
            resolvedHtml = extractResourceHtml(
              bridgeResponse.result,
              toolAppPayload.resourceUri
            )
            if (!resolvedHtml) {
              throw new ToolAppResourceError(toolAppKey('errors.invalidHtmlResource'))
            }
            break
          } catch (attemptError) {
            lastFetchError = attemptError
            const status = isAxiosError(attemptError) ? attemptError.response?.status : undefined
            if (attempt < maxAttempts && (status === 502 || status === 503 || status === 504)) {
              await sleep(250)
              continue
            }
            break
          }
        }

        if (!resolvedHtml) {
          throw lastFetchError ?? new ToolAppResourceError(toolAppKey('errors.resourceLoadFailed'))
        }

        if (!cancelled) {
          setHtml(applyToolAppHtmlShims(resolvedHtml))
          setSrcUrl('')
        }
      } catch (fetchError) {
        if (cancelled) return
        console.error(
          '[ToolApp] resource load failed',
          {
            toolName: toolAppPayload.toolName,
            resourceUri: toolAppPayload.resourceUri,
          },
          fetchError
        )
        setError(fetchError instanceof ToolAppResourceError
          ? { translationKey: fetchError.translationKey }
          : { translationKey: toolAppKey('errors.resourceLoadFailed'), cause: fetchError })
        setHtml('')
        setSrcUrl('')
      } finally {
        if (!cancelled) {
          setLoading(false)
        }
      }
    }

    void run()

    return () => {
      cancelled = true
    }
  }, [toolAppPayload])

  useEffect(() => {
    if (!toolAppPayload) return undefined

    const handleMessage = (event: MessageEvent<unknown>) => {
      if (event.source !== iframeRef.current?.contentWindow) return

      const message = asRecord(event.data) as JsonRpcMessage | null
      if (!message || !isJsonRpcRequest(message)) return

      const requestId = message.id
      const method = message.method as string

      if (method === 'ui/initialize') {
        if (requestId === undefined) return
        const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
        postToView({
          jsonrpc: '2.0',
          id: requestId,
          result: buildToolAppInitializeResult({
            protocolVersion: PROTOCOL_VERSION,
            hostInfo: HOST_INFO,
            theme: resolveHostTheme(),
            platform: 'web',
            locale,
            timeZone,
            userAgent: 'kait-studio',
            toolName: toolAppPayload.toolName,
            toolCallId: toolAppPayload.toolCallId,
            toolInputSchema: toolAppPayload.inputSchema,
          }),
        })
        return
      }

      if (method === 'ui/notifications/initialized') {
        initializedRef.current = true
        sendInitialToolNotifications()
        return
      }

      if (method === 'ui/update-model-context') {
        if (requestId === undefined) return
        postToView({
          jsonrpc: '2.0',
          id: requestId,
          result: {},
        })
        return
      }

      if (method === 'ui/message') {
        if (requestId === undefined) return
        postToView({
          jsonrpc: '2.0',
          id: requestId,
          result: {
            isError: true,
          },
        })
        return
      }

      if (method === 'ui/open-link') {
        if (requestId === undefined) return
        const params = asRecord(message.params) || {}
        const rawUrl = typeof params.url === 'string' ? params.url.trim() : ''
        const allowed = rawUrl.length > 0 && isSafeExternalUrl(rawUrl)

        let opened = false
        if (allowed) {
          try {
            const popup = window.open(rawUrl, '_blank', 'noopener,noreferrer')
            opened = popup !== null
          } catch {
            opened = false
          }
        }

        postToView({
          jsonrpc: '2.0',
          id: requestId,
          result: opened ? {} : { isError: true },
        })
        return
      }

      if (method === 'ui/request-display-mode') {
        if (requestId === undefined) return
        postToView({
          jsonrpc: '2.0',
          id: requestId,
          result: {
            mode: 'inline',
          },
        })
        return
      }

      if (
        method === TOOL_APP_STATE_GET_METHOD ||
        method === TOOL_APP_STATE_SET_METHOD ||
        method === TOOL_APP_STATE_DELETE_METHOD
      ) {
        if (requestId === undefined) return
        const params = asRecord(message.params) || {}
        const key = typeof params.key === 'string' ? params.key.trim() : ''
        const namespace =
          typeof params.namespace === 'string' && params.namespace.trim().length > 0
            ? params.namespace.trim()
            : undefined

        if (!key) {
          postToView({
            jsonrpc: '2.0',
            id: requestId,
            error: {
              code: -32602,
              message: 'Invalid params: key is required',
            },
          })
          return
        }

        let stateRequest: Promise<unknown>
        if (method === TOOL_APP_STATE_GET_METHOD) {
          stateRequest = apiClient.getToolAppState(toolAppPayload.toolName, key, namespace)
        } else if (method === TOOL_APP_STATE_SET_METHOD) {
          if (!Object.prototype.hasOwnProperty.call(params, 'value')) {
            postToView({
              jsonrpc: '2.0',
              id: requestId,
              error: {
                code: -32602,
                message: 'Invalid params: value is required',
              },
            })
            return
          }
          stateRequest = apiClient.setToolAppState(
            toolAppPayload.toolName,
            key,
            params.value,
            namespace
          )
        } else {
          stateRequest = apiClient.deleteToolAppState(toolAppPayload.toolName, key, namespace)
        }

        void stateRequest
          .then((result) => {
            postToView({
              jsonrpc: '2.0',
              id: requestId,
              result,
            })
          })
          .catch((stateError) => {
            const errorMessage = resolveBridgeErrorMessage(
              stateError,
              'Tool App state request failed'
            )
            setRuntimeBridgeError(`[${method}] ${errorMessage}`)
            postToView({
              jsonrpc: '2.0',
              id: requestId,
              error: {
                code: -32000,
                message: errorMessage,
              },
            })
          })
        return
      }

      if (method !== 'tools/call' && method !== 'resources/read') {
        if (requestId !== undefined) {
          postToView({
            jsonrpc: '2.0',
            id: requestId,
            error: {
              code: -32601,
              message: `Unsupported method: ${method}`,
            },
          })
        }
        return
      }

      if (requestId === undefined) return
      const params = asRecord(message.params) || {}

      const bridgeMethod = method as 'tools/call' | 'resources/read'
      const callBridgeWithRetry = async () => {
        const maxAttempts = 2
        let lastError: unknown = null
        for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
          try {
            return await apiClient.bridgeToolApp(toolAppPayload.toolName, bridgeMethod, params)
          } catch (attemptError) {
            lastError = attemptError
            const status = isAxiosError(attemptError) ? attemptError.response?.status : undefined
            if (attempt < maxAttempts && (status === 502 || status === 503 || status === 504)) {
              await sleep(250)
              continue
            }
            break
          }
        }
        throw lastError ?? new Error('Tool App bridge call failed')
      }

      void callBridgeWithRetry()
        .then((bridgeResult) => {
          postToView({
            jsonrpc: '2.0',
            id: requestId,
            result: bridgeResult.result,
          })
        })
        .catch((bridgeError) => {
          const errorMessage = resolveBridgeErrorMessage(
            bridgeError,
            'Tool App bridge call failed'
          )
          setRuntimeBridgeError(`[${method}] ${errorMessage}`)
          postToView({
            jsonrpc: '2.0',
            id: requestId,
            error: {
              code: -32000,
              message: errorMessage,
            },
          })
        })
    }

    window.addEventListener('message', handleMessage)
    return () => {
      window.removeEventListener('message', handleMessage)
    }
  }, [toolAppPayload, postToView, sendInitialToolNotifications, locale])

  useEffect(
    () => () => {
      postToView({
        jsonrpc: '2.0',
        method: 'ui/resource-teardown',
        params: {},
      })
    },
    [postToView]
  )

  if (loading) {
    return (
      <div className="rounded-xl border border-white/10 bg-[#111827] px-3 py-3 text-xs text-gray-300">
        {t(toolAppKey('states.loading'))}
      </div>
    )
  }

  if (error || !toolAppPayload) {
    return (
      <div className="rounded-xl border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-3 py-3 text-xs text-[color:var(--status-danger-text)]">
        <div className="font-semibold">{t(toolAppKey('errors.renderFailed'))}</div>
        <div className="mt-1 break-all">{error ? resolveBridgeErrorMessage(error.cause, t(error.translationKey)) : t(toolAppKey('errors.payloadNotFound'))}</div>
        {toolAppPayload && (
          <div className="mt-1 break-all text-[color:var(--status-danger-text)]">
            {toolAppPayload.toolName} · {toolAppPayload.resourceUri}
          </div>
        )}
      </div>
    )
  }

  return (
    <div className="space-y-2">
      <div className="rounded-lg border border-white/10 bg-[#0B1020] px-3 py-2 text-[11px] text-gray-300">
        <div className="font-medium text-gray-200">{toolAppPayload.toolName}</div>
        <div className="truncate text-gray-400">{toolAppPayload.resourceUri}</div>
      </div>
      <iframe
        ref={iframeRef}
        title={`tool-app-${toolAppPayload.toolName}`}
        src={srcUrl || undefined}
        srcDoc={srcUrl ? undefined : html}
        className="h-[420px] w-full rounded-xl border border-white/10 bg-white"
        sandbox="allow-scripts allow-forms allow-modals allow-popups allow-downloads allow-popups-to-escape-sandbox"
      />
      {runtimeBridgeError && (
        <div className="rounded-lg border border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)] px-3 py-2 text-[11px] text-[color:var(--status-warning-text)]">
          <div className="font-semibold">{t(toolAppKey('errors.rpcError'))}</div>
          <div className="mt-1 break-all">{runtimeBridgeError}</div>
        </div>
      )}
    </div>
  )
}

export default memo(ToolAppStyle)
