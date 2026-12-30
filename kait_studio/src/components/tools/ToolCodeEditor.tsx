import { useState, useEffect, useRef, type KeyboardEvent, type ChangeEvent } from 'react'
import { Copy, Check } from 'lucide-react'

/** Component props */
interface ToolCodeEditorProps {
  code?: string
  onChange?: (code: string) => void
  height?: number
}

/** Line numbers props */
interface LineNumbersProps {
  code: string
  height: number
}

/**
 * Python Code Editor for UTCP Native Tools
 *
 * Syntax highlighting 및 기본 Edit 기능 제공
 */
function ToolCodeEditor({ code, onChange, height = 400 }: ToolCodeEditorProps) {
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const [copied, setCopied] = useState(false)

  // 기본 코드 템플릿
  const defaultCode = `def execute(inputs: dict) -> dict:
    """
    Tool execution function.
    Args:
        inputs: input parameter dictionary
    Returns:
        result dictionary, e.g. {"result": ...}
    """
    # Read input values
    query = inputs.get("query", "")

    # Processing logic
    result = f"Processed: {query}"

    return {"result": result}`

  useEffect(() => {
    if (!code && onChange) {
      onChange(defaultCode)
    }
  }, [])

  const handleCopy = async () => {
    await navigator.clipboard.writeText(code || defaultCode)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    // Tab key handling
    if (e.key === 'Tab') {
      e.preventDefault()
      const target = e.target as HTMLTextAreaElement
      const start = target.selectionStart
      const end = target.selectionEnd
      const currentCode = code || ''
      const newCode = currentCode.substring(0, start) + '    ' + currentCode.substring(end)
      onChange?.(newCode)

      // Set cursor position after tab
      setTimeout(() => {
        target.selectionStart = target.selectionEnd = start + 4
      }, 0)
    }
  }

  const handleChange = (e: ChangeEvent<HTMLTextAreaElement>) => {
    onChange?.(e.target.value)
  }

  return (
    <div className="relative border border-ide-border rounded overflow-hidden">
      {/* Toolbar */}
      <div className="flex items-center justify-between px-3 py-2 bg-ide-panel border-b border-ide-border">
        <span className="text-xs text-ide-muted">Python</span>
        <div className="flex items-center gap-2">
          <button
            onClick={handleCopy}
            className="btn-icon !p-1"
            title="Copy code"
          >
            {copied ? <Check size={14} className="status-text-success" /> : <Copy size={14} />}
          </button>
        </div>
      </div>

      {/* Editor */}
      <div className="relative">
        <LineNumbers code={code || defaultCode} height={height} />
        <textarea
          ref={textareaRef}
          value={code || defaultCode}
          onChange={handleChange}
          onKeyDown={handleKeyDown}
          spellCheck={false}
          className="w-full bg-ide-bg text-ide-text font-mono text-xs p-3 pl-12 resize-none focus:outline-none"
          style={{ height: `${height}px`, tabSize: 4 }}
        />
      </div>

      {/* Footer */}
      <div className="px-3 py-1.5 bg-ide-panel border-t border-ide-border">
        <p className="text-2xs text-ide-muted">
          Define <code className="text-ide-accent">execute(inputs: dict) -&gt; dict</code> function.
          Use <code className="text-ide-accent">inputs.get("param_name")</code> to access parameters.
        </p>
      </div>
    </div>
  )
}

/**
 * Line Numbers Component
 */
function LineNumbers({ code, height }: LineNumbersProps) {
  const lines = (code || '').split('\n').length

  return (
    <div
      className="absolute left-0 top-0 w-10 bg-ide-panel border-r border-ide-border text-right pr-2 py-3 select-none pointer-events-none overflow-hidden"
      style={{ height: `${height}px` }}
    >
      {Array.from({ length: lines }, (_, i) => (
        <div key={i} className="text-2xs text-ide-muted leading-[18px]">
          {i + 1}
        </div>
      ))}
    </div>
  )
}

export default ToolCodeEditor
