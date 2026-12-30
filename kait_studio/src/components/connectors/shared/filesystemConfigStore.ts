import {
  FILESYSTEM_ALLOWED_DIRECTORIES_ENV_KEY,
  FILESYSTEM_CONFIG_ENV_KEY,
  resolveFilesystemConfigFromEnvValues,
  type FilesystemConfigContract,
} from './filesystemConfigContract'
import { findConnectorEnvVariable, listConnectorEnvVariables } from './userEnvStore'

export async function loadFilesystemConfigFromConnectorEnv(): Promise<FilesystemConfigContract> {
  const variables = await listConnectorEnvVariables()
  const configVar = findConnectorEnvVariable(variables, FILESYSTEM_CONFIG_ENV_KEY)
  const legacyVar = findConnectorEnvVariable(variables, FILESYSTEM_ALLOWED_DIRECTORIES_ENV_KEY)
  const configValue = configVar?.value || configVar?.value_masked
  const legacyValue = legacyVar?.value || legacyVar?.value_masked

  return resolveFilesystemConfigFromEnvValues(configValue, legacyValue)
}
