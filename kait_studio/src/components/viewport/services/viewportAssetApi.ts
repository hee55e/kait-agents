function resolveViewportAssetUrl(url: string): string {
  const devBackend =
    import.meta.env.VITE_BACKEND_URL || `http://${window.location.hostname}:17801`
  const baseUrl = import.meta.env.DEV ? devBackend : window.location.origin
  return url.startsWith('/') ? `${baseUrl}${url}` : url
}

async function fetchViewportAssetBlob(url: string): Promise<Blob> {
  const fullUrl = resolveViewportAssetUrl(url)
  const response = await fetch(fullUrl)
  if (!response.ok) {
    throw new Error(`Failed to fetch viewport asset: ${response.status}`)
  }
  return response.blob()
}

export async function convertViewportAssetToDataUrl(url: string): Promise<string> {
  const blob = await fetchViewportAssetBlob(url)

  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onloadend = () => resolve(reader.result as string)
    reader.onerror = reject
    reader.readAsDataURL(blob)
  })
}
