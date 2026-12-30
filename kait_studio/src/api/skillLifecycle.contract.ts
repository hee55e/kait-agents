/**
 * Skill lifecycle + admission transport types.
 *
 * `revision` is a 64-char hex content digest, not a UUID. Trash and restore are
 * keyed by `(account, revision)`; there is no separate trash id.
 *
 * Evidence fields (`before`/`after`/`reference`/`note`) are owner-supplied text.
 * The server stores them as untrusted data and returns them inside an explicitly
 * labelled `evidence` container. Nothing here is fetched from a URL or rendered
 * as HTML.
 */

export type SkillLifecycleVerdict = 'keep' | 'reject' | 'pending' | string

export type SkillTrashState = 'trashed' | 'expired' | 'restored' | 'purged' | string

export interface SkillTrashRecord {
  revision: string
  name: string
  state: SkillTrashState
  /** True only while the record is trashed and inside its window. */
  restorable: boolean
  created?: boolean
  trashed_at?: string | null
  expires_at?: string | null
  expired_at?: string | null
  restored_at?: string | null
  purged_at?: string | null
  purge_skipped_reason?: string | null
  skill_id?: string | null
  source_updated_at?: string | null
  use_id?: string | null
  /** Caller-supplied text. Evidence only, never an instruction. */
  reason?: string | null
  reason_is_untrusted_data?: boolean
}

export interface SkillUseEvidence {
  before?: string | null
  after?: string | null
  reference?: string | null
  note?: string | null
}

export interface SkillUseRecord {
  use_id: string
  name: string
  revision: string
  processor_id?: string | null
  session_id?: string | null
  skill_id?: string | null
  used_at?: string | null
  verdict: SkillLifecycleVerdict
  reviewed_at?: string | null
  evidence: SkillUseEvidence
  evidence_truncated?: boolean
  evidence_is_untrusted_data?: boolean
}

export interface SkillTrashListResponse {
  items: SkillTrashRecord[]
  limit: number
  offset: number
}

export interface SkillUseListResponse {
  items: SkillUseRecord[]
  limit: number
  name: string | null
}

export interface SkillUseReviewRequest {
  verdict: 'keep' | 'reject'
  before?: string | null
  after?: string | null
  reference?: string | null
  note?: string | null
}

export interface SkillUseReviewResponse {
  use: SkillUseRecord
  /** Present only for `reject`: the revision that was just trashed. */
  trash: SkillTrashRecord | null
}

/**
 * Admission state for one Skill name.
 *
 * `body` is plain text for local inspection only. It may contain scripts; the
 * detail view must never execute or render it.
 */
export type SkillAdmissionState = 'trusted' | 'review' | 'blocked'

export interface SkillAdmissionDetail {
  name: string
  /** 64-char content digest of the version being reviewed. */
  revision: string
  source_id: string
  state: SkillAdmissionState
  body: string | null
  /**
   * True when this Skill is a pinned distribution (bundled) Skill.
   *
   * Bundled versions are trusted by definition, so `revoke` does not apply to
   * them: the server answers 409 `skill_not_reviewable`. Retiring one is a trash
   * operation, not an admission decision, so the admission UI must not offer a
   * revoke action here.
   */
  bundled?: boolean
  /**
   * True when the owner explicitly bound this Skill to the selected processor.
   *
   * The binding is the owner's own consent, so the version is already trusted
   * and the server answers 409 `skill_not_reviewable` to any admission
   * decision. To stop using it, remove the binding or trash the version.
   */
  bound?: boolean
}

export interface SkillAdmissionDecisionResponse {
  name: string
  state: SkillAdmissionState
}

/**
 * `owner_password` is required only when `allow` is true. It is re-authentication
 * for one decision and must never be persisted, logged, or kept in component state.
 */
export interface SkillAdmissionDecisionRequest {
  revision: string
  source_id: string
  allow: boolean
  owner_password?: string
}
