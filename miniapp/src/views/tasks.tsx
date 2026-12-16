import { useState, type KeyboardEvent, type MouseEvent, type ReactNode } from 'react'
import type { Action, Card, View } from '../api'
import { httpsLink } from '../api'
import { parseTime, windowLabel, windowSegments } from '../format'
import { useEnv } from './context'
import { ActionButton, Check, DifficultyTag, HalfBarbell, LevelTag } from './parts'

type Of<T extends View['type']> = Extract<View, { type: T }>

export function TaskView({ view }: { view: Of<'task'> }) {
  const prep = view.prep
  return (
    <section className={`tc${view.is_new ? ' newl' : ''}`}>
      <div className="th">
        <span className="em" aria-hidden="true">{view.emoji}</span>
        <div><small>{view.direction}</small><h2>{view.title}</h2></div>
      </div>
      <div className="tags">
        <LevelTag level={view.level} /><DifficultyTag value={view.difficulty} />
        {view.is_new && <span className="newb">Новый уровень</span>}
      </div>
      {view.text && <p>{view.text}</p>}
      {view.week_total !== undefined && view.week_total > 0 && (
        <div className="wkp">
          <span>Эта неделя<b>{view.week_done ?? 0} / {view.week_total}</b></span>
          <HalfBarbell done={view.week_done ?? 0} total={view.week_total} />
        </div>
      )}
      {(view.goal || view.checkpoint_weeks !== undefined || view.scheduled) && (
        <div className="facts">
          {view.goal && <span>Цель <b>{view.goal}</b></span>}
          {view.checkpoint_weeks !== undefined && <span>🏁 До чек-поинта <b>{view.checkpoint_weeks} нед.</b></span>}
          {view.scheduled && <span>📅 <b>{view.scheduled}</b></span>}
        </div>
      )}
      {(prep?.action || view.primary || view.about) && (
        <div className="acts">
          {prep && (prep.action || prep.state === 'done') && (
            prep.state === 'done'
              ? <span className="b prep ok"><Check />Подготовка</span>
              : <ActionButton action={prep.action} className="b prep" title={prep.text}>
                🎁 Подготовка{prep.points > 0 && <em>+{prep.points}</em>}
              </ActionButton>
          )}
          <ActionButton action={view.primary} className="b bp" />
          <ActionButton action={view.about} className="b" />
        </div>
      )}
    </section>
  )
}

export function TaskWhatView({ view }: { view: Of<'task_what'> }) {
  const from = parseTime(view.window?.from)
  const to = parseTime(view.window?.to)
  const window = from !== undefined && to !== undefined && from !== to ? { from, to } : undefined
  const night = [{ left: 0, width: 25 }, { left: 91.7, width: 8.3 }]
  const segments = window ? windowSegments(window.from, window.to) : []
  return (
    <section className="blk">
      <div className="k"><i>🎯</i>Что делаем</div>
      <p className="big2">{view.text}</p>
      {window && <>
        <div className="day24" aria-hidden="true">
          {night.map((n, i) => <span className="night" key={i} style={{ left: `${n.left}%`, width: `${n.width}%` }} />)}
          {segments.map((s, i) => (
            <span className="win" key={i} style={{ left: `${s.left}%`, width: `${s.width}%` }}>{i === 0 ? windowLabel(window.from, window.to) : ''}</span>
          ))}
        </div>
        <div className="ticks" aria-hidden="true"><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></div>
      </>}
      {view.chips.length > 0 && <div className="rules">{view.chips.map((chip, i) => <span key={i}>{chip}</span>)}</div>}
    </section>
  )
}

export function WhyView({ view }: { view: Of<'why'> }) {
  return (
    <section className="why">
      <span className="q2" aria-hidden="true">“</span>
      <div className="k">💡 Зачем</div>
      <p>{view.text}</p>
      {view.detail && <small>{view.detail}</small>}
    </section>
  )
}

function Coupon({ points, kicker, title, text, done, action, emoji, extra }: {
  points?: number
  extra?: Action[]
  emoji?: string
  kicker: string
  title: string
  text: string
  done: boolean
  action?: Of<'prep'>['action']
}) {
  return (
    <section className={`cpn${done ? ' got' : ''}`}>
      <div className="lf">
        {points ? <><b>+{points}</b><small>очков</small></> : <b className="gift">{emoji ?? '🎁'}</b>}
      </div>
      <div className="rt">
        <small>{kicker}</small><h2>{title}</h2><p>{text}</p>
        <div className="cact">
          {done
            ? <span className="stamp ok">Сделано</span>
            : <>
              <ActionButton action={action} className="b bp" />
              {extra?.map((item, i) => <ActionButton key={i} action={item} className="b" />)}
            </>}
        </div>
      </div>
    </section>
  )
}

export function PrepView({ view }: { view: Of<'prep'> }) {
  return <Coupon points={view.points} kicker="Подготовка" title={view.title} text={view.text} done={view.done} action={view.action} />
}

export function CouponsView({ view, card }: { view: Of<'coupons'>; card?: Card }) {
  // «Пропустить» приходит обычным действием карточки; к купону его добавляет фронтенд.
  const extra = view.items.length === 1
    ? card?.actions?.filter(item => item.label && item.action !== view.items[0].action?.action)
    : undefined
  return (
    <>
      {view.items.map((item, i) => (
        <Coupon key={i} emoji={item.emoji} points={item.points} kicker={`${item.emoji} ${item.task}`} title={item.title}
          text={item.text} done={item.done} action={item.action} extra={extra} />
      ))}
    </>
  )
}

const kindEmoji: Record<string, string> = { post: '📝', video: '▶', podcast: '🎧', card: '🗂', template: '🧾' }
const notReady: Record<string, string> = { post: 'Пост ещё не готов', video: 'Видео ещё не готово' }

/** Ссылка, если есть url, иначе нажимаемый блок: внутри допустим блочный контент. */
function Pressable({ url, className, onActivate, interactive, expanded, children }: {
  url?: string
  className: string
  onActivate: () => void
  interactive: boolean
  expanded?: boolean
  children: ReactNode
}) {
  if (url) {
    return <a href={url} className={className} target="_blank" rel="noopener noreferrer"
      onClick={(event: MouseEvent) => { event.preventDefault(); onActivate() }}>{children}</a>
  }
  if (!interactive) return <div className={className}>{children}</div>
  return (
    <div className={className} role="button" tabIndex={0} aria-expanded={expanded}
      onClick={onActivate}
      onKeyDown={(event: KeyboardEvent) => {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onActivate() }
      }}>{children}</div>
  )
}

export function MaterialView({ view }: { view: Of<'material'> }) {
  const env = useEnv()
  const [open, setOpen] = useState(false)
  const emoji = kindEmoji[view.kind] ?? '📝'
  const study = view.study
  const url = view.url ? httpsLink(view.url) : undefined
  const studied = view.studied || Boolean(study && env.studied.has(study.action ?? ''))

  if (!view.ready) {
    return (
      <div className="soon">
        <span className="lk" aria-hidden="true">{emoji}</span>
        <div><b>{view.title}</b>{notReady[view.kind] ?? 'Материал ещё не готов'}</div>
      </div>
    )
  }

  function activate() {
    if (url) env.onExternal(url)
    else if (view.text) setOpen(value => !value)
    if (study?.action !== undefined && !studied) env.onStudy(study.action)
  }

  const interactive = Boolean(url || view.text || study)

  if (view.kind === 'video' || (view.kind === 'podcast' && url)) {
    return (
      <Pressable url={url} className="aud" onActivate={activate} interactive={interactive} expanded={!url && view.text ? open : undefined}>
        <span className="play" aria-hidden="true">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="#ffffff"><path d="M8 5.5v13a1 1 0 0 0 1.5.86l11-6.5a1 1 0 0 0 0-1.72l-11-6.5A1 1 0 0 0 8 5.5z" /></svg>
        </span>
        <div>
          {view.source && (
            <small className="yt">
              {/youtube/i.test(view.source) && <svg width="14" height="10" viewBox="0 0 28 20" aria-hidden="true"><rect width="28" height="20" rx="6" fill="#ff0033" /><path d="M11 5.5v9l8-4.5z" fill="#fff" /></svg>}
              {' '}{view.source}
            </small>
          )}
          <b>{view.is_new && <span className="newb mini-new">Новое</span>}{view.title}</b>
          {view.text && <span className="sub">{view.text}</span>}
          <span className="wave" aria-hidden="true">
            {Array.from({ length: 20 }, (_, i) => (
              <i key={i} className={studied || i < 9 ? 'p' : undefined}
                style={{ height: 7 + ((i * 7) % 15), animationDelay: `${(i * 0.07).toFixed(2)}s` }} />
            ))}
          </span>
          <em><span>{studied ? 'Изучено' : view.meta}</span><span>{url ? (/youtube/i.test(view.source ?? '') ? 'Смотреть на YouTube ↗' : 'Открыть ↗') : ''}</span></em>
        </div>
      </Pressable>
    )
  }

  return (
    <Pressable url={url} className={`mat${studied ? ' read' : ''}${open ? ' open' : ''}`} onActivate={activate}
      interactive={interactive} expanded={!url && view.text ? open : undefined}>
      <span className="th" aria-hidden="true">{emoji}</span>
      <div>
        {(view.meta || view.source) && <small>{view.meta ?? view.source}</small>}
        <b>{view.is_new && <span className="newb mini-new">Новое</span>}{view.title}</b>
        {view.text && <p className={url ? undefined : 'fold'}>{view.text}</p>}
        {study && !studied && <span className="pts3">Изучить</span>}
      </div>
      {studied && <span className="stamp ok">Изучено</span>}
    </Pressable>
  )
}

export function HeadingView({ view }: { view: Of<'heading'> }) {
  return <div className="sec" role="heading" aria-level={2}>{view.text}</div>
}
