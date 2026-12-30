import type { ReactNode } from 'react'

export interface ParseResult {
  elements: ReactNode[] | null
  urls: string[]
}

export interface MarkdownTableCellDescriptor {
  endColumn: number
  raw: string
  startColumn: number
  text: string
  textEndColumn: number
  textStartColumn: number
}

export interface TableParseResult {
  headers: string[]
  alignments: ('left' | 'center' | 'right')[]
  rows: string[][]
  endIndex: number
  columnCount: number
  headerCells: MarkdownTableCellDescriptor[]
  rowCells: MarkdownTableCellDescriptor[][]
  separatorCells: MarkdownTableCellDescriptor[]
  sourceStartIndex: number
}

export interface ParsedListItem {
  content: string
  checked: boolean | null
  children: ParsedListBlock[]
}

export interface ParsedListBlock {
  indent: number
  isOrdered: boolean
  startNumber: number
  items: ParsedListItem[]
}

export interface ParsedDefinitionListEntryRaw {
  term: string
  definitions: string[]
}
