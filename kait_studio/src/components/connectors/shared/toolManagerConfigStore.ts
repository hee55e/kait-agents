import { findConnectorEnvVariable, listConnectorEnvVariables } from './userEnvStore'
import {
  TOOL_MANAGER_CONFIG_ENV_KEY,
  parseToolManagerConfigValue,
  type ToolManagerConfigContract,
} from './toolManagerConfigContract'

export async function loadToolManagerConfigFromConnectorEnv(): Promise<ToolManagerConfigContract> {
  const variables = await listConnectorEnvVariables()
  const configVar = findConnectorEnvVariable(variables, TOOL_MANAGER_CONFIG_ENV_KEY)
  return parseToolManagerConfigValue(configVar?.value)
}
