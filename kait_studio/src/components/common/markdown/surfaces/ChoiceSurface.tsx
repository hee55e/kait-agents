import { useCallback, useMemo, useState } from 'react'

import { useTranslation } from '../../../../locales'
import { CHOICE_SURFACE_DEFAULT_SUBMIT_LABEL, CHOICE_SURFACE_MULTI_SELECT_SEPARATOR } from '../choiceSurfaceContract'
import { parseChoiceSurfaceForDisplay, type ChoiceOption } from '../choiceSurface'
import type { SurfaceComponentProps } from './surfaceContract'
import SurfaceSourceFallback from './SurfaceSourceFallback'

/**
 * `kait-choice` surface: a card of options the human can press to answer in one gesture.
 *
 * What pressing does is deliberately small. The option's `label` is typed into the composer and
 * sent — the same thing that happens when the human types it. Nothing is hidden, no request is
 * issued on the human's behalf, and the card grants no tool, navigation, or protected-action
 * authority. That is why the only precondition is a live send channel, not execution identity.
 *
 * Two shapes, both from the reference designs:
 *  - single select: pressing a row sends that row's label immediately;
 *  - multi select: rows toggle, and the declared submit button sends the chosen labels joined by
 *    the contract's separator.
 *
 * A card is a one-shot offer. Once it has sent, it stays visible but stops accepting presses: a
 * second press from an old turn would send a stale answer into a conversation that moved on.
 */
function ChoiceSurface({ code, ctx }: SurfaceComponentProps) {
  const block = useMemo(() => parseChoiceSurfaceForDisplay(code), [code])
  const { locale } = useTranslation()
  const submit = ctx.submit
  const [selected, setSelected] = useState<readonly string[]>([])
  const [sent, setSent] = useState(false)

  const send = useCallback(
    (text: string) => {
      if (!submit || sent) return
      setSent(true)
      void submit(text)
    },
    [sent, submit],
  )

  const toggle = useCallback((label: string) => {
    setSelected((current) =>
      current.includes(label) ? current.filter((entry) => entry !== label) : [...current, label],
    )
  }, [])

  const ko = locale === 'ko'
  if (!block) {
    return (
      <SurfaceSourceFallback
        marker="data-choice-surface-invalid"
        label={ko ? '선택지 원문 보기' : 'Show choice source'}
        code={code}
      />
    )
  }

  const disabled = sent || !submit
  const submitLabel =
    block.submitLabel ?? CHOICE_SURFACE_DEFAULT_SUBMIT_LABEL[locale] ?? CHOICE_SURFACE_DEFAULT_SUBMIT_LABEL.en

  return (
    <section
      className="my-3 max-w-full overflow-hidden rounded-2xl border border-ide-border bg-ide-bg/40"
      data-choice-surface="true"
      data-choice-multi={block.multiSelect ? 'true' : 'false'}
      aria-busy={sent || undefined}
    >
      {block.title ? (
        <h3 className="px-4 pt-3 pb-1 text-sm font-medium text-ide-text">{block.title}</h3>
      ) : null}
      <ul className="flex flex-col gap-1 p-2">
        {block.options.map((option) => (
          <li key={option.label}>
            {block.multiSelect ? (
              <MultiRow
                option={option}
                checked={selected.includes(option.label)}
                disabled={disabled}
                onToggle={toggle}
              />
            ) : (
              <SingleRow option={option} disabled={disabled} onPress={send} />
            )}
          </li>
        ))}
      </ul>
      {block.multiSelect ? (
        <div className="flex justify-end border-t border-ide-border/60 px-3 py-2">
          <button
            type="button"
            disabled={disabled || selected.length === 0}
            onClick={() => send(selected.join(CHOICE_SURFACE_MULTI_SELECT_SEPARATOR))}
            className="rounded-full bg-ide-accent px-4 py-1.5 text-xs font-medium text-white transition-opacity disabled:opacity-40"
          >
            {submitLabel}
          </button>
        </div>
      ) : null}
    </section>
  )
}

/** Shared row chrome: icon, label, optional description and trailing meta. */
function RowBody({ option }: { option: ChoiceOption }) {
  return (
    <>
      {option.icon ? (
        <span className="shrink-0 text-base leading-none" aria-hidden="true">{option.icon}</span>
      ) : null}
      <span className="flex min-w-0 flex-col text-left">
        {/* The label wraps instead of clipping. A one-line ellipsis hid the rest of a label the
            contract allows up to 200 characters, and there was no way to reveal it — the human had
            to choose between options they could not fully read. Nothing is hidden now: the row grows
            to the text. `items-start` keeps the recommendation mark on the first line. */}
        <span className="flex min-w-0 items-start gap-1.5 text-sm text-ide-text">
          <span className="min-w-0 break-words">{option.label}</span>
          {option.recommended ? (
            <span className="shrink-0 text-xs" aria-label="recommended" title="recommended">👍</span>
          ) : null}
        </span>
        {option.description ? (
          <span className="mt-0.5 text-xs text-ide-muted">{option.description}</span>
        ) : null}
      </span>
      {option.meta ? (
        <span className="ml-auto shrink-0 pl-2 text-xs text-ide-muted">{option.meta}</span>
      ) : null}
    </>
  )
}

function SingleRow({
  option,
  disabled,
  onPress,
}: {
  option: ChoiceOption
  disabled: boolean
  onPress: (label: string) => void
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={() => onPress(option.label)}
      className="flex w-full items-start gap-2 rounded-xl px-2 py-2 transition-colors hover:bg-ide-border/30 disabled:cursor-default disabled:opacity-60"
    >
      <RowBody option={option} />
    </button>
  )
}

function MultiRow({
  option,
  checked,
  disabled,
  onToggle,
}: {
  option: ChoiceOption
  checked: boolean
  disabled: boolean
  onToggle: (label: string) => void
}) {
  return (
    <button
      type="button"
      role="checkbox"
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onToggle(option.label)}
      className="flex w-full items-start gap-2 rounded-xl px-2 py-2 transition-colors hover:bg-ide-border/30 disabled:cursor-default disabled:opacity-60"
    >
      <span
        aria-hidden="true"
        className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border text-[10px] ${
          checked ? 'border-ide-accent bg-ide-accent text-white' : 'border-ide-border'
        }`}
      >
        {checked ? '✓' : ''}
      </span>
      <RowBody option={option} />
    </button>
  )
}

export default ChoiceSurface
