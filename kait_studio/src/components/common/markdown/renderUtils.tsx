import React, { type MouseEvent, type ReactNode } from 'react'
import type { Root, RootContent } from 'hast'

import { nextMarkdownHeadingId } from './markdownLinkSyntax'

import { resolveMediaSourceLabelType, resolveVideoAssetUrlCandidate } from './urlUtils'
import { classifyUrl } from './urlUtils'
import { resolveMarkdownFileReference, toMarkdownFileReferenceTransportHref } from './fileReferences'

export function flattenReactNodeText(node: ReactNode): string {
  if (node == null || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map((item) => flattenReactNodeText(item)).join('')
  if (React.isValidElement(node)) {
    const props = node.props as { children?: ReactNode }
    return flattenReactNodeText(props.children)
  }
  return ''
}

// Keep matching punctuation and the image reference in one shrinkable run.
// Inline-flex controls otherwise allow a line break after an opening bracket.
export function keepImageReferencePunctuationTogether(children: ReactNode): ReactNode[] {
  const nodes = React.Children.toArray(children)
  const result: ReactNode[] = []

  for (let index = 0; index < nodes.length; index++) {
    const child = nodes[index]
    const previous = result[result.length - 1]
    const next = nodes[index + 1]
    if (React.isValidElement(child) && typeof previous === 'string' && typeof next === 'string') {
      const props = child.props as { href?: string; url?: string; type?: string }
      const destination = props.href ?? (props.type === 'image' ? props.url : undefined)
      const opening = previous.match(/([（(])[ \t]*$/)
      const closing = next.match(/^[ \t]*([）)])/)
      if (destination && classifyUrl(destination).type === 'image' && opening && closing
        && (opening[1] === '(' ? closing[1] === ')' : closing[1] === '）')) {
        result[result.length - 1] = previous.slice(0, previous.length - opening[0].length)
        result.push(
          <span
            key={`image-reference-group-${index}`}
            data-markdown-media-reference-group="true"
            className="inline-flex max-w-full items-center align-middle whitespace-nowrap"
          >
            {opening[0]}{child}{closing[0]}
          </span>,
        )
        nodes[index + 1] = next.slice(closing[0].length)
        continue
      }
    }
    result.push(child)
  }
  return result
}

export function shouldRenderMarkdownLinkAsEmbeddedMedia(
  linkText: string | null | undefined,
  mediaType: 'image' | 'video' | 'audio',
  url?: string
): boolean {
  if (mediaType === 'video' && url && resolveVideoAssetUrlCandidate(url)?.startsWith('/')) return true
  return resolveMediaSourceLabelType(linkText) === mediaType
}

const SAFE_MARKDOWN_URL_PROTOCOL = /^(https?|mailto|tel)$/i

export function toMarkdownCodeText(children: ReactNode): string {
  return flattenReactNodeText(children).replace(/\n$/, '')
}

export function extractCodeBlockProps(children: ReactNode): { className: string; raw: string } | null {
  const childNodes = React.Children.toArray(children)
  const codeChild = childNodes.find((child) => React.isValidElement(child))
  if (!codeChild || !React.isValidElement(codeChild)) return null

  const codeProps = codeChild.props as { children?: ReactNode; className?: string }
  return {
    className: String(codeProps.className || ''),
    raw: toMarkdownCodeText(codeProps.children),
  }
}

export function shouldRenderStandaloneDocumentCard(linkText: string | null, url: string): boolean {
  if (!linkText) return true

  const normalizedText = linkText.trim()
  if (!normalizedText) return true
  if (normalizedText === url) return true

  const fileName = decodeURIComponent(url.split('#')[0].split('?')[0].split('/').pop() || '')
  return Boolean(fileName) && normalizedText.toLowerCase() === fileName.toLowerCase()
}

export function transformMarkdownUrl(
  value: string,
  key?: string
): string {
  const trimmed = String(value || '').trim()
  if (!trimmed) return ''

  const fileReference = resolveMarkdownFileReference(trimmed, {
    syntax: key === 'href' || !key ? 'markdown-destination' : 'literal',
  })
  if (fileReference) {
    if (key === 'href' || !key) {
      return fileReference.action === 'reveal'
        ? toMarkdownFileReferenceTransportHref(fileReference)
        : fileReference.href
    }

    if (key === 'src') {
      const classifiedFile = classifyUrl(fileReference.href)
      return classifiedFile.type === 'image' || classifiedFile.type === 'video' || classifiedFile.type === 'audio'
        ? fileReference.href
        : ''
    }

    return ''
  }

  const colon = trimmed.indexOf(':')
  const questionMark = trimmed.indexOf('?')
  const numberSign = trimmed.indexOf('#')
  const slash = trimmed.indexOf('/')

  if (
    colon === -1 ||
    (slash !== -1 && colon > slash) ||
    (questionMark !== -1 && colon > questionMark) ||
    (numberSign !== -1 && colon > numberSign)
  ) {
    return trimmed
  }

  const protocol = trimmed.slice(0, colon)
  if (SAFE_MARKDOWN_URL_PROTOCOL.test(protocol)) {
    return trimmed
  }

  const classified = classifyUrl(trimmed)

  if (protocol.toLowerCase() === 'file') {
    if (key === 'src') {
      return classified.type === 'image' || classified.type === 'video' || classified.type === 'audio'
        ? trimmed
        : ''
    }

    if (key === 'href') {
      return classified.type === 'image'
        || classified.type === 'video'
        || classified.type === 'audio'
        || classified.type === 'pdf'
        || classified.type === 'document'
        ? trimmed
        : ''
    }

    return ''
  }

  if (protocol.toLowerCase() !== 'data') {
    return ''
  }

  if (key === 'src') {
    return classified.type === 'image' || classified.type === 'video' || classified.type === 'audio'
      ? trimmed
      : ''
  }

  if (key === 'href') {
    return classified.type === 'image'
      || classified.type === 'video'
      || classified.type === 'audio'
      || classified.type === 'pdf'
      ? trimmed
      : ''
  }

  return ''
}

/** Run after sanitization; heading IDs contain text only, never authored HTML. */
export function rehypeMarkdownHeadingIds() {
  return (tree: Root): void => {
    const seen = new Set<string>()
    const text = (node: Root | RootContent): string => {
      if (node.type === 'text') return node.value
      if (node.type === 'element' && node.tagName === 'img') return String(node.properties.alt || '')
      return 'children' in node ? node.children.map(text).join('') : ''
    }
    const visit = (node: Root | RootContent): void => {
      if (node.type === 'element' && /^h[1-6]$/.test(node.tagName)) {
        const id = nextMarkdownHeadingId(text(node), seen)
        if (!node.properties.id) node.properties.id = `kait-user-content-${id}`
      }
      if ('children' in node) node.children.forEach(visit)
    }
    visit(tree)
  }
}

/** Resolve fragments in this rendered document, not another chat message/app route. */
export function handleMarkdownFragmentClick(event: MouseEvent<HTMLDivElement>): void {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
  const anchor = event.target instanceof Element ? event.target.closest('a[href]') : null
  const href = anchor?.getAttribute('href') || ''
  if (!href.startsWith('#') || /^#(?:kait-reveal|wiki|tag):/.test(href)) return
  let fragment: string
  try { fragment = decodeURIComponent(href.slice(1)) } catch { return }
  if (!fragment) return
  const target = Array.from(event.currentTarget.querySelectorAll<HTMLElement>('[id], a[name]')).find(
    (element) => element.id === fragment || element.id === `kait-user-content-${fragment}` || element.getAttribute('name') === fragment
  )
  if (!target) return
  event.preventDefault()
  target.scrollIntoView({ block: 'start' })
}
