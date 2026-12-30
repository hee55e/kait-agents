import { useState } from 'react'
import { Check, Copy } from 'lucide-react'
import clsx from 'clsx'
import type { MultimodalItem } from '../model/types'
import { isMultimodalArray, resolveMultimodalImageUrl } from '../utils/dataViewerUtils'

interface DataViewerProps {
  data: unknown
}

export default function DataViewer({ data }: DataViewerProps) {
  const [copied, setCopied] = useState(false)

  if (data === undefined || data === null) {
    return <span className="debug-data-empty">No data</span>
  }

  if (isMultimodalArray(data)) {
    return (
      <div className="space-y-2">
        {data.map((item, idx) => (
          <MultimodalItemView key={idx} item={item} />
        ))}
      </div>
    )
  }

  const displayData = typeof data === 'object' ? JSON.stringify(data, null, 2) : String(data)
  const isLong = displayData.length > 500

  const handleCopy = async () => {
    if (!navigator.clipboard?.writeText) return
    await navigator.clipboard.writeText(displayData)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  return (
    <div className="debug-data-viewer">
      <button
        type="button"
        onClick={handleCopy}
        className={clsx(
          'debug-data-viewer-copy',
          copied && 'debug-data-viewer-copy--success'
        )}
        title="Copy"
      >
        {copied ? <Check size={12} /> : <Copy size={12} />}
      </button>
      <pre className={clsx(
        'debug-data-viewer-pre',
        isLong && 'debug-data-viewer-pre--scrollable'
      )}>
        {displayData}
      </pre>
    </div>
  )
}

interface MultimodalItemViewProps {
  item: MultimodalItem
}

function MultimodalItemView({ item }: MultimodalItemViewProps) {
  if (item.type === 'text') {
    return (
      <div className="debug-multimodal-item">
        <span className="debug-multimodal-label">Text</span>
        <span className="debug-multimodal-text">{item.text}</span>
      </div>
    )
  }

  if (item.type === 'image_url') {
    const url = resolveMultimodalImageUrl(item.image_url)
    return (
      <div className="debug-multimodal-item">
        <span className="debug-multimodal-label">Image</span>
        {url?.startsWith('data:') ? (
          <img src={url} alt="Content" className="debug-multimodal-image" />
        ) : (
          <span className="debug-multimodal-text truncate block">{url}</span>
        )}
      </div>
    )
  }

  return (
    <pre className="debug-data-viewer-pre">
      {JSON.stringify(item, null, 2)}
    </pre>
  )
}
