import { USER_ENV_CATEGORY, normalizeUserEnvCategory } from './userEnv.contract'

interface EnvCategoryKeyLike {
  key: string
  category?: string | null
}

const CONNECTOR_FAMILY_RULES: Array<{ token: string; label: string }> = [
  { token: 'SLACK', label: 'Slack' },
  { token: 'DISCORD', label: 'Discord' },
  { token: 'NOTION', label: 'Notion' },
  { token: 'GITLAB', label: 'GitLab' },
  { token: 'HUBSPOT', label: 'HubSpot' },
  { token: 'PORTONE', label: 'PortOne' },
  { token: 'TELEGRAM', label: 'Telegram' },
  { token: 'GOOGLE_DRIVE', label: 'Google Drive' },
  { token: 'GITHUB', label: 'GitHub' },
  { token: 'JIRA', label: 'Jira' },
  { token: 'LINEAR', label: 'Linear' },
  { token: 'SHOPIFY', label: 'Shopify' },
  { token: 'CONTENTFUL', label: 'Contentful' },
  { token: 'TWILIO', label: 'Twilio' },
  { token: 'SENDGRID', label: 'SendGrid' },
]

export function inferConnectorFamilyFromEnvKey(key: string): string | null {
  const upper = key.toUpperCase()
  const matched = CONNECTOR_FAMILY_RULES.find((rule) => upper.includes(rule.token))
  return matched?.label || null
}

export function isConnectorUserEnvVariable(variable: EnvCategoryKeyLike): boolean {
  const normalizedCategory = normalizeUserEnvCategory(variable.category)
  if (normalizedCategory === USER_ENV_CATEGORY.CONNECTORS) return true
  return inferConnectorFamilyFromEnvKey(variable.key) !== null
}
