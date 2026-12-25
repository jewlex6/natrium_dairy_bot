import { Fragment } from 'react'
import type { View } from '../api'
import { Icon } from '../icons'
import { ActionButton, Check, DifficultyTag } from './parts'
import { useActivate, useEnv, actionBlocked } from './context'
import { t } from '../texts'

type Of<T extends View['type']> = Extract<View, { type: T }>

const knotX = [36.9, 38.5, 37.2, 34.6, 33.5, 35.4, 37.9, 38.3]

export function RopeView({ view }: { view: Of<'rope'> }) {
  const env = useEnv()
  const activate = useActivate()
  const total = Math.max(1, Math.round(view.total))
  const done = Math.max(0, Math.min(Math.round(view.done), total))
  const step = total > 1 ? 238 / (total - 1) : 0
  const knots = Array.from({ length: total }, (_, i) => ({ i, x: knotX[i % knotX.length], y: 272 - step * i }))
  const current = !view.maintenance && done < total ? done : -1
  const level = Math.min(done + 1, total)
  return (
    <button type="button" className="rope" disabled={actionBlocked(view.open, env.disabled)} onClick={() => activate(view.open)}>
      <svg aria-hidden="true" viewBox="0 0 72 300">
        <path d="M36 22 C40 60 32 100 36 140 C40 180 32 220 36 292" fill="none" stroke="#d6b98f" strokeWidth="7" strokeLinecap="round" />
        <path d="M36 22 C40 60 32 100 36 140 C40 180 32 220 36 292" fill="none" stroke="#a8875c" strokeWidth="7" strokeDasharray="2 5" strokeLinecap="round" />
        <path d="M36 4 V26" stroke="var(--ink)" strokeWidth="2.5" strokeLinecap="round" />
        <path d="M36 4 L56 9 L36 15z" fill="#e3194b" />
        {knots.map(k => {
          if (k.i < done) {
            return (
              <Fragment key={k.i}>
                <circle cx={k.x} cy={k.y} r="10" fill="#e3194b" />
                <path d={`M${k.x - 4} ${k.y} l3 3 l5 -6`} fill="none" stroke="#fff" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />
              </Fragment>
            )
          }
          if (k.i === current) {
            return (
              <Fragment key={k.i}>
                <circle cx={k.x} cy={k.y} r="15" fill="none" stroke="#e3194b" strokeWidth="2" className="knot-now" />
                <circle cx={k.x} cy={k.y} r="10" fill="var(--p)" stroke="#e3194b" strokeWidth="3" />
                <text x={k.x} y={k.y + 4} textAnchor="middle" fontSize="11" fontWeight="800" fill="#e3194b" fontFamily="Manrope Variable, Manrope, sans-serif">{k.i + 1}</text>
              </Fragment>
            )
          }
          return <circle key={k.i} cx={k.x} cy={k.y} r="8" fill="var(--p)" stroke="var(--line)" strokeWidth="2.5" />
        })}
      </svg>
      <b>{view.emoji} {view.title}</b>
      <small>{view.maintenance ? t('app.path.rope_done') : t('app.path.rope_level', { level, total })}</small>
    </button>
  )
}

/** «Сейчас на канате»: строки по текущим уровням канатов. */
export function RopeCurrent({ ropes }: { ropes: Of<'rope'>[] }) {
  const env = useEnv()
  const activate = useActivate()
  const active = ropes.filter(r => r.current)
  if (!active.length) return null
  return (
    <>
      <div className="sec" role="heading" aria-level={2}>{t('app.path.rope_now')}</div>
      {active.map((rope, i) => (
        <button type="button" className="lvl" key={i} disabled={actionBlocked(rope.open, env.disabled)} onClick={() => activate(rope.open)}>
          <span className="em" aria-hidden="true">{rope.emoji}</span>
          <div><small>{t('app.path.rope_row', { title: rope.title, level: Math.min(rope.done + 1, rope.total) })}</small><b>{rope.current}</b></div>
          <Icon name="chevron" className="chev-right" />
        </button>
      ))}
    </>
  )
}

export function LadderView({ view }: { view: Of<'ladder'> }) {
  return (
    <div className="lvls">
      {view.levels.map((level, i) => {
        const cls = { done: 'ok', current: 'now', pending: 'now', scheduled: 'now', locked: 'lock' }[level.state] ?? 'lock'
        return (
          <div className={`lr ${cls}`} key={i}>
            <span className="nb"><small>{t('app.path.level_short')}</small><b>{level.level}</b></span>
            <div className="lc">
              <h3>{level.title}</h3>
              <div className="row3">
                <DifficultyTag value={level.difficulty} />
                {level.action
                  ? <ActionButton action={level.action} className="b bp compact" />
                  : <span className="st">
                    {level.state === 'done' && <><Check />{t('app.path.state_done')}</>}
                    {level.state === 'current' && `● ${level.note ?? t('app.path.state_current')}`}
                    {level.state === 'pending' && (level.note ?? t('app.path.state_pending'))}
                    {level.state === 'scheduled' && `📅 ${level.note ?? t('app.path.state_scheduled')}`}
                    {level.state === 'locked' && `🔒 ${level.note ?? t('app.path.state_later')}`}
                  </span>}
              </div>
            </div>
          </div>
        )
      })}
    </div>
  )
}

export function TransitionView({ view }: { view: Of<'transition'> }) {
  // Последний шаг — итог перехода («+1 уровень»): число крупно, остальное подписью.
  const [, head, tail] = /^(\S+)\s+(.*)$/.exec(view.steps[view.steps.length - 1] ?? '') ?? []
  const last = head ? [head, tail] : view.steps.length ? [view.steps[view.steps.length - 1], ''] : undefined
  return (
    <section className="rule">
      <h2>{t('app.path.how_up')}</h2>
      <div className="flow">
        {view.steps.slice(0, -1).map((step, i) => (
          <Fragment key={i}>
            <div className="wkb"><i aria-hidden="true">{Array.from({ length: 6 }, (_, n) => <s key={n} />)}</i>{step}</div>
            <span className="ar" aria-hidden="true">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M5 12h14M13 6l6 6-6 6" /></svg>
            </span>
          </Fragment>
        ))}
        {last && <div className="up"><b>{last[0]}</b>{last[1]}</div>}
      </div>
      <p>{view.text}</p>
    </section>
  )
}
