import { Fragment, useEffect, useRef, useState } from 'react'
import type { View } from '../api'
import { viewOf } from '../contract'
import { plural, t } from '../texts'
import { closeDialog, openDialog } from '../dialog'
import { useEnv } from './context'
import { ActionButton, WeekBell } from './parts'

type Of<T extends View['type']> = Extract<View, { type: T }>

/** Отправка покупки: повторное нажатие не уходит, пока сервер не ответил. */
function useFreezePurchase(view: Of<'freeze_purchase'>, onDone: () => void) {
  const env = useEnv()
  const [pending, setPending] = useState(false)
  const submitting = useRef(false)
  const action = view.buy?.action
  const disabled = env.disabled || pending

  async function purchase() {
    if (!action || disabled || submitting.current) return
    submitting.current = true
    setPending(true)
    try {
      if (await env.onAction(action)) onDone()
    } finally {
      submitting.current = false
      setPending(false)
    }
  }
  return { purchase, pending, disabled }
}

function Snowflake() {
  return (
    <svg className="flake" viewBox="0 0 64 64" fill="none" stroke="currentColor" strokeWidth="4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {[0, 60, 120, 180, 240, 300].map(angle => <path key={angle} transform={`rotate(${angle} 32 32)`} d="M32 32V6M24.5 10.5L32 18l7.5-7.5" />)}
    </svg>
  )
}

const genitiveCounts = ['нуля', 'одной', 'двух', 'трёх', 'четырёх', 'пяти']

/** Почему заморозку нельзя купить: запас полон или не хватает очков. */
function FreezeBlocked({ view }: { view: Of<'freeze_purchase'> }) {
  return <p className="freeze-note">{view.freezes >= view.capacity ? t('app.stats.freeze_full')
    : t('app.stats.freeze_missing', {
      price: view.price, missing: view.missing_points,
      unit: plural('app.stats.freeze_missing_unit', view.missing_points),
    })}</p>
}

function FreezeSum({ label, from, to }: { label: string; from: number; to: number }) {
  return (
    <div className="freeze-sum">
      <span>{label}</span>
      <b>{from} <i aria-hidden="true">→</i><span className="visually-hidden">станет</span> {to}</b>
    </div>
  )
}

function FreezeConfirm({ view, onClose }: { view: Of<'freeze_purchase'>; onClose: () => void }) {
  const { purchase, pending, disabled } = useFreezePurchase(view, onClose)
  return (
    <>
      <FreezeSum label={t('app.stats.freezes')} from={view.freezes} to={view.freezes + 1} />
      <FreezeSum label={t('app.stats.freeze_points')} from={view.available_points} to={view.available_points - view.price} />
      <p className="freeze-cap">
        {t('app.stats.freeze_cap', { max: genitiveCounts[view.capacity] ?? view.capacity }).split('\n')
          .map((line, i) => <Fragment key={i}>{i > 0 && <br />}{line}</Fragment>)}
      </p>
      <button type="button" className="freeze-buy" disabled={disabled} onClick={purchase}>
        {pending ? t('app.stats.freeze_buying')
          : t('app.stats.freeze_buy', { price: view.price, unit: plural('app.stats.freeze_buy_unit', view.price) })}
      </button>
      <button type="button" className="freeze-cancel" disabled={disabled} onClick={onClose}>{t('app.stats.freeze_cancel')}</button>
    </>
  )
}

/** Окно покупки. */
function FreezeDialog({ view, onClose }: { view: Of<'freeze_purchase'>; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const close = () => dialog.current && closeDialog(dialog.current)
  useEffect(() => {
    const node = dialog.current
    if (node) openDialog(node)
  }, [])
  return (
    <dialog ref={dialog} className="freeze-dialog" aria-labelledby="freeze-dialog-title" onClose={onClose}
      onClick={event => { if (event.target === event.currentTarget) close() }}>
      {/* Обёртка закрывает весь диалог: щелчок по самому `dialog` — это щелчок по фону. */}
      <div>
        <div className="freeze-top">
          <span className="freeze-ic"><Snowflake /></span>
          <h2 id="freeze-dialog-title">{t(view.buy ? 'app.stats.freeze_ask' : 'app.stats.freeze_name')}</h2>
          <p>{t('app.stats.freeze_hint')}</p>
        </div>
        <div className="freeze-body">
          {view.buy ? <FreezeConfirm view={view} onClose={close} /> : <>
            <FreezeBlocked view={view} />
            <button type="button" className="freeze-cancel" onClick={close}>{t('app.stats.freeze_ok')}</button>
          </>}
        </div>
      </div>
    </dialog>
  )
}

/** Запас заморозок. Нажатие на весь блок открывает покупку. */
function FreezeTile({ freezes, offer }: { freezes: number; offer?: Of<'freeze_purchase'> }) {
  const env = useEnv()
  const [open, setOpen] = useState(false)
  // Нет предложения (старый сервер или битые данные) — остаётся обычный показатель.
  if (!offer) return <div className="m"><small>{t('app.stats.freezes')}</small><b>❄️ {freezes}</b></div>
  return (
    <>
      <button type="button" className="m freeze-tile" aria-haspopup="dialog" disabled={env.disabled} onClick={() => setOpen(true)}>
        <span>
          <small>{t('app.stats.freezes')}</small>
          <b aria-hidden="true">❄️ {freezes}<i className="of">/{offer.capacity}</i></b>
          <span className="visually-hidden">{freezes} из {offer.capacity}</span>
        </span>
        <span className="visually-hidden">Купить заморозку</span>
        <svg className="freeze-plus" aria-hidden="true" width="26" height="26" viewBox="0 0 26 26">
          <circle cx="13" cy="13" r="13" fill="#e3194b" />
          <path d="M13 7.5v11M7.5 13h11" stroke="#fff" strokeWidth="2.6" strokeLinecap="round" />
        </svg>
      </button>
      {open && <FreezeDialog view={offer} onClose={() => setOpen(false)} />}
    </>
  )
}

export function PointsView({ view }: { view: Of<'points'> }) {
  const reached = view.ladder.filter(step => view.points >= step.from).length
  const offer = viewOf({ view: view.freeze })
  return (
    <section className="card">
      <h2>{t('app.stats.points_title')}</h2>
      <div className="big-n"><b>{view.points}</b><span>· {view.status}</span></div>
      {view.ladder.length > 0 && (
        <div className="ladder" style={{ gridTemplateColumns: `repeat(${view.ladder.length}, minmax(0, 1fr))` }}>
          {view.ladder.map((step, i) => (
            <span key={i} className={i < reached ? 'ok' : i === reached ? 'cur' : undefined}><i />{step.title}</span>
          ))}
        </div>
      )}
      {view.next_hint && <p className="hint">{view.next_hint}</p>}
      <div className="ms">
        <div className="m"><small>{t('app.stats.streak')}</small><b>🔥 {view.streak}</b></div>
        <div className="m"><small>{t('app.stats.best')}</small><b>{view.best}</b></div>
        <FreezeTile freezes={view.freezes} offer={offer?.type === 'freeze_purchase' ? offer : undefined} />
      </div>
      <div className="acts"><ActionButton action={view.calendar} className="b" /></div>
    </section>
  )
}

export function PlatesView({ view }: { view: Of<'plates'> }) {
  return (
    <section className="card">
      <h2>{view.title}</h2>
      <p>{view.text}</p>
      <div className="stack">
        {view.rows.map((row, i) => (
          <div className="stk" key={i}>
            <i className="stk-ic" aria-hidden="true">{row.emoji}</i>
            <span>{row.title}<small>{t('app.stats.plates_row', { done: row.done, total: row.total })}</small></span>
            <WeekBell done={row.done} total={row.total} />
          </div>
        ))}
      </div>
    </section>
  )
}

export function DonutsView({ view }: { view: Of<'donuts'> }) {
  return (
    <section className="card">
      <h2>{view.title}</h2>
      <p>{view.text}</p>
      <div className="donuts">
        {view.items.map((item, i) => {
          const percent = Math.max(0, Math.min(100, Math.round(item.percent)))
          return (
            <span key={i}>
              <svg viewBox="0 0 70 70" role="img" aria-label={`${item.label}: ${percent}%`}>
                <circle cx="35" cy="35" r="28" fill="none" stroke="var(--line)" strokeWidth="8" />
                <circle cx="35" cy="35" r="28" fill="none" stroke="#e3194b" strokeWidth="8" strokeLinecap="round"
                  strokeDasharray={`${(percent * 175.9) / 100} 175.9`} transform="rotate(-90 35 35)" />
                <text x="35" y="40" textAnchor="middle">{percent}<tspan dx="1">%</tspan></text>
              </svg>
              {item.label}
            </span>
          )
        })}
      </div>
    </section>
  )
}

export function ExplainView({ view }: { view: Of<'explain'> }) {
  return (
    <details className="how">
      <summary>{view.title}
        <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round"><path d="M6 9l6 6 6-6" /></svg>
      </summary>
      <p>{view.text}</p>
    </details>
  )
}

export function MedalView({ view }: { view: Of<'medal'> }) {
  const open = Boolean(view.unlocked)
  const ribbon = open ? ['#e3194b', '#2b2527'] : ['var(--line)', 'var(--line)']
  return (
    <div className={`md${open ? '' : ' lock'}`}>
      <svg aria-hidden="true" viewBox="0 0 96 112">
        <polygon points="26,0 46,0 58,52 38,52" fill={ribbon[0]} />
        <polygon points="70,0 50,0 38,52 58,52" fill={ribbon[1]} />
        <circle cx="48" cy="74" r="34" fill={open ? '#2b2527' : 'var(--tile)'} />
        <circle cx="48" cy="74" r="27" fill="none" stroke={open ? '#e3194b' : 'var(--line)'} strokeWidth="2.5" strokeDasharray={open ? '0' : '4 4'} />
        <text x="48" y="84" textAnchor="middle" fontSize="28">{open ? view.icon : '🔒'}</text>
      </svg>
      <b>{view.title}</b>
      <small>{open ? t('app.ach.opened_on', { date: view.unlocked ?? '' }) : view.condition}</small>
    </div>
  )
}

