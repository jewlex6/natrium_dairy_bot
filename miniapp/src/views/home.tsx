import { useId, useState } from 'react'
import type { Action, ChallengeRow, View } from '../api'
import { parseTime } from '../format'
import { Icon } from '../icons'
import { useActivate, useEnv, actionBlocked } from './context'
import { t, type TextKey } from '../texts'
import { ActionButton, Arrow, Check, ClockFace } from './parts'

type Of<T extends View['type']> = Extract<View, { type: T }>

const stampLabels: Record<string, [string, TextKey]> = {
  done: ['ok', 'app.home.stamp_done'],
  wait: ['wait', 'app.home.stamp_wait'],
  not_today: ['no', 'app.home.stamp_not_today'],
  postponed: ['no', 'app.home.stamp_postponed'],
  failed: ['no', 'app.home.stamp_failed'],
  missed: ['no', 'app.home.stamp_missed'],
}

/** «Отметить в Telegram»: без действия с сервера кнопка закрывает Mini App, и пользователь возвращается в чат с ботом. */
function TelegramButton({ action, className }: { action?: Action; className: string }) {
  const env = useEnv()
  if (action) return <ActionButton action={action} className={className}>{action.label}<Arrow /></ActionButton>
  return <button type="button" className={className} onClick={() => env.onClose()}>{t('app.home.mark_in_telegram')}<Arrow /></button>
}

export function ChecklistView({ view }: { view: Of<'checklist'> }) {
  return (
    <section className="wod" aria-label={t('app.home.checklist')}>
      <span className="chalk" aria-hidden="true">WOD</span>
      <div className="hd"><b>{t('app.home.checklist')}</b><small>{view.date}</small></div>
      {view.rows.map((row, index) => {
        const [kind, label] = stampLabels[row.state] ?? stampLabels.wait
        return (
          <div className="row" key={index}>
            <span className="e" aria-hidden="true">{row.emoji}</span>
            <div>{row.text}{row.hint && <small>{row.hint}</small>}</div>
            <span className={`stamp ${kind}`}>{t(label)}</span>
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
        <div className="tkt-date"><small>{t('app.home.next_title')}</small><b>{view.when}</b></div>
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
        {t('app.home.all_sections')}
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

export function ChallengesView({ view }: { view: Of<'challenges'> }) {
  const heading = useId()
  return (
    <section className="chl" aria-labelledby={heading}>
      <div className="chl-top">
        <h2 id={heading}>{t('app.home.challenge_label_week', { week: view.week })}</h2>
        <span>{t('app.home.challenge_optional')}</span>
      </div>
      {view.rows.map(row => <ChallengeItem key={row.code} row={row} />)}
    </section>
  )
}

function ChallengeItem({ row }: { row: ChallengeRow }) {
  const body = useId()
  const expanded = row.expanded === true
  const [open, setOpen] = useState(expanded)
  // Предпросмотр админки переносит `expanded` на другую строку без перемонтирования.
  const [seen, setSeen] = useState(expanded)
  if (seen !== expanded) {
    setSeen(expanded)
    setOpen(expanded)
  }
  const name = <><span className="e" aria-hidden="true">{row.emoji}</span><b>{row.title}</b></>

  if (row.text === undefined) {
    return (
      <div className="chl-row">
        <div className="chl-head">{name}<small className="none">{t('app.home.challenge_none')}</small></div>
      </div>
    )
  }

  const points = row.points ? t('app.home.challenge_points', { points: row.points }) : undefined
  const done = <span className="done-mark"><Check size={13} /> {t('app.home.challenge_done')}</span>
  return (
    <div className="chl-row">
      <button type="button" className="chl-head" aria-expanded={open} aria-controls={body} onClick={() => setOpen(!open)}>
        {name}
        <small>{row.completed ? done : points}</small>
        <span className="chev" aria-hidden="true"><Icon name="chevron" /></span>
      </button>
      <div className="chl-body" id={body} hidden={!open}>
        <p>{row.text}</p>
        <div className="row2">
          {points && <span className="pts2">{points}</span>}
          {row.completed ? done : <ActionButton action={row.mark} className="go2">{row.mark?.label}<Check size={14} /></ActionButton>}
        </div>
      </div>
    </div>
  )
}
