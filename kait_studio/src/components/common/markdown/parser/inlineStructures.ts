export const INLINE_CODE_AT_START_PATTERN = /^`([^`\n]+)`/
export const INLINE_PAREN_MATH_AT_START_PATTERN = /^\\\(([\s\S]+?)\\\)/
export const INLINE_DOLLAR_MATH_AT_START_PATTERN = /^\$((?:\\\$|[^$\n])+?)\$/
export const INLINE_BOLD_AT_START_PATTERN = /^\*\*([^*]+)\*\*/
export const INLINE_ITALIC_AT_START_PATTERN = /^\*([^*]+)\*/
export const INLINE_STRIKE_AT_START_PATTERN = /^~~([^~]+)~~/
export const BARE_URL_AT_START_PATTERN = /^(https?:\/\/[^\s<>"{}|\\^`]+)/
