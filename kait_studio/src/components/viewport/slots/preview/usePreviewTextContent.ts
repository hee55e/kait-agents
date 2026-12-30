import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import apiClient from '../../../../api/client'
import { MARKDOWN_RENDER_CHAR_LIMIT } from './constants'
import type { MediaType } from './types'
import { trimPreviewText } from './utils'
import { isOfficePreviewFile } from './officePreview'

interface UsePreviewTextContentParams {
  filePath: string | null
  mediaType: MediaType
  inlineMarkdown: string | null
  inlineText: string | null
  reloadVersion: number
}

interface UsePreviewTextContentReturn {
  textLoading: boolean
  textError: string | null
  hasTextContent: boolean
  canRenderMarkdown: boolean
  textPreview: { preview: string; truncated: boolean }
  clearCachedText: (targetPath: string | null) => void
}

export function usePreviewTextContent({
  filePath,
  mediaType,
  inlineMarkdown,
  inlineText,
  reloadVersion,
}: UsePreviewTextContentParams): UsePreviewTextContentReturn {
  const [textLoading, setTextLoading] = useState(false)
  const [textError, setTextError] = useState<string | null>(null)
  const [fetchedText, setFetchedText] = useState<string | null>(null)
  const textCacheRef = useRef<Map<string, string>>(new Map())

  const shouldLoadText = useMemo(() => {
    if (inlineMarkdown || inlineText) return false
    if (!filePath) return false
    if (isOfficePreviewFile(filePath)) return false
    return mediaType === 'markdown' || mediaType === 'text' || mediaType === 'document'
  }, [filePath, inlineMarkdown, inlineText, mediaType])

  const effectiveText = inlineMarkdown ?? inlineText ?? fetchedText ?? ''
  const hasTextContent = effectiveText.length > 0
  const textPreview = useMemo(() => trimPreviewText(effectiveText), [effectiveText])
  const canRenderMarkdown = mediaType === 'markdown' && textPreview.preview.length <= MARKDOWN_RENDER_CHAR_LIMIT

  const clearCachedText = useCallback((targetPath: string | null) => {
    if (!targetPath) return
    textCacheRef.current.delete(targetPath)
  }, [])

  useEffect(() => {
    let isCancelled = false

    if (!shouldLoadText || !filePath) {
      setTextLoading(false)
      setTextError(null)
      setFetchedText(null)
      return () => {
        isCancelled = true
      }
    }

    const cached = textCacheRef.current.get(filePath)
    if (cached !== undefined) {
      setFetchedText(cached)
      setTextLoading(false)
      setTextError(null)
      return () => {
        isCancelled = true
      }
    }

    setTextLoading(true)
    setTextError(null)

    apiClient.readFileContent(filePath)
      .then((response) => {
        if (isCancelled) return
        const content = typeof response.content === 'string' ? response.content : ''
        textCacheRef.current.set(filePath, content)
        setFetchedText(content)
      })
      .catch((err: unknown) => {
        if (isCancelled) return
        const message = err as { response?: { data?: { detail?: string } }; message?: string }
        setTextError(message.response?.data?.detail || message.message || 'Failed to load text preview')
      })
      .finally(() => {
        if (!isCancelled) {
          setTextLoading(false)
        }
      })

    return () => {
      isCancelled = true
    }
  }, [filePath, shouldLoadText, reloadVersion])

  return {
    textLoading,
    textError,
    hasTextContent,
    canRenderMarkdown,
    textPreview,
    clearCachedText,
  }
}
