import { useEffect, useId, useMemo, useState } from 'react'

import apiClient from '../../../../api/client'
import { useTranslation } from '../../../../locales'
import type { BoardAggregate, BoardMutationOutcome, BoardPatchOperation } from './boardTypes'
import {
  listReviewImages, MEMO_LIMIT, readReview, resolveReviewImage, reviewOperation, samePin, type ReviewImage,
} from './visualReviewModel'

const en = {
  title: 'Visual review', reference: 'Reference', current: 'Current version', approved: 'Last approved',
  setup: 'Choose a fixed reference and a different current image from this Board’s attachments.',
  hint: 'Link registered image assets in the editorial canvas to make them available here.',
  choose: 'Choose an image', start: 'Start visual review', memo: 'Next-check memo', save: 'Save memo',
  approve: 'Approve this version', follow: 'Follow-up image', select: 'Set as current',
  none: 'Not approved yet', unavailable: 'Image unavailable or changed', loading: 'Loading image…',
  badReview: 'The review frame is invalid or the Board is incomplete. Reload the Board or check its frames.',
  staleMemo: 'The review changed while you were editing. Your memo was not applied.', reset: 'Discard draft and load saved memo',
  readOnly: 'This Board is read-only.', approvalBasis: 'Reviewed at Board',
}
const ko: typeof en = {
  title: '시각 검수', reference: '기준 레퍼런스', current: '현재 시안', approved: '마지막 승인본',
  setup: '이 보드의 첨부에서 고정할 기준과 검수할 시안을 각각 선택하세요.',
  hint: '편집 캔버스에서 등록된 이미지 에셋을 첨부하면 여기서 선택할 수 있습니다.',
  choose: '이미지 선택', start: '시각 검수 시작', memo: '다음 검수 메모', save: '메모 저장',
  approve: '이 버전 승인', follow: '후속 시안', select: '현재 시안으로 지정',
  none: '아직 승인된 시안이 없습니다', unavailable: '이미지를 불러올 수 없거나 첨부가 변경되었습니다', loading: '이미지 불러오는 중…',
  badReview: '검수 프레임이 올바르지 않거나 보드 데이터가 불완전합니다. 보드를 다시 열거나 프레임을 확인하세요.',
  staleMemo: '작성 중 검수가 변경되어 메모를 적용하지 않았습니다.', reset: '초안을 버리고 저장된 메모 불러오기',
  readOnly: '읽기 전용 보드입니다.', approvalBasis: '검수한 보드 리비전',
}

export function useVisualReviewCopy() {
  const { locale } = useTranslation()
  return locale === 'ko' ? ko : en
}

// Board attachments are locators, not authorization. Only request the bytes of IDs returned
// by the current user's scoped image catalog; the legacy byte endpoint itself is not scoped.
function useVisibleImageIds(enabled: boolean, revision: number) {
  const [result, setResult] = useState<{ revision: number; ids: Set<string> } | null>(null)
  useEffect(() => {
    if (!enabled) return
    const abort = new AbortController()
    void apiClient.get<{ assets: Array<{ id: string }> }>('/image-search/assets', { signal: abort.signal })
      .then(({ data }) => {
        if (!abort.signal.aborted) setResult({ revision, ids: new Set(data.assets.map((asset) => asset.id)) })
      })
      .catch(() => { if (!abort.signal.aborted) setResult({ revision, ids: new Set() }) })
    return () => abort.abort()
  }, [enabled, revision])
  return result?.revision === revision ? result.ids : null
}

function usePreview(image: ReviewImage | null, ids: Set<string> | null) {
  const assetId = image?.pin.assetId
  const mediaType = image?.pin.mediaType
  const allowed = !!assetId && ids?.has(assetId) === true
  const [result, setResult] = useState<{ key: string; url: string | null } | null>(null)
  const key = allowed ? `${assetId}/${mediaType}` : null
  useEffect(() => {
    if (!key) return
    const abort = new AbortController()
    let url: string | undefined
    void apiClient.get<Blob>(`/image-search/assets/${assetId}`, { responseType: 'blob', signal: abort.signal })
      .then(({ data }) => {
        if (abort.signal.aborted) return
        if (data.type.toLowerCase() !== mediaType || !data.size) throw new Error('Invalid review image response')
        url = URL.createObjectURL(data)
        setResult({ key, url })
      })
      .catch(() => { if (!abort.signal.aborted) setResult({ key, url: null }) })
    return () => {
      abort.abort()
      if (url) URL.revokeObjectURL(url)
      setResult((previous) => previous?.key === key ? null : previous)
    }
  }, [key, assetId, mediaType])
  if (!image || (ids && !allowed)) return { url: null, loading: false }
  if (!key || result?.key !== key) return { url: null, loading: true }
  return { url: result.url, loading: false }
}

type Props = {
  board: BoardAggregate
  readonly: boolean
  busy: boolean
  onPatch: (operation: BoardPatchOperation, message: string, basisRevision: number) => Promise<BoardMutationOutcome>
}

type Slot = 'reference' | 'current' | 'approved'

// Never reinterpret an existing selection if an attachment ID is relinked concurrently.
function pickerValue(image: ReviewImage): string { return JSON.stringify(image.pin) }

export default function BoardVisualReview({ board, readonly, busy, onPatch }: Props) {
  const copy = useVisualReviewCopy()
  const labelId = useId()
  const state = useMemo(() => readReview(board), [board])
  const images = useMemo(() => listReviewImages(board), [board])
  const visible = useVisibleImageIds(state.kind !== 'invalid' && images.length > 0, board.current_revision)
  const [slot, setSlot] = useState<Slot>('current')
  const [referenceId, setReferenceId] = useState('')
  const [candidateId, setCandidateId] = useState('')
  const [draft, setDraft] = useState<{ frameId: string; revision: number; text: string } | null>(null)
  const [decodedCurrent, setDecodedCurrent] = useState<string | null>(null)
  const [brokenUrls, setBrokenUrls] = useState<Partial<Record<Slot, string>>>({})
  const review = state.kind === 'ready' ? state.review : null
  const reference = resolveReviewImage(images, review?.reference ?? null)
  const current = resolveReviewImage(images, review?.current ?? null)
  const approved = resolveReviewImage(images, review?.approved?.pin ?? null)
  const previews = {
    reference: usePreview(reference, visible), current: usePreview(current, visible), approved: usePreview(approved, visible),
  }
  const entries = { reference, current, approved }
  const alreadyApproved = !!review?.approved && samePin(review.approved.pin, review.current)
  const memo = draft?.text ?? review?.memo ?? ''
  const draftStale = !!draft && state.kind === 'ready' &&
    (draft.frameId !== state.frame.frame_id || draft.revision !== state.frame.entity_revision)
  const memoDirty = memo !== (review?.memo ?? '')
  const locked = readonly || busy
  const options = images.filter((item) => visible?.has(item.pin.assetId))
  const selectedReference = options.find((item) => pickerValue(item) === referenceId)
  const allowedCandidates = options.filter((item) => item.pin.assetId !== (review?.reference.assetId ?? selectedReference?.pin.assetId) &&
    item.pin.assetId !== review?.current.assetId && item.pin.assetId !== review?.approved?.pin.assetId)
  const selectedCandidate = allowedCandidates.find((item) => pickerValue(item) === candidateId)

  async function save(next: NonNullable<typeof review>, message: string) {
    const outcome = await onPatch(reviewOperation(state, next, copy.title), message, board.current_revision)
    if (outcome === 'saved') { setDraft(null); setCandidateId('') }
    return outcome
  }

  function titleFor(image: ReviewImage) {
    return `${image.title}${image.pin.version ? ` · ${image.pin.version}` : ''} · ${image.pin.assetId.slice(0, 8)}`
  }

  function picker(label: string, value: string, items: ReviewImage[], onChange: (id: string) => void) {
    return <label className="board-review-field">{label}<select aria-label={label} className="board-field" value={items.some((image) => pickerValue(image) === value) ? value : ''}
      disabled={locked || !items.length} onChange={(event) => onChange(event.target.value)}>
      <option value="">{copy.choose}</option>
      {items.map((image) => <option key={image.pin.attachmentId} value={pickerValue(image)}>{titleFor(image)}</option>)}
    </select></label>
  }

  function preview(which: Slot, main: boolean) {
    const { url, loading } = previews[which]
    const image = entries[which]
    return <span className="board-review-preview">
      {url && image && brokenUrls[which] !== url ? <img key={url} src={url} alt={main ? image.title : ''}
        onLoad={() => { if (which === 'current') setDecodedCurrent(url) }}
        onError={() => setBrokenUrls((values) => ({ ...values, [which]: url }))} /> : <span>
        {loading ? copy.loading : which === 'approved' && !review?.approved ? copy.none : copy.unavailable}
      </span>}
    </span>
  }

  return <section className="board-review" data-html2canvas-ignore="true" aria-labelledby={labelId}>
    <div className="board-review-workspace">
      <h2 id={labelId}>{copy.title}</h2>
      {state.kind === 'invalid' ? <p role="alert">{copy.badReview}</p> : null}
      {state.kind === 'new' ? <>
        <p>{copy.setup}</p><p>{readonly ? copy.readOnly : copy.hint}</p>
        {picker(copy.reference, referenceId, options, (id) => { setReferenceId(id); setCandidateId('') })}
        {picker(copy.current, candidateId, allowedCandidates, setCandidateId)}
        <button type="button" className="board-button-secondary" disabled={locked || !selectedReference || !selectedCandidate}
          onClick={() => { if (selectedReference && selectedCandidate) void save({ reference: selectedReference.pin, current: selectedCandidate.pin, approved: null, memo: '' }, 'Start Studio visual review') }}>{copy.start}</button>
      </> : null}
      {review ? <>
        <figure className="board-review-figure">{preview(slot, true)}<figcaption>{copy[slot]}{entries[slot] ? ` · ${titleFor(entries[slot])}` : ''}</figcaption></figure>
        <div className="board-review-reel">
          {(['reference', 'current', 'approved'] as const).map((which) => <button key={which} type="button" className="board-review-tile" aria-label={`${copy[which]}${entries[which] ? ` · ${titleFor(entries[which])}` : ''}`} aria-pressed={slot === which} onClick={() => setSlot(which)}>
            {preview(which, false)}<strong>{copy[which]}</strong>{entries[which] ? <small>{titleFor(entries[which])}</small> : null}
          </button>)}
        </div>
      </> : null}
    </div>
    {state.kind === 'ready' && review ? <aside className="board-review-inspector">
      <h3>{copy.memo}</h3>
      <p>{review.approved ? `${copy.approvalBasis} r${review.approved.basisRevision}` : copy.none}</p>
      {readonly ? <p>{copy.readOnly}</p> : null}
      <label className="board-review-field">{copy.memo}<textarea className="board-field" rows={4} maxLength={MEMO_LIMIT} value={memo}
        readOnly={readonly} disabled={busy} onChange={(event) => setDraft({
          frameId: draft?.frameId ?? state.frame.frame_id, revision: draft?.revision ?? state.frame.entity_revision, text: event.target.value,
        })} /></label>
      {draftStale ? <p role="alert">{copy.staleMemo} <button type="button" className="board-button-secondary" onClick={() => setDraft(null)}>{copy.reset}</button></p> : null}
      <div className="board-review-actions">
        <button type="button" className="board-button-secondary" disabled={locked || !memoDirty || draftStale} onClick={() => void save({ ...review, memo }, 'Save Studio visual review memo')}>{copy.save}</button>
        <button type="button" className="board-button-secondary board-review-approve" disabled={locked || memoDirty || draftStale || alreadyApproved || slot !== 'current' ||
          !current || !previews.current.url || decodedCurrent !== previews.current.url || brokenUrls.current === previews.current.url}
          onClick={() => { if (current) void save({ ...review, approved: { pin: current.pin, basisRevision: board.current_revision } },
            `Approve visual review asset ${current.pin.assetId}${current.pin.version ? ` (${current.pin.version})` : ''} at Board r${board.current_revision}`) }}>
          {copy.approve}{current ? ` · ${titleFor(current)}` : ''}
        </button>
      </div>
      {picker(copy.follow, candidateId, allowedCandidates, setCandidateId)}
      <button type="button" className="board-button-secondary" disabled={locked || memoDirty || draftStale || !selectedCandidate}
        onClick={async () => {
          if (selectedCandidate && await save({ ...review, current: selectedCandidate.pin, memo: '' },
            `Select visual review follow-up ${selectedCandidate.pin.assetId}`) === 'saved') setSlot('current')
        }}>{copy.select}</button>
      <p>{copy.hint}</p>
    </aside> : null}
  </section>
}
