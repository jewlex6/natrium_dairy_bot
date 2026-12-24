import type { Action, View } from '../api'
import { parseTime } from '../format'
import { Icon } from '../icons'
import { useActivate, useEnv, actionBlocked } from './context'
import { ActionButton, Arrow, Check, ClockFace } from './parts'

type Of<T extends View['type']> = Extract<View, { type: T }>

const stampLabels: Record<string, [string, string]> = {
  done: ['ok', 'Сделано'],
  wait: ['wait', 'Ждёт'],
  not_today: ['no', 'Не сегодня'],
  postponed: ['no', 'Отложено'],
  failed: ['no', 'Не вышло'],
  missed: ['no', 'Пропуск'],
}

/** «Отметить в Telegram»: без действия с сервера кнопка закрывает Mini App, и пользователь возвращается в чат с ботом. */
function TelegramButton({ action, className, label = 'Отметить в Telegram' }: { action?: Action; className: string; label?: string }) {
  const env = useEnv()
  if (action) return <ActionButton action={action} className={className}>{action.label}<Arrow /></ActionButton>
  return <button type="button" className={className} onClick={() => env.onClose()}>{label}<Arrow /></button>
}

export function ChecklistView({ view }: { view: Of<'checklist'> }) {
  return (
    <section className="wod" aria-label="Чек-лист">
      <span className="chalk" aria-hidden="true">WOD</span>
      <div className="hd"><b>Чек-лист</b><small>{view.date}</small></div>
      {view.rows.map((row, index) => {
        const [kind, label] = stampLabels[row.state] ?? stampLabels.wait
        return (
          <div className="row" key={index}>
            <span className="e" aria-hidden="true">{row.emoji}</span>
            <div>{row.text}{row.hint && <small>{row.hint}</small>}</div>
            <span className={`stamp ${kind}`}>{label}</span>
          </div>
        )
      })}
      <TelegramButton action={view.open} className="go" />
    </section>
  )
}

export function NextChecklistView({ view }: { view: Of<'next_checklist'> }) {
  const minutes = parseTime(view.time)
  return (
    <section className="tkt">
      <ClockFace size={46} minutes={minutes} />
      <div className="tkt-content">
        <div className="tkt-date"><small>Следующий чек-лист</small><b>{view.when}</b></div>
        {view.relative && <em>{view.relative}</em>}
        <ActionButton action={view.send} className="tkt-send" />
        {view.note && <p className="tkt-note">{view.note}</p>}
      </div>
    </section>
  )
}

const sectionIcons: Record<string, string> = {
  diary: '🍽', tasks: '✅', path: '🧗', stats: '📊', achievements: '🏅', library: '📚', settings: '⚙️',
}

export function SectionsView({ view }: { view: Of<'sections'> }) {
  const env = useEnv()
  const activate = useActivate()
  const links = view.links.filter(link => link.page !== undefined || link.action !== undefined)
  return (
    <details className="secs">
      <summary>
        Все разделы
        <span className="peek" aria-hidden="true">{links.map(link => sectionIcons[link.page ?? ''] ?? '').join('')}</span>
        <span className="chev"><Icon name="chevron" /></span>
      </summary>
      <div className="tiles">
        {links.map((link, index) => (
          <button type="button" key={index} disabled={actionBlocked(link, env.disabled)} onClick={() => activate(link)}>
            <i>{sectionIcons[link.page ?? ''] ?? '•'}</i>{link.label}
          </button>
        ))}
      </div>
    </details>
  )
}

export function ChallengeView({ view }: { view: Of<'challenge'> }) {
  return (
    <section className="chl" aria-label="Мини-челлендж">
      <svg className="tgt" aria-hidden="true" viewBox="0 0 64 64">
        <circle cx="32" cy="32" r="30" fill="#e3194b" /><circle cx="32" cy="32" r="22" fill="#ffffff" />
        <circle cx="32" cy="32" r="14" fill="#e3194b" /><circle cx="32" cy="32" r="6" fill="#ffffff" />
      </svg>
      <div className="lab">🎯 Мини-челлендж{view.week !== undefined ? ` недели ${view.week}` : ''}</div>
      <h2>{view.title}</h2>
      <p>{view.text}</p>
      <div className="row2">
        {view.points !== undefined && view.points > 0 && <span className="pts2">+{view.points} очков</span>}
        {view.completed
          ? <span className="opt done-mark"><Check size={13} /> выполнено</span>
          : <>
            <span className="opt">по желанию</span>
            <TelegramButton action={view.open} className="go2" label="Отметить" />
          </>}
      </div>
    </section>
  )
}
