import { useMemo } from 'react'

import { useTranslation } from '../../../../locales'
import { parseChoiceSurfaceForDisplay } from '../choiceSurface'

/**
 * What a catalogued surface shows when its precondition is absent in this view.
 *
 * A surface is a card, not markdown. The model declared `kait-choice` (or `kait-secret`, or
 * `kait-login`) because the reply needs the Owner to press something; the catalog then decides
 * whether *this* view can honour that. When it cannot — no send channel, no execution identity —
 * the dispatcher used to hand the payload to the ordinary code-block renderer.
 *
 * That was the wrong answer even though it was the safe one. The payload is a JSON object, so the
 * Owner was shown a wall of `{"version":1,"options":[...]}` and asked, in effect, to read the wire
 * format. A surface exists precisely to keep that from happening. Falling back to source does not
 * merely look unfinished: it removes the options from the reply and leaves nothing to answer.
 *
 * So the fallback keeps the *meaning* instead of the bytes. For a choice card that means the option
 * labels are printed as a plain list — the same words the card would have shown, answerable by
 * typing. The raw payload stays one disclosure away for whoever is debugging the turn. Nothing is
 * hidden and nothing pretends to be pressable.
 *
 * This is app-local on purpose, like `SurfaceSourceFallback`: the classes are Studio's design
 * tokens, which do not exist in KAIT Chat.
 */
export interface SurfaceUnavailableNoticeProps {
  /** Fence language that could not become a card here, e.g. `kait-choice`. */
  readonly language: string
  /** The raw payload, kept inspectable behind the disclosure. */
  readonly code: string
}

/**
 * What to do instead, per surface.
 *
 * The guidance cannot be one sentence for every card. A choice card is answered by typing one of
 * its labels, but a login card is not answerable in text at all — telling the Owner to "reply with
 * one of the options" there would be advice that cannot be followed. Each surface says what its
 * own absence means.
 */
const GUIDANCE: Readonly<Record<string, { readonly ko: string; readonly en: string }>> = {
  'kait-choice': {
    ko: '카드를 누를 수 없으니, 아래 선택지를 그대로 입력해서 답해 주세요.',
    en: 'The card is not pressable here, so type one of the options below to answer.',
  },
  'kait-secret': {
    ko: '이 화면에서는 값을 안전하게 입력할 수 없습니다. 값을 채팅에 적지 말고, 이 화면을 닫은 뒤 다시 요청해 주세요.',
    en: 'This view cannot take a value safely. Do not paste it into chat; reopen the request in a view that can show the card.',
  },
  'kait-login': {
    ko: '이 화면에서는 로그인 카드를 띄울 수 없습니다. 비밀번호를 채팅에 적지 말고, 이 화면을 닫은 뒤 다시 요청해 주세요.',
    en: 'This view cannot show a sign-in card. Do not type credentials into chat; reopen the request in a view that can.',
  },
}

const DEFAULT_GUIDANCE = {
  ko: '이 화면에서는 이 카드를 표시할 수 없습니다.',
  en: 'This view cannot show this card.',
} as const

export function SurfaceUnavailableNotice({ language, code }: SurfaceUnavailableNoticeProps): React.ReactNode {
  const { locale } = useTranslation()
  const ko = locale === 'ko'
  const guidance = GUIDANCE[language] ?? DEFAULT_GUIDANCE

  // A choice payload that still parses is worth printing as options: the labels are the answer the
  // Owner has to give, and reading them out of JSON is work a card was supposed to remove. A payload
  // that does not parse gets no invented list — only the source disclosure below.
  const options = useMemo(
    () => (language === 'kait-choice' ? parseChoiceSurfaceForDisplay(code)?.options ?? null : null),
    [code, language],
  )

  return (
    <div
      className="my-3 max-w-full rounded-xl border border-ide-border bg-ide-bg/40 px-3 py-2 text-sm"
      {...{ 'data-surface-unavailable': language }}
    >
      <p className="text-ide-text">
        {ko
          ? '이 화면에서는 카드를 눌러 답할 수 없습니다.'
          : 'This view cannot accept an answer from a card.'}
      </p>
      <p className="mt-0.5 text-xs text-ide-muted">{ko ? guidance.ko : guidance.en}</p>
      {options ? (
        <ol className="mt-2 flex flex-col gap-1">
          {options.map((option) => (
            <li key={option.label} className="flex items-start gap-1.5 text-sm text-ide-text">
              {option.icon ? (
                <span className="shrink-0 leading-none" aria-hidden="true">{option.icon}</span>
              ) : null}
              <span className="min-w-0 break-words">{option.label}</span>
              {option.description ? (
                <span className="text-xs text-ide-muted">— {option.description}</span>
              ) : null}
            </li>
          ))}
        </ol>
      ) : null}
      <details className="mt-2 text-xs text-ide-muted">
        <summary className="cursor-pointer">{ko ? '원문 보기' : 'Show source'}</summary>
        <pre className="mt-2 max-w-full overflow-auto whitespace-pre-wrap break-words rounded-lg bg-ide-bg p-3 text-xs">
          <code>{code}</code>
        </pre>
      </details>
    </div>
  )
}

export default SurfaceUnavailableNotice
