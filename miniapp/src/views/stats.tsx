import type { View } from '../api'
import { ActionButton, HalfBarbell } from './parts'

type Of<T extends View['type']> = Extract<View, { type: T }>

export function PointsView({ view }: { view: Of<'points'> }) {
  const reached = view.ladder.filter(step => view.points >= step.from).length
  return (
    <section className="card">
      <h2>Очки</h2>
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
        <div className="m"><small>Серия</small><b>🔥 {view.streak}</b></div>
        <div className="m"><small>Лучшая</small><b>{view.best}</b></div>
        <div className="m"><small>Заморозки</small><b>❄️ {view.freezes}</b></div>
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
            <span>{row.emoji} {row.title}<small>{row.done} из {row.total}</small></span>
            <HalfBarbell done={row.done} total={row.total} />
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
      <small>{open ? `Открыто ${view.unlocked}` : view.condition}</small>
    </div>
  )
}

