export function getWordRangeAtOffset(text: string, offset: number): { from: number; to: number } {
  if (offset < 0 || offset > text.length) return { from: offset, to: offset }
  let from = offset
  while (from > 0 && /\w/.test(text[from - 1])) from--
  let to = offset
  while (to < text.length && /\w/.test(text[to])) to++
  return { from, to }
}

export function getLineRangeAtOffset(text: string, offset: number): { from: number; to: number } {
  if (offset < 0 || offset > text.length) return { from: offset, to: offset }
  let from = offset
  while (from > 0 && text[from - 1] !== '\n') from--
  let to = offset
  while (to < text.length && text[to] !== '\n') to++
  return { from, to }
}
