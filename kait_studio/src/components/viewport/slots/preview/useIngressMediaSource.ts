import { useEffect, useState } from 'react'
import apiClient from '../../../../api/client'

// Only the Open With local-file path opts in. Use existing authenticated filesystem
// authority rather than file://, relaxed webSecurity, or a new unrestricted read IPC.
export function useIngressMediaSource(path: string | null, enabled: boolean, reloadVersion: number) {
  const [result, setResult] = useState<{ key: string; url: string | null; error: string | null } | null>(null)
  const key = `${path || ''}:${reloadVersion}`
  useEffect(() => {
    setResult(null)
    if (!enabled || !path) return
    let active = true
    let objectUrl: string | null = null
    void apiClient.readFileRawBlob(path).then(blob => {
      if (!active) return
      objectUrl = URL.createObjectURL(blob)
      setResult({ key, url: objectUrl, error: null })
    }).catch(error => {
      if (active) setResult({ key, url: null, error: error instanceof Error ? error.message : 'Unable to read local file' })
    })
    return () => {
      active = false
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [enabled, path, reloadVersion, key])
  const current = enabled && result?.key === key ? result : null
  return { url: current?.url || null, error: current?.error || null, loading: enabled && !current }
}
