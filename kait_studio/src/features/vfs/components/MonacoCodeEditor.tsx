import Editor from '@monaco-editor/react'
import type { ComponentProps } from 'react'

export default function MonacoCodeEditor(props: ComponentProps<typeof Editor>) {
  return <Editor {...props} />
}
