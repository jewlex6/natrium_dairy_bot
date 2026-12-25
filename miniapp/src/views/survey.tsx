import { useEffect, useId, useRef } from 'react'
import type { Action, View } from '../api'
import { actionBlocked, useActivate, useEnv } from './context'

/** Вопрос опроса после этапа или его итог (без `step`): вариант сохраняется сразу. */
export function SurveyView({ view }: { view: Extract<View, { type: 'survey' }> }) {
  const env = useEnv()
  const activate = useActivate()
  const id = useId()
  const focusTarget = useRef<HTMLHeadingElement & HTMLParagraphElement>(null)
  /** Что было на экране в момент нажатия варианта. */
  const answered = useRef<string | undefined>(undefined)
  const shown = `${view.step ?? ''}\n${view.text}`

  // Нажатая кнопка блокируется и исчезает вместе с вопросом: без этого фокус уходит в начало страницы.
  useEffect(() => {
    if (answered.current === undefined || env.disabled) return
    if (answered.current !== shown) focusTarget.current?.focus()
    answered.current = undefined
  }, [shown, env.disabled])

  function choose(option: Action) {
    answered.current = shown
    activate(option)
  }

  return (
    <section className="card poll" aria-label={view.title}>
      <div className="lab">{view.title}</div>
      {view.step === undefined
        ? <p className="done" ref={focusTarget} tabIndex={-1}>{view.text}</p>
        : <>
          <p className="step" id={`${id}step`}>{view.step}</p>
          <h2 id={`${id}question`} ref={focusTarget} tabIndex={-1} aria-describedby={`${id}step`}>{view.text}</h2>
          <div className="opts" role="group" aria-labelledby={`${id}question`}>
            {view.options.map((option, index) => (
              <button key={index} type="button" className="b" disabled={actionBlocked(option, env.disabled)}
                onClick={() => choose(option)}>{option.label}</button>
            ))}
          </div>
        </>}
    </section>
  )
}
