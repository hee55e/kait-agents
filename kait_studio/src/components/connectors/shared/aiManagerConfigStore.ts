import {
  AI_MANAGER_CONFIG_ENV_KEY,
  parseAIManagerConfigValue,
  type AIManagerConfigContract,
} from './aiManagerConfigContract'
import { findConnectorEnvVariable, listConnectorEnvVariables } from './userEnvStore'

export async function loadAIManagerConfigFromConnectorEnv(): Promise<AIManagerConfigContract> {
  const variables = await listConnectorEnvVariables()
  const configVar = findConnectorEnvVariable(variables, AI_MANAGER_CONFIG_ENV_KEY)
  const configValue = configVar?.value || configVar?.value_masked
  return parseAIManagerConfigValue(configValue)
}
