// Mirrors kait_os_main/services/system/config_provider/runtime/shell.py
// (normalize_shell_command_rule_pattern / parse_shell_command_rules). The
// backend stays the authority: it rejects malformed rules and fails the shell
// policy closed, so this editor must never save a pattern the backend refuses.

export type ShellCommandRuleEffect = 'allow' | 'ask' | 'deny'

export interface ShellCommandRule {
  pattern: string
  effect: ShellCommandRuleEffect
}

export type ShellCommandRulePatternError = 'empty' | 'wildcard'

export type ShellCommandRulePatternResult =
  | { ok: true; pattern: string }
  | { ok: false; error: ShellCommandRulePatternError }

export const SHELL_COMMAND_RULE_EFFECTS: readonly ShellCommandRuleEffect[] = ['deny', 'ask', 'allow']
export const MAX_SHELL_COMMAND_RULES = 200

const PREFIX_SUFFIX = ':*'
const CLAUDE_CODE_WRAPPER_PREFIX = 'bash('

function collapseWhitespace(value: string): string {
  return value.split(/\s+/).filter(Boolean).join(' ')
}

export function normalizeShellCommandRulePattern(raw: string): ShellCommandRulePatternResult {
  let pattern = collapseWhitespace(raw)
  if (pattern.toLowerCase().startsWith(CLAUDE_CODE_WRAPPER_PREFIX) && pattern.endsWith(')')) {
    pattern = collapseWhitespace(pattern.slice(CLAUDE_CODE_WRAPPER_PREFIX.length, -1))
  }
  const isPrefix = pattern.endsWith(PREFIX_SUFFIX)
  const body = isPrefix ? pattern.slice(0, -PREFIX_SUFFIX.length).trimEnd() : pattern
  if (!body) return { ok: false, error: 'empty' }
  if (body.includes('*')) return { ok: false, error: 'wildcard' }
  return { ok: true, pattern: isPrefix ? `${body}${PREFIX_SUFFIX}` : body }
}

function isEffect(value: unknown): value is ShellCommandRuleEffect {
  return value === 'allow' || value === 'ask' || value === 'deny'
}

function pushRule(rules: ShellCommandRule[], rawPattern: unknown, rawEffect: unknown): void {
  const effect = typeof rawEffect === 'string' ? rawEffect.trim().toLowerCase() : rawEffect
  if (typeof rawPattern !== 'string' || !isEffect(effect)) return
  const normalized = normalizeShellCommandRulePattern(rawPattern)
  if (!normalized.ok) return
  if (rules.some((rule) => rule.pattern === normalized.pattern && rule.effect === effect)) return
  rules.push({ pattern: normalized.pattern, effect })
}

/**
 * Read stored `command_rules` (list form or Claude Code allow/ask/deny form).
 * Entries the backend would reject are dropped here; saving then writes the
 * cleaned list, which is what repairs a config the backend currently refuses.
 */
export function parseShellCommandRules(value: unknown): ShellCommandRule[] {
  const rules: ShellCommandRule[] = []
  if (Array.isArray(value)) {
    for (const item of value) {
      if (item && typeof item === 'object' && !Array.isArray(item)) {
        const record = item as Record<string, unknown>
        pushRule(rules, record.pattern, record.effect)
      }
    }
  } else if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>
    for (const effect of SHELL_COMMAND_RULE_EFFECTS) {
      const patterns = record[effect]
      if (Array.isArray(patterns)) {
        for (const pattern of patterns) pushRule(rules, pattern, effect)
      }
    }
  }
  return rules.slice(0, MAX_SHELL_COMMAND_RULES)
}

/** Change one rule's effect; a change that duplicates another rule collapses into it. */
export function withShellCommandRuleEffect(
  rules: readonly ShellCommandRule[],
  index: number,
  effect: ShellCommandRuleEffect
): ShellCommandRule[] {
  const target = rules[index]
  if (!target) return [...rules]
  const duplicate = rules.some((rule, ruleIndex) => ruleIndex !== index && rule.pattern === target.pattern && rule.effect === effect)
  if (duplicate) return rules.filter((_, ruleIndex) => ruleIndex !== index)
  return rules.map((rule, ruleIndex) => (ruleIndex === index ? { ...rule, effect } : rule))
}

export function serializeShellCommandRules(rules: readonly ShellCommandRule[]): ShellCommandRule[] {
  return rules.map((rule) => ({ pattern: rule.pattern, effect: rule.effect }))
}
