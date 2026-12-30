import React from 'react'
import ReactDOM from 'react-dom/client'

import { applyRootAppearance } from '../bootstrap/applyRootAppearance'
import type { SessionToolAuthorizationDocument } from '../api/sessionToolAuthorization.contract'
import { sessionToolAuthorizationResource } from '../resources/sessionToolAuthorization'
import '../index.css'

import '../styles/workspace-components.css'
import VisualLabApp from './VisualLabApp'
import { getVisualLabFixture, parseVisualLabFixtureId } from './fixtureRegistry'

function installToolPolicyFixtureResource() {
  let document: SessionToolAuthorizationDocument = {
    schema: 'kait.session-tool-authorization.v1' as const,
    schema_version: 1 as const,
    revision: 2,
    rules: [],
    digest: 'visual-lab-session-policy-2',
    updated_at: null,
    updated_by_user_id: null,
  }
  sessionToolAuthorizationResource.load = async () => document
  sessionToolAuthorizationResource.update = async (_sessionId, request) => {
    document = {
      ...document,
      revision: document.revision + 1,
      rules: request.rules,
      digest: `visual-lab-session-policy-${document.revision + 1}`,
    }
    return document
  }
  sessionToolAuthorizationResource.resolveEffective = async (_sessionId, request) => {
    const sessionRule = document.rules.find((rule) => (
      rule.tool_name === request.tool_name && (rule.action || '') === (request.action || '')
    )) || null
    return {
      effect: sessionRule?.effect || 'ask',
      matched_scope: sessionRule ? (request.action ? 'tool+action' : 'tool') : 'baseline',
      rule: sessionRule,
      policy_source: sessionRule ? 'session_override' : 'user_policy',
      user_policy_revision: 7,
      user_policy_digest: 'visual-lab-user-policy-7',
      session_policy_revision: document.revision,
      session_policy_digest: document.digest,
      session_matched_scope: sessionRule ? (request.action ? 'tool+action' : 'tool') : null,
      session_rule: sessionRule,
    }
  }
  sessionToolAuthorizationResource.invalidate = () => undefined
  sessionToolAuthorizationResource.peek = () => document
}

const rootElement = document.getElementById('root')

if (!rootElement) {
  document.documentElement.setAttribute('data-kait-qa-state', 'error')
  throw new Error('Visual Lab root element is missing')
}

try {
  const fixtureId = parseVisualLabFixtureId(window.location.search)
  const fixture = getVisualLabFixture(fixtureId)
  if (fixture.kind === 'tool-policy') installToolPolicyFixtureResource()
  applyRootAppearance(document.documentElement, fixture.appearance)
  document.documentElement.setAttribute('data-kait-qa-state', 'loading')
  rootElement.setAttribute('data-kait-qa-state', 'loading')

  ReactDOM.createRoot(rootElement).render(
    <React.StrictMode>
      <VisualLabApp fixture={fixture} />
    </React.StrictMode>,
  )
} catch (error) {
  document.documentElement.setAttribute('data-kait-qa-state', 'error')
  rootElement.setAttribute('data-kait-qa-state', 'error')
  rootElement.textContent = error instanceof Error ? error.message : 'Visual Lab failed to start'
  throw error
}
