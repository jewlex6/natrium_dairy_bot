import type { View } from '../api'
import { Icon } from '../icons'
import { useActivate, useEnv, actionBlocked } from './context'
import { ActionButton, DifficultyTag, LevelTag } from './parts'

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
      {view.new_count > 0 && <span className="newb nw">+{view.new_count} {view.new_count === 1 ? 'новый' : 'новых'}</span>}
      <span className="ic" aria-hidden="true">{view.emoji}</span>
      <div className="tx">
        <h2>{view.title}</h2>
        <small>Изучено {view.studied} из {view.total}</small>
        <span className="spines" aria-hidden="true">
          {Array.from({ length: spines }, (_, i) => <i key={i} className={i < view.studied ? 'on' : undefined} />)}
        </span>
      </div>
      <span className="go"><Icon name="chevron-right" /></span>
    </button>
  )
}

const levelState = { done: '✓ Пройден', current: '● В работе', locked: '🔒 Позже' } as const

export function LevelsRowView({ view }: { view: Of<'levels_row'> }) {
  const env = useEnv()
  const activate = useActivate()
  return (
    <>
      <div className="sec" role="heading" aria-level={2}>Мои уровни</div>
      <div className="lvrow">
      {view.items.map((item, i) => {
        const cls = { done: 'done', current: 'cur', locked: 'lock' }[item.state] ?? 'lock'
        const body = (
          <>
            <span className="lvt"><LevelTag level={item.level} /><DifficultyTag value={item.difficulty} /></span>
            <b>{item.title}</b><small>{levelState[item.state] ?? ''}</small>
          </>
        )
        return item.open
          ? <button type="button" key={i} className={`lvc ${cls}`} disabled={actionBlocked(item.open, env.disabled)}
            onClick={() => activate(item.open!)}>{body}</button>
          : <div key={i} className={`lvc ${cls}`}>{body}</div>
      })}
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
          disabled={actionBlocked(item.open, env.disabled)} onClick={() => activate(item.open)}>
          {item.label}<i>{item.count}</i>
        </button>
      ))}
    </div>
  )
}

export function PagerView({ view }: { view: Of<'pager'> }) {
  return (
    <div className="more">
      <small>Показано {view.shown} из {view.total}</small>
      <div className="pager-actions">
        <ActionButton action={view.prev} className="pg-btn alt" />
        <ActionButton action={view.next} className="pg-btn" />
      </div>
    </div>
  )
}
