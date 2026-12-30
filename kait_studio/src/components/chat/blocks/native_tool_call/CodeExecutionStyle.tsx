/**
 * NativeToolCall CodeExecutionStyle - Code input/output display
 */
import { memo, useState, type Dispatch, type SetStateAction } from 'react'
import { AlertTriangle, Check, ChevronDown, ChevronRight, Terminal } from 'lucide-react'
import clsx from 'clsx'
import { ToolPolicyTrigger } from '../../ToolPolicyTrigger'
import { useToolPolicyRenderScope } from '../../ToolPolicyRenderScope'

/** Executable code data */
interface ExecutableCode {
  code?: string
}

/** Code execution result/data */
interface CodeExecutionData {
  error?: string
  output?: string
  code?: string
  executable_code?: ExecutableCode
}

/** Code execution block data */
export interface CodeExecutionBlock {
  completed?: boolean
  result?: CodeExecutionData
  data?: CodeExecutionData
  arguments?: {
    code?: string
    [key: string]: unknown
  }
  [key: string]: unknown
}

/** Component props */
export interface CodeExecutionStyleProps {
  block: CodeExecutionBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

function CodeExecutionStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: CodeExecutionStyleProps) {
  const policyTarget = useToolPolicyRenderScope()
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded

  const error = block.result?.error || block.data?.error
  const output = block.result?.output || block.data?.output

  // Error state
  if (error) {
    return (
      <div className="py-1">
        <div className="flex items-center gap-1.5 text-xs text-red-400">
          <ToolPolicyTrigger {...policyTarget} label="Open current-session policy for Code execution">
            <span className="inline-flex h-5 w-5 items-center justify-center rounded hover:text-red-300">
              <AlertTriangle size={12} />
            </span>
          </ToolPolicyTrigger>
          <button
            type="button"
            onClick={() => setExpanded(!expanded)}
            aria-expanded={expanded}
            className="flex min-w-0 flex-1 items-center gap-1.5 text-left hover:text-red-300"
          >
            <span>Code execution error</span>
            {expanded ? <ChevronDown size={10} /> : <ChevronRight size={10} />}
          </button>
        </div>
        {expanded && (
          <pre className="mt-1.5 text-[10px] bg-red-500/10 rounded p-2 text-red-300 max-h-32 overflow-auto whitespace-pre-wrap">
            {error}
          </pre>
        )}
      </div>
    )
  }

  // Running state - hidden (AI shows result directly)
  if (!block.completed) {
    return null
  }

  // Completed - minimal debug display
  const code = block.data?.code || block.data?.executable_code?.code || block.arguments?.code
  const hasContent = code || output

  return (
    <div className="py-0.5">
      <div className="flex items-center gap-1.5 text-[11px]">
        <ToolPolicyTrigger {...policyTarget} label="Open current-session policy for Code execution">
          <span className="inline-flex h-5 items-center gap-1 rounded px-0.5 hover:text-ide-muted">
            <Check size={10} className="text-green-500/60" />
            <Terminal size={10} />
          </span>
        </ToolPolicyTrigger>
        <button
          type="button"
          onClick={() => setExpanded(!expanded)}
          aria-expanded={expanded}
          disabled={!hasContent}
          className="flex min-w-0 flex-1 items-center gap-1.5 text-left transition-colors hover:text-ide-muted disabled:cursor-default disabled:hover:text-inherit"
        >
          <span>Code executed</span>
          {hasContent && (
            <ChevronRight
              size={10}
              className={clsx('transition-transform', expanded && 'rotate-90')}
            />
          )}
        </button>
      </div>
      {expanded && hasContent && (
        <div className="mt-1.5 space-y-2">
          {code && (
            <div>
              <div className="text-[9px] mb-0.5">Code</div>
              <pre className="text-[10px] bg-ide-bg rounded p-2 text-green-300/80 max-h-40 overflow-auto whitespace-pre-wrap font-mono">
                {code}
              </pre>
            </div>
          )}
          {output && (
            <div>
              <div className="text-[9px] mb-0.5">Output</div>
              <pre className="text-[10px] bg-ide-bg rounded p-2 max-h-32 overflow-auto whitespace-pre-wrap">
                {output}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

export default memo(CodeExecutionStyle)
