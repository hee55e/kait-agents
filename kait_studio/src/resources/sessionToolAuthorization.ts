import apiClient from '../api/client'
import { createSessionToolAuthorizationApi } from '../api/sessionToolAuthorizationApi'
import { createSessionToolAuthorizationResource } from './sessionToolAuthorizationResource'

export const sessionToolAuthorizationApi = createSessionToolAuthorizationApi(apiClient.client)
export const sessionToolAuthorizationResource = createSessionToolAuthorizationResource(sessionToolAuthorizationApi)
