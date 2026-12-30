import { Component, type ComponentProps, type ErrorInfo, type ReactNode } from 'react'
import Editor, { DiffEditor, type DiffOnMount, type OnMount } from '@monaco-editor/react'
import type { editor } from 'monaco-editor'

type FileRendererEditorSurfaceProps = {
  kind: 'editor'
  height: string
  language: string
  defaultValue?: string
  value?: string
  path?: string
  keepCurrentModel?: boolean
  beforeMount: NonNullable<ComponentProps<typeof Editor>['beforeMount']>
  onMount: OnMount
  theme: string
  options: editor.IStandaloneEditorConstructionOptions
  children?: ReactNode
}

type FileRendererDiffSurfaceProps = {
  kind: 'diff'
  height: string
  language: string
  original?: string
  modified?: string
  originalModelPath?: string
  modifiedModelPath?: string
  keepCurrentOriginalModel?: boolean
  keepCurrentModifiedModel?: boolean
  beforeMount: NonNullable<ComponentProps<typeof DiffEditor>['beforeMount']>
  onMount: DiffOnMount
  theme: string
  options: editor.IDiffEditorConstructionOptions
  children?: ReactNode
}

export type FileRendererMonacoSurfaceProps =
  | FileRendererEditorSurfaceProps
  | FileRendererDiffSurfaceProps

type MonacoSurfaceErrorBoundaryProps = {
  children: ReactNode
  label: string
  resetKey: string
}

type MonacoSurfaceErrorBoundaryState = {
  hasError: boolean
  message: string | null
}

class MonacoSurfaceErrorBoundary extends Component<
  MonacoSurfaceErrorBoundaryProps,
  MonacoSurfaceErrorBoundaryState
> {
  state: MonacoSurfaceErrorBoundaryState = {
    hasError: false,
    message: null,
  }

  static getDerivedStateFromError(error: unknown): MonacoSurfaceErrorBoundaryState {
    return {
      hasError: true,
      message: error instanceof Error ? error.message : String(error),
    }
  }

  componentDidUpdate(prevProps: MonacoSurfaceErrorBoundaryProps): void {
    if (prevProps.resetKey !== this.props.resetKey && this.state.hasError) {
      this.setState({ hasError: false, message: null })
    }
  }

  componentDidCatch(error: unknown, info: ErrorInfo): void {
    console.error('[FileRendererMonacoSurface] Monaco surface render failed', {
      label: this.props.label,
      error,
      info,
    })
  }

  render() {
    if (!this.state.hasError) {
      return this.props.children
    }

    return (
      <div className="flex h-full w-full flex-col items-center justify-center gap-2 bg-ide-bg px-4 text-center text-ide-muted">
        <div className="text-sm font-medium text-amber-300">Editor surface recovered</div>
        <div className="max-w-xl text-xs leading-5">
          Monaco failed inside this panel and was isolated so the rest of Studio does not remount.
        </div>
        {this.state.message ? (
          <code className="max-w-xl truncate rounded border border-ide-border px-2 py-1 text-[11px] text-red-300">
            {this.state.message}
          </code>
        ) : null}
      </div>
    )
  }
}

export default function FileRendererMonacoSurface(props: FileRendererMonacoSurfaceProps) {
  if (props.kind === 'diff') {
    const resetKey = [
      props.kind,
      props.originalModelPath,
      props.modifiedModelPath,
      props.language,
      props.theme,
    ].join('\u001f')

    return (
      <MonacoSurfaceErrorBoundary label="diff" resetKey={resetKey}>
        {props.children || (
          <DiffEditor
            height={props.height}
            language={props.language}
            original={props.original}
            modified={props.modified}
            originalModelPath={props.originalModelPath}
            modifiedModelPath={props.modifiedModelPath}
            keepCurrentOriginalModel={props.keepCurrentOriginalModel}
            keepCurrentModifiedModel={props.keepCurrentModifiedModel}
            beforeMount={props.beforeMount}
            onMount={props.onMount}
            theme={props.theme}
            options={props.options}
          />
        )}
      </MonacoSurfaceErrorBoundary>
    )
  }

  const resetKey = [
    props.kind,
    props.path,
    props.language,
    props.theme,
  ].join('\u001f')

  return (
    <MonacoSurfaceErrorBoundary label="editor" resetKey={resetKey}>
      {props.children || (
        <Editor
          height={props.height}
          language={props.language}
          defaultValue={props.defaultValue}
          value={props.value}
          path={props.path}
          keepCurrentModel={props.keepCurrentModel}
          beforeMount={props.beforeMount}
          onMount={props.onMount}
          theme={props.theme}
          options={props.options}
        />
      )}
    </MonacoSurfaceErrorBoundary>
  )
}
