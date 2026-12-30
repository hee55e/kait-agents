import { useCallback, useMemo, useRef, useState } from 'react'

import { useTranslation } from '../../../../locales'
import apiClient from '../../../../api/client'
import { sealSecret } from '../../../../api/secretEnvelope'
import { notifyUserEnvChanged } from '../../../../stores/envStore'
import { describeSecretDestination, parseSecretSurfaceForDisplay } from '../secretSurface'
import { surfaceTurnAnchor, type SurfaceComponentProps } from './surfaceContract'
import SurfaceSourceFallback from './SurfaceSourceFallback'

/**
 * `kait-secret` surface: a one-shot card for a value that goes to a named destination.
 *
 * Three deliberate differences from the login card, and each one is the point of this surface:
 *
 *  - **The value is never in React state.** The input is uncontrolled and read through a ref at
 *    submit time. A controlled input would place the secret in the component tree, where a devtools
 *    inspection or an error overlay could show it. It is also never sent as a plaintext body: it is
 *    sealed against a per-offer key and the server opens it once.
 *  - **It is spent, not kept.** After a successful write the card stops accepting input and says so.
 *    There is no vault row behind it, so a second press would have nothing to write to.
 *  - **The destination is the visible claim.** The card shows exactly which destination the value
 *    will reach, because that is what the Owner is approving by typing.
 *
 * A declaration this build cannot parse never becomes a card: a card whose destination was guessed
 * would be asking the Owner to approve something they cannot see. It stays inspectable as source
 * instead, which also keeps the reply readable while the payload is still arriving.
 *
 * The card also carries the turn it was declared in. `ctx.loginScope` is the same execution identity
 * the login card receives, and it is not optional here: the catalog already requires it, and the
 * server refuses an offer that names no owned turn. Reading it is what makes this card's claim
 * "write this value for the turn you are watching" instead of "whoever holds this token".
 */
function SecretSurface({ code, ctx }: SurfaceComponentProps) {
  const block = useMemo(() => parseSecretSurfaceForDisplay(code), [code])
  const { locale } = useTranslation()
  const ko = locale === 'ko'
  const inputRef = useRef<HTMLInputElement | null>(null)
  const [busy, setBusy] = useState(false)
  const [reveal, setReveal] = useState(false)
  const [verdict, setVerdict] = useState<'idle' | 'stored' | 'retry' | 'aborted'>('idle')
  const anchor = surfaceTurnAnchor(ctx)

  const submit = useCallback(
    async (event: React.FormEvent<HTMLFormElement>) => {
      event.preventDefault()
      if (!block || !anchor || busy || verdict === 'stored' || verdict === 'aborted') return
      const field = inputRef.current
      const value = field?.value ?? ''
      if (!field || !value) return
      // Only the sealing callback needs this value. Never leave it visible in
      // the DOM while waiting for the offer, on failure, or after a retry.
      field.value = ''
      setReveal(false)
      setBusy(true)
      try {
        const result = await apiClient.submitSecret(
          block.destination,
          block.label,
          (publicKeySpki, keyId) => sealSecret(publicKeySpki, keyId, block.destination, value),
          { executionId: anchor.executionId, turnId: anchor.turnId },
        )
        setVerdict(result)
        if (result !== 'stored') return
      } catch {
        setVerdict('aborted')
        return
      } finally {
        setBusy(false)
      }
      // A refresh is not part of the write verdict. The event carries no payload.
      notifyUserEnvChanged()
    },
    [block, anchor, busy, verdict],
  )

  if (!block) {
    return (
      <SurfaceSourceFallback
        marker="data-kait-secret-invalid"
        label={ko ? '시크릿 카드 원문 보기' : 'Show secret card source'}
        code={code}
      />
    )
  }

  const done = verdict === 'stored'
  const destination = describeSecretDestination(block.destination)

  return (
    <section
      className="my-2 grid w-full min-w-0 max-w-[25rem] gap-3 rounded-[1.5rem] border border-ide-border bg-ide-panel p-4 font-sans text-sm leading-relaxed text-ide-text [overflow-wrap:anywhere] [word-break:keep-all] sm:p-5"
      aria-labelledby="kait-secret-title"
      data-kait-secret="true"
    >
      <div className="grid gap-1">
        <h3 id="kait-secret-title" className="text-sm font-semibold">
          {block.label ?? (ko ? '값을 한 번만 입력합니다' : 'Enter this value once')}
        </h3>
        <p className="text-xs text-ide-muted">
          {ko ? '전달 위치: ' : 'Destination: '}
          <code className="rounded bg-ide-bg px-1 py-0.5 text-[0.9em]">{destination}</code>
        </p>
        {block.hint ? <p className="text-xs text-ide-muted">{block.hint}</p> : null}
        <p className="text-xs text-ide-muted">
          {ko
            ? '내 KAIT 계정에 암호화해 저장합니다. 같은 이름의 값이 있으면 교체됩니다. 채팅에는 값이 남지 않습니다.'
            : 'Saved encrypted for your KAIT account. Replaces any value with this name. The value stays out of chat.'}
        </p>
      </div>

      {done ? (
        <p role="status" className="text-xs text-ide-muted" data-kait-secret-stored="true">
          {ko ? '저장했습니다. 서비스 연결은 아직 확인하지 않았습니다.' : 'Saved. Service access has not been verified.'}
        </p>
      ) : verdict === 'aborted' ? (
        <p role="alert" className="text-xs text-ide-muted">
          {ko ? '저장 여부를 확인하지 못했습니다. 설정을 확인한 뒤 필요하면 새 카드를 요청해 주세요.' : 'Save unconfirmed. Check settings before requesting a new card.'}
        </p>
      ) : (
        <form onSubmit={submit} className="grid gap-3">
          <div className="relative">
            <input
              ref={inputRef}
              type={reveal ? 'text' : 'password'}
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              required
              maxLength={8192}
              disabled={busy}
              aria-label={ko ? '전달할 값' : 'Value to deliver'}
              className="min-h-[48px] w-full min-w-0 rounded-xl bg-ide-bg px-3 pr-12 text-base text-ide-text"
            />
            <button
              type="button"
              onClick={() => setReveal((current) => !current)}
              disabled={busy}
              aria-label={reveal ? (ko ? '가리기' : 'Hide') : (ko ? '보기' : 'Show')}
              className="absolute right-2 top-1/2 -translate-y-1/2 rounded-lg px-2 py-1 text-xs text-ide-muted"
            >
              {reveal ? (ko ? '가리기' : 'Hide') : (ko ? '보기' : 'Show')}
            </button>
          </div>
          <button
            type="submit"
            disabled={busy}
            className="min-h-[48px] rounded-full bg-ide-text px-3 text-base font-semibold text-ide-bg disabled:opacity-60"
          >
            {busy ? (ko ? '저장 중…' : 'Saving…') : ko ? '암호화해 저장' : 'Save encrypted'}
          </button>
          {verdict === 'retry' ? (
            <p role="alert" className="text-xs text-ide-muted">
              {ko ? '확인하지 못했습니다. 값을 다시 입력해 주세요.' : 'Could not confirm. Enter the value again.'}
            </p>
          ) : null}
        </form>
      )}
    </section>
  )
}

export default SecretSurface
