import { useId, useRef, useState } from 'react'
import type { View } from '../api'
import { Icon } from '../icons'
import { useActivate, useEnv, actionBlocked } from './context'
import { plural, t } from '../texts'
import { ActionButton, LevelTag } from './parts'

type Of<T extends View['type']> = Extract<View, { type: T }>

const topicTone: Record<string, string> = { '🥦': 'food', '😴': 'sleep', '🚶': 'act' }

export function TopicView({ view }: { view: Of<'topic'> }) {
  const env = useEnv()
  const activate = useActivate()
  const tone = view.separate ? 'hab' : topicTone[view.emoji] ?? 'act'
  const spines = Math.min(Math.max(view.total, 0), 30)
  return (
    <button type="button" className={`lib ${tone}`} disabled={actionBlocked(view.open, env.disabled)} onClick={() => activate(view.open)}>
      <span className="wm" aria-hidden="true">{view.emoji}</span>
      {view.new_count > 0 && <span className="newb nw">{plural('app.library.new_count', view.new_count)}</span>}
      <span className="ic" aria-hidden="true">{view.emoji}</span>
      <div className="tx">
        <h2>{view.title}</h2>
        <small>{t('app.library.topic_progress', { seen: view.studied, total: view.total })}</small>
        <span className="spines" aria-hidden="true">
          {Array.from({ length: spines }, (_, i) => <i key={i} className={i < view.studied ? 'on' : undefined} />)}
        </span>
      </div>
      <span className="go"><Icon name="chevron-right" /></span>
    </button>
  )
}

const levelState = { done: 'app.library.level_done', current: 'app.path.state_current' } as const

const allIcon = <span className="lvpick-all" aria-hidden="true">📚</span>

/** Уровни темы: свёрнутый список, по строке на уровень; в шапке — то, что показано сейчас. */
export function LevelsRowView({ view }: { view: Of<'levels_row'> }) {
  const env = useEnv()
  const activate = useActivate()
  const [open, setOpen] = useState(false)
  const head = useRef<HTMLButtonElement>(null)
  const rows = useId()
  const chosen = view.items.find(item => item.selected)

  function choose(action: Parameters<typeof activate>[0], selected?: boolean) {
    setOpen(false)
    head.current?.focus({ preventScroll: true })
    // Ответ прежнего сервера ведёт на карточку задания: это обычный переход, а не `stay`.
    if (!selected) activate(action, 'stay')
  }

  return (
    <>
      <div className="sec" role="heading" aria-level={2}>{t('app.library.my_levels')}</div>
      <div className="lvpick">
        <button type="button" ref={head} className="lvpick-head" aria-expanded={open} aria-controls={rows}
          onClick={() => setOpen(value => !value)}>
          {open || (!chosen && !view.general?.selected) ? <b>{t('app.library.choose_level')}</b>
            : chosen ? <><LevelTag level={chosen.level} /><b>{chosen.title}</b></>
              : <>{allIcon}<b>{t('app.library.general')}</b></>}
          <span className="lvpick-turn"><Icon name="chevron" /></span>
        </button>
        <div id={rows} className="lvpick-rows" hidden={!open}>
          {view.general && (
            <button type="button" className={view.general.selected ? 'on' : undefined} aria-current={view.general.selected || undefined}
              disabled={actionBlocked(view.general.open, env.disabled)}
              onClick={() => choose(view.general!.open, view.general!.selected)}>
              {allIcon}<b>{t('app.library.general')}</b>
            </button>
          )}
          {view.items.map((item, i) => item.open ? (
            <button type="button" key={i} className={item.selected ? 'on' : undefined} aria-current={item.selected || undefined}
              disabled={actionBlocked(item.open, env.disabled)} onClick={() => choose(item.open!, item.selected)}>
              <LevelTag level={item.level} /><b>{item.title}</b><small>{item.state === 'locked' ? '' : t(levelState[item.state])}</small>
            </button>
          ) : (
            <div key={i} className="lock">
              <LevelTag level={item.level} /><b>{item.title}</b>
              <small><span aria-hidden="true">🔒</span><span className="visually-hidden">{t('app.path.state_later')}</span></small>
            </div>
          ))}
        </div>
      </div>
    </>
  )
}

export function FilterView({ view }: { view: Of<'filter'> }) {
  const env = useEnv()
  const activate = useActivate()
  return (
    <div className="fl" role="tablist">
      {view.items.map((item, i) => (
        <button type="button" key={i} role="tab" aria-selected={item.selected} className={item.selected ? 'sel' : undefined}
          disabled={actionBlocked(item.open, env.disabled)} onClick={() => activate(item.open, 'stay')}>
          {item.label}<i>{item.count}</i>
        </button>
      ))}
    </div>
  )
}

export function PagerView({ view }: { view: Of<'pager'> }) {
  return (
    <div className="more">
      <small>{t('app.library.shown', { shown: view.shown, total: view.total })}</small>
      <div className="pager-actions">
        <ActionButton action={view.prev} className="pg-btn alt" />
        <ActionButton action={view.next} className="pg-btn" />
      </div>
    </div>
  )
}
