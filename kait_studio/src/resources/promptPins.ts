import apiClient from '../api/client'
import { createPromptPinsApi } from '../api/promptPinsApi'
import { createPromptPinsResource } from './promptPinsResource'

export const promptPinsApi = createPromptPinsApi(apiClient.client)
export const promptPinsResource = createPromptPinsResource(promptPinsApi)
