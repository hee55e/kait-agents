import { useState } from 'react'
import { Copy, Check, ChevronDown, ChevronUp, Code, FileCode } from 'lucide-react'
import { Prism as SyntaxHighlighter } from 'react-syntax-highlighter'
import { vscDarkPlus, vs } from 'react-syntax-highlighter/dist/esm/styles/prism'
import useStore from '../../stores/useStore'

/**
 * CodeArtifact Types
 */
interface LanguageInfo {
  label: string
  ext: string
}

interface CodeArtifactData {
  code?: string
  language?: string
  filename?: string
  description?: string
  line_numbers?: boolean
  collapsible?: boolean
  start_collapsed?: boolean
}

interface CodeArtifactProps {
  data: CodeArtifactData | null
  title?: string
}

/**
 * UVIP CodeArtifact Component
 *
 * Structured Output의 code_artifact 컴포넌트를 렌더링
 *
 * Expected data format:
 * {
 *   code: "function hello() { ... }",
 *   language: "javascript",  // 언어 (기본: "plaintext")
 *   filename: "hello.js",    // 파일명 (Select)
 *   description: "설명",     // 코드 설명 (Select)
 *   line_numbers: true,      // 줄 번호 표시 (기본: true)
 *   collapsible: false,      // 접기 가능 여부 (기본: false)
 *   start_collapsed: false   // 초기 접힌 상태 (기본: false)
 * }
 */

// 언어별 아이콘/라벨 매핑
const LANGUAGE_INFO: Record<string, LanguageInfo> = {
  javascript: { label: 'JavaScript', ext: 'js' },
  typescript: { label: 'TypeScript', ext: 'ts' },
  python: { label: 'Python', ext: 'py' },
  java: { label: 'Java', ext: 'java' },
  go: { label: 'Go', ext: 'go' },
  rust: { label: 'Rust', ext: 'rs' },
  cpp: { label: 'C++', ext: 'cpp' },
  c: { label: 'C', ext: 'c' },
  csharp: { label: 'C#', ext: 'cs' },
  ruby: { label: 'Ruby', ext: 'rb' },
  php: { label: 'PHP', ext: 'php' },
  swift: { label: 'Swift', ext: 'swift' },
  kotlin: { label: 'Kotlin', ext: 'kt' },
  scala: { label: 'Scala', ext: 'scala' },
  html: { label: 'HTML', ext: 'html' },
  css: { label: 'CSS', ext: 'css' },
  scss: { label: 'SCSS', ext: 'scss' },
  sql: { label: 'SQL', ext: 'sql' },
  json: { label: 'JSON', ext: 'json' },
  yaml: { label: 'YAML', ext: 'yaml' },
  xml: { label: 'XML', ext: 'xml' },
  markdown: { label: 'Markdown', ext: 'md' },
  bash: { label: 'Bash', ext: 'sh' },
  shell: { label: 'Shell', ext: 'sh' },
  powershell: { label: 'PowerShell', ext: 'ps1' },
  dockerfile: { label: 'Dockerfile', ext: '' },
  plaintext: { label: 'Text', ext: 'txt' }
}

export default function CodeArtifact({ data, title }: CodeArtifactProps) {
  const theme = useStore((state) => ((state as any).theme || 'dark') as string)
  const highlightStyle = theme === 'light' ? vs : vscDarkPlus

  const {
    code = '',
    language = 'plaintext',
    filename,
    description,
    line_numbers = true,
    collapsible = false,
    start_collapsed = false
  } = data || {}

  const [isCollapsed, setIsCollapsed] = useState(start_collapsed)
  const [copied, setCopied] = useState(false)

  const langInfo = LANGUAGE_INFO[language.toLowerCase()] || { label: language, ext: '' }

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(code)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch (err) {
      console.error('Failed to copy:', err)
    }
  }

  const lineCount = code.split('\n').length

  return (
    <div className="my-2 rounded-lg border border-ide-border overflow-hidden">
      {/* Header */}
      <div className="flex items-center justify-between px-3 py-2 bg-ide-sidebar border-b border-ide-border">
        <div className="flex items-center gap-2">
          <FileCode size={16} className="text-ide-muted" />
          <span className="text-sm font-medium text-ide-text">
            {filename || title || `code.${langInfo.ext || 'txt'}`}
          </span>
          <span className="text-xs px-1.5 py-0.5 rounded bg-ide-bg text-ide-muted">
            {langInfo.label}
          </span>
          <span className="text-xs text-ide-muted">
            {lineCount} lines
          </span>
        </div>

        <div className="flex items-center gap-1">
          {/* Copy button */}
          <button
            onClick={handleCopy}
            className="p-1.5 rounded hover:bg-ide-bg transition-colors"
            title="Copy code"
          >
            {copied ? (
              <Check size={14} className="text-green-500" />
            ) : (
              <Copy size={14} className="text-ide-muted" />
            )}
          </button>

          {/* Collapse toggle */}
          {collapsible && (
            <button
              onClick={() => setIsCollapsed(!isCollapsed)}
              className="p-1.5 rounded hover:bg-ide-bg transition-colors"
              title={isCollapsed ? 'Expand' : 'Collapse'}
            >
              {isCollapsed ? (
                <ChevronDown size={14} className="text-ide-muted" />
              ) : (
                <ChevronUp size={14} className="text-ide-muted" />
              )}
            </button>
          )}
        </div>
      </div>

      {/* Description */}
      {description && !isCollapsed && (
        <div className="px-3 py-2 bg-ide-bg border-b border-ide-border">
          <p className="text-xs text-ide-muted">{description}</p>
        </div>
      )}

      {/* Code */}
      {!isCollapsed && (
        <div className="overflow-auto max-h-[500px]">
          <SyntaxHighlighter
            language={language.toLowerCase()}
            style={highlightStyle}
            showLineNumbers={line_numbers}
            wrapLines={true}
            customStyle={{
              margin: 0,
              padding: '1rem',
              fontSize: '13px',
              backgroundColor: 'var(--bg-primary)',
              borderRadius: 0
            }}
            lineNumberStyle={{
              minWidth: '3em',
              paddingRight: '1em',
              color: 'var(--text-muted)',
              textAlign: 'right'
            }}
          >
            {code}
          </SyntaxHighlighter>
        </div>
      )}

      {/* Collapsed indicator */}
      {isCollapsed && (
        <div className="px-3 py-2 bg-ide-bg text-xs text-ide-muted">
          <Code size={12} className="inline mr-1" />
          {lineCount} lines hidden
        </div>
      )}
    </div>
  )
}
