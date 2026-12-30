export const REHYPE_WHITELIST_SCHEMA = {
  tagNames: [
    'a',
    'b',
    'br',
    'code',
    'details',
    'em',
    'i',
    'img',
    'kbd',
    'kait-citation-strip',
    'pre',
    'strong',
    'summary',
    'table',
    'tbody',
    'td',
    'th',
    'thead',
    'tr',
    'u',
  ] as const,
  attributes: {
    a: ['href', 'target', 'title', 'rel'],
    img: ['src', 'alt', 'title', 'width', 'height'],
    'kait-citation-strip': ['dataUrls', 'data-urls'],
    details: ['open'],
    code: ['class'],
    th: ['align', 'colspan', 'rowspan'],
    td: ['align', 'colspan', 'rowspan'],
  } as const,
  protocols: {
    href: ['http', 'https', 'mailto', 'tel'],
    src: ['http', 'https', 'data'],
  } as const,
} as const

export type AllowedTagName = (typeof REHYPE_WHITELIST_SCHEMA.tagNames)[number]

export function buildRehypeSanitizeSchema(defaultSchema: any): any {
  const baseSchema = defaultSchema || {}
  const tagNames = new Set<string>([
    ...(Array.isArray(baseSchema.tagNames) ? baseSchema.tagNames : []),
    ...REHYPE_WHITELIST_SCHEMA.tagNames,
    'sub',
    'sup',
    'dl',
    'dt',
    'dd',
    'section',
    'input',
    'kait-citation-strip',
    'kait-image-carousel',
  ])

  const toAttrList = (value: any): any[] => (Array.isArray(value) ? [...value] : [])
  const attributes = {
    ...(baseSchema.attributes || {}),
    a: Array.from(new Set([...toAttrList(baseSchema.attributes?.a), 'href', 'title', 'target', 'rel'])),
    img: Array.from(new Set([...toAttrList(baseSchema.attributes?.img), 'src', 'alt', 'title', 'width', 'height'])),
    code: [
      ...toAttrList(baseSchema.attributes?.code),
      ['className', /^language-./],
      ['className', 'math-inline'],
      ['className', 'math-display'],
    ],
    span: [
      ...toAttrList(baseSchema.attributes?.span),
      ['className', /^katex/],
      ['className', /^katex-html/],
      ['className', /^katex-mathml/],
    ],
    div: [
      ...toAttrList(baseSchema.attributes?.div),
      ['className', /^katex/],
      ['className', /^markdown-alert/],
    ],
    p: [
      ...toAttrList(baseSchema.attributes?.p),
      ['className', /^markdown-alert/],
    ],
    section: [
      ...toAttrList(baseSchema.attributes?.section),
      ['className', /^footnotes/],
      'dataFootnotes',
    ],
    input: Array.from(new Set([...toAttrList(baseSchema.attributes?.input), 'type', 'checked', 'disabled'])),
    'kait-citation-strip': ['dataUrls', 'data-urls'],
    'kait-image-carousel': ['dataUrls', 'data-urls'],
  }

  return {
    ...baseSchema,
    tagNames: Array.from(tagNames),
    attributes,
    protocols: {
      ...(baseSchema.protocols || {}),
      href: ['http', 'https', 'mailto', 'tel', 'data'],
      src: ['http', 'https', 'data'],
    },
    clobberPrefix: 'kait-user-content-',
  }
}
