import {
  parseNativePolicyConfigValue,
  type NativePolicyConfigContract,
  type NativePolicyConfigSpec,
} from './nativePolicyConfigContract'
import { findConnectorEnvVariable, listConnectorEnvVariables } from './userEnvStore'

export async function loadNativePolicyConfigFromConnectorEnv(
  spec: NativePolicyConfigSpec,
): Promise<NativePolicyConfigContract> {
  const variables = await listConnectorEnvVariables()
  const configVar = findConnectorEnvVariable(variables, spec.envKey)
  const configValue = configVar?.value || configVar?.value_masked
  return parseNativePolicyConfigValue(spec, configValue)
}
