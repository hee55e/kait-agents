import { useState } from 'react'
import { ChevronDown, ChevronRight, FileJson } from 'lucide-react'

interface GenericDataBlockProps {
    block: any
    label?: string
    icon?: React.ReactNode
}

export default function GenericDataBlock({ block, label, icon }: GenericDataBlockProps) {
    const [expanded, setExpanded] = useState(false)
    const displayLabel = label || block.type || 'Data Block'

    return (
        <section className="my-1 rounded-lg border border-blue-500/20 bg-blue-500/[0.05] px-3 py-2">
            <button
                onClick={() => setExpanded(!expanded)}
                className="flex w-full items-center gap-2 text-left text-xs text-blue-300/85 transition-colors hover:text-blue-300"
            >
                {icon || <FileJson size={14} />}
                <span className="font-medium">{displayLabel}</span>
                <span className="flex-1" />
                <span className="text-[10px] text-ide-muted">{expanded ? 'Hide payload' : 'Inspect payload'}</span>
                {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
            </button>

            {expanded && (
                <pre className="mt-2 max-h-60 overflow-auto rounded border border-ide-border/60 p-2 text-[10px] text-ide-muted whitespace-pre-wrap break-words">
                    {JSON.stringify(block, null, 2)}
                </pre>
            )}
        </section>
    )
}
