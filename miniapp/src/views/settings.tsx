import { Fragment, useMemo, useState, type FormEvent, type ReactNode } from 'react'
import type { Action, Card, View } from '../api'
import { dialArc, formatTime, goalYear, parseTime, polar, stepTime, zoneLabel, zoneName, zoneOffset, zoneTime } from '../format'
import { Icon } from '../icons'
import { ActionButton, Check, ClockFace, DifficultyTag, LevelTag } from './parts'
import { useActivate, useEnv, actionBlocked } from './context'

type Of<T extends View['type']> = Extract<View, { type: T }>

/** Оболочка формы: на «Настройках» — блок `.setg` с подписью, в онбординге — обычная карточка. */
export function FormShell({ card, icon, title, extra, bareActions, children }: {
  card: Card
  icon: string
  title: string
  extra?: ReactNode
  /** Действия карточки уже нарисованы самим `view` (режим, напоминания): дубль кнопками не нужен. */
  bareActions?: boolean
  children: ReactNode
}) {
  const env = useEnv()
  const settings = env.page === 'settings'
  const actions = bareActions ? [] : card.actions?.filter(a => a.label) ?? []
  return (
    <section className={settings ? 'setg' : 'card'}>
      {settings && <div className="k"><i aria-hidden="true">{icon}</i>{card.title?.trim() || title}{extra}</div>}
      {children}
      {actions.length > 0 && <div className="acts">{actions.map((a, i) => <ActionButton key={i} action={a} className={`b${a.primary ? ' bp' : ''}${a.selected ? ' sel' : ''}`} />)}</div>}
    </section>
  )
}

function Sun() {
  return (
    <svg aria-hidden="true" viewBox="0 0 84 84">
      <g className="rays">
        {Array.from({ length: 8 }, (_, i) => {
          const a = polar(42, 42, 29, i * 45)
          const b = polar(42, 42, 38, i * 45)
          return <line key={i} x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke="#f59e1b" strokeWidth="5" strokeLinecap="round" />
        })}
      </g>
      <circle cx="42" cy="42" r="20" fill="#ffb627" /><circle cx="35" cy="36" r="5" fill="#ffd56b" />
    </svg>
  )
}

const sparkle = 'M0 -6 L1.6 -1.6 L6 0 L1.6 1.6 L0 6 L-1.6 1.6 L-6 0 L-1.6 -1.6Z'

function Moon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 84 84">
      <circle cx="38" cy="44" r="23" fill="#f4eeee" /><circle cx="50" cy="35" r="20" fill="#2b2527" />
      <circle cx="27" cy="50" r="3" fill="#d9cfd1" /><circle cx="34" cy="60" r="2" fill="#d9cfd1" />
      <g transform="translate(74 12)"><path className="tw" d={sparkle} fill="#ffd56b" /></g>
      <g transform="translate(68 56) scale(.7)"><path className="tw d1" d={sparkle} fill="#ffffff" /></g>
      <g transform="translate(86 38) scale(.55)"><path className="tw d2" d={sparkle} fill="#ffffff" /></g>
    </svg>
  )
}

export function ModeView({ view, card }: { view: Of<'mode'>; card: Card }) {
  const env = useEnv()
  const activate = useActivate()
  const options = [
    { key: 'morning', action: view.morning, label: 'Утром', hint: view.hint_morning, cls: 'sun', art: <Sun /> },
    { key: 'evening', action: view.evening, label: 'Вечером', hint: view.hint_evening, cls: 'moon', art: <Moon /> },
  ] as const
  return (
    <FormShell card={card} icon="🕗" title="Когда отмечать день" bareActions>
      <div className={`dn${env.page === 'settings' ? ' sm' : ''}`} role="radiogroup" aria-label="Когда получать чек-лист">
        {options.map(option => {
          const on = view.value === option.key
          return (
            <button type="button" key={option.key} className={`${option.cls}${on ? ' on' : ''}`} role="radio" aria-checked={on}
              disabled={actionBlocked(option.action, env.disabled)} onClick={() => { if (!on) activate(option.action) }}>
              {option.art}
              {on && <span className="ck"><Check /></span>}
              <b>{option.label}</b><small>{option.hint}</small>
            </button>
          )
        })}
      </div>
      {env.page !== 'settings' && card.text && <p className="hint">{card.text}</p>}
    </FormShell>
  )
}

function Dial({ minutes, from, to }: { minutes: number; from: number; to: number }) {
  const small = useEnv().page === 'settings'
  const ticks = Array.from({ length: 48 }, (_, i) => {
    const major = i % 6 === 0
    const a = polar(116, 116, major ? 90 : 96, i * 7.5)
    const b = polar(116, 116, 101, i * 7.5)
    return { i, major, a, b }
  })
  const angle = (minutes / 1440) * 360
  return (
    <div className={`dial${small ? ' sm' : ''}`} aria-hidden="true">
      <svg viewBox="0 0 232 232">
        <circle cx="116" cy="116" r="104" fill="var(--tile)" />
        <circle cx="116" cy="116" r="78" fill="var(--p)" />
        <path d={dialArc(from, to)} fill="none" stroke="#e3194b" strokeOpacity=".22" strokeWidth="22" strokeLinecap="round" />
        {ticks.map(t => (
          <line key={t.i} x1={t.a.x} y1={t.a.y} x2={t.b.x} y2={t.b.y} stroke="var(--mu)"
            strokeOpacity={t.major ? 1 : 0.45} strokeWidth={t.major ? 2 : 1.2} strokeLinecap="round" />
        ))}
        {[0, 3, 6, 9, 12, 15, 18, 21].map(h => {
          const p = polar(116, 116, 64, h * 15)
          return <text key={h} x={p.x} y={p.y + 4.5} textAnchor="middle" fontFamily="Manrope Variable, Manrope, sans-serif" fontSize="13" fontWeight="800" fill="var(--mu)">{h}</text>
        })}
        <g transform={`rotate(${angle} 116 116)`}>
          <g className="hand" style={{ ['--from' as string]: `${-angle}deg` }}>
            <line x1="116" y1="116" x2="116" y2="24" stroke="#e3194b" strokeWidth="4" strokeLinecap="round" />
            <circle cx="116" cy="25" r="10" fill="#e3194b" /><circle cx="116" cy="25" r="4" fill="#ffffff" />
          </g>
        </g>
        <circle cx="116" cy="116" r="9" fill="var(--ink)" /><circle cx="116" cy="116" r="3" fill="#e3194b" />
      </svg>
    </div>
  )
}

export function TimeView({ view, card }: { view: Of<'time'>; card: Card }) {
  const env = useEnv()
  const [value, setValue] = useState(() => (parseTime(view.field.value ?? view.value) !== undefined ? (view.field.value ?? view.value) : view.value))
  const minutes = parseTime(value) ?? 0
  const from = parseTime(view.from) ?? 0
  const to = parseTime(view.to) ?? 1439
  function submit(event: FormEvent) {
    event.preventDefault()
    if (!env.disabled) env.onAction(view.field.action, formatTime(minutes))
  }
  return (
    <FormShell card={card} icon="⏰" title="Время чек-листа" extra={<em>{view.from}–{view.to}</em>}>
      <Dial minutes={minutes} from={from} to={to} />
      <div className="tm">
        <button type="button" aria-label="На 15 минут раньше" disabled={env.disabled} onClick={() => setValue(stepTime(value, -15, view.from, view.to))}>−</button>
        <b>{formatTime(minutes)}</b>
        <button type="button" aria-label="На 15 минут позже" disabled={env.disabled} onClick={() => setValue(stepTime(value, 15, view.from, view.to))}>+</button>
      </div>
      {env.page !== 'settings' && <p className="hint center">Красная дуга — время, когда можно получать чек-лист.</p>}
      <form onSubmit={submit} className="acts">
        <button type="submit" className="b bp" disabled={env.disabled}>{view.field.submit}</button>
      </form>
    </FormShell>
  )
}

const presetZones = ['Europe/Kaliningrad', 'Europe/Moscow', 'Asia/Yekaterinburg', 'Asia/Novosibirsk']

function detectZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined
  } catch {
    return undefined
  }
}

function allZones(): string[] {
  try {
    return (Intl as unknown as { supportedValuesOf?: (key: string) => string[] }).supportedValuesOf?.('timeZone') ?? []
  } catch {
    return []
  }
}

function minutesIn(zone: string) {
  const time = zoneTime(zone)
  return time ? parseTime(time) : undefined
}

export function TimezoneView({ view, card }: { view: Of<'timezone'>; card: Card }) {
  const env = useEnv()
  const detected = useMemo(detectZone, [])
  const zones = useMemo(allZones, [])
  // В онбординге пояс на сервере — только значение по умолчанию: пользователь его ещё не подтвердил.
  const onboarding = env.page === 'onboarding'
  const saved = onboarding ? undefined : view.value || undefined
  const [selected, setSelected] = useState(view.value ?? '')
  const [manual, setManual] = useState(!saved)
  const [query, setQuery] = useState('')
  const list = presetZones
  const savedLabel = view.label ?? (view.value ? zoneLabel(view.value) : '')
  const savedNow = view.now ?? (view.value ? zoneTime(view.value) : undefined)

  function submit(zone = selected) {
    if (!env.disabled && zone) env.onAction(view.field.action, zone)
  }
  function search(value: string) {
    setQuery(value)
    if (zones.includes(value.trim())) setSelected(value.trim())
  }

  const detectedCard = !saved && (
    <section className="auto">
      <span className="pin" aria-hidden="true"><Icon name="pin" /></span>
      {detected
        ? <div><small>Определили по телефону</small><b>{zoneLabel(detected)}</b><span>Сейчас у вас {zoneTime(detected)}</span></div>
        : view.value
          ? <div><small>По умолчанию</small><b>{savedLabel}</b>{savedNow && <span>Сейчас у вас {savedNow}</span>}</div>
          : <div><small>По телефону</small><b>Не удалось определить</b><span>Выберите пояс вручную</span></div>}
      {detected || view.value
        ? <button type="button" className="ck" aria-label="Подтвердить часовой пояс" disabled={env.disabled}
          onClick={() => submit(detected ?? view.value)}><Check /></button>
        : view.detect && <ActionButton action={view.detect} className="chg" />}
    </section>
  )

  return (
    <>
      {detectedCard}
      <FormShell card={card} icon="🌍" title="Часовой пояс" bareActions>
        {saved && (
          <div className="auto flat">
            <span className="pin" aria-hidden="true"><Icon name="pin" /></span>
            <div><small>Сейчас</small><b>{savedLabel}</b>{savedNow && <span>Сейчас у вас {savedNow}</span>}</div>
            <button type="button" className="chg" aria-expanded={manual} onClick={() => setManual(!manual)}>Изменить</button>
          </div>
        )}
        {manual && (
          <>
            <div className="lbl">{saved ? 'Выберите пояс' : 'Не то? Выберите вручную'}</div>
            <div className="tz">
              {list.map(zone => (
                <button type="button" key={zone} className={zone === selected ? 'on' : undefined} aria-pressed={zone === selected}
                  onClick={() => setSelected(zone)}>
                  <ClockFace minutes={minutesIn(zone)} />
                  <span>{zoneName(zone)}<small>{zoneOffset(zone)}{onboarding && zone === view.value ? ' · по умолчанию' : ''}</small></span>
                  <b>{zoneTime(zone)}</b>
                </button>
              ))}
            </div>
            <label className="f visually-hidden-label">
              <span className="visually-hidden">{view.field.label}</span>
              <input className="inp" list="zones" placeholder="Найти город или часовой пояс" value={query} autoComplete="off"
                autoCapitalize="off" spellCheck={false} onChange={event => search(event.target.value)} />
              <datalist id="zones">{zones.map(zone => <option key={zone} value={zone} />)}</datalist>
            </label>
            <form className="acts" onSubmit={(event: FormEvent) => { event.preventDefault(); submit() }}>
              <button type="submit" className="b bp" disabled={env.disabled || !selected}>{view.field.submit}</button>
            </form>
          </>
        )}
      </FormShell>
    </>
  )
}

export function RemindersView({ view, card }: { view: Of<'reminders'>; card: Card }) {
  const env = useEnv()
  const activate = useActivate()
  return (
    <FormShell card={card} icon="🔔" title="Напоминания" bareActions>
      <div className="rem">
        <span className="bell" aria-hidden="true"><Icon name="bell" /></span>
        <div><b>{view.enabled ? 'Включены' : 'Выключены'}</b><small>{view.text}</small></div>
        <button type="button" className={`sw${view.enabled ? '' : ' off'}`} role="switch" aria-checked={view.enabled} aria-label="Напоминания"
          disabled={actionBlocked(view.toggle, env.disabled)} onClick={() => activate(view.toggle)} />
      </div>
    </FormShell>
  )
}

const goalChips = ['🏃 Пробежать 10 км', '😴 Высыпаться', '⚡ Больше энергии', '💪 Подтянуться 10 раз']

export function GoalView({ view, card, bare }: { view: Of<'goal'>; card: Card; bare?: boolean }) {
  const env = useEnv()
  const saved = view.value?.trim() || ''
  const [text, setText] = useState(view.field.value ?? saved)
  const [editing, setEditing] = useState(!saved)
  const settings = env.page === 'settings'
  const shown = editing ? text : saved
  function submit(event: FormEvent) {
    event.preventDefault()
    if (!env.disabled) env.onAction(view.field.action, text.trim())
  }
  const preview = view.style === 'bib'
    ? (
      <div className={`bib${settings ? ' sm' : ''}`} aria-label="Стартовый номер с целью">
        <i className="pin p1" /><i className="pin p2" /><i className="pin p3" /><i className="pin p4" />
        {saved && !editing && <button type="button" className="ed" aria-label="Изменить цель" onClick={() => setEditing(true)}><Icon name="edit" /></button>}
        <div className="tl">{view.label}</div>
        <div className="no">{goalYear()}</div>
        <div className="gl">{shown || '…'}</div>
      </div>
    )
    : (
      <button type="button" className="note" onClick={() => setEditing(true)} disabled={editing}>
        <small>{view.label}</small>
        <b>{shown || '…'}</b>
        {saved && !editing && <span>Нажми, чтобы изменить</span>}
      </button>
    )
  const Wrap = bare ? Fragment : FormShell
  const wrapProps = bare ? {} : { card, icon: '🏁', title: 'Цели' }
  return (
    <Wrap {...(wrapProps as { card: Card; icon: string; title: string })}>
      {preview}
      {editing && (
        <form className="goal-form" onSubmit={submit}>
          <label className="f">{view.field.label}
            <input className="inp" value={text} placeholder={view.field.placeholder} autoComplete="off" disabled={env.disabled}
              onChange={event => setText(event.target.value)} />
          </label>
          {view.style === 'bib' && !saved && (
            <div className="chips">
              {goalChips.map(chip => <button type="button" key={chip} className="chip" onClick={() => setText(chip.replace(/^\S+\s/, ''))}>{chip}</button>)}
            </div>
          )}
          <div className="acts">
            <button type="submit" className="b bp" disabled={env.disabled}>{view.field.submit}</button>
            <ActionButton action={view.skip} className="b wide" />
          </div>
        </form>
      )}
    </Wrap>
  )
}

export function SetupView({ view, card }: { view: Of<'setup'>; card: Card }) {
  const env = useEnv()
  const activate = useActivate()
  const open = view.state === 'open'
  return (
    <section className={`tk${open ? ' open' : view.state === 'done' ? ' set' : ''}`}>
      <div className="th">
        <span className="em" aria-hidden="true">{view.emoji}</span>
        <div><small>{view.direction}</small><h2>{view.title}</h2></div>
        <span className="chev"><Icon name="chevron" /></span>
      </div>
      {open && <div className="tags"><LevelTag level={view.level} /><DifficultyTag value={view.difficulty} /></div>}
      {view.state === 'done' && view.summary && <div className="sum">{view.summary}</div>}
      {open && (view.text ?? (view.step ? undefined : card.text)) && <p>{view.text ?? card.text}</p>}
      {open && <SetupBody card={card} view={view} />}
      {view.state === 'done' && (
        view.open
          ? <button type="button" className="b bp" disabled={actionBlocked(view.open, env.disabled)} onClick={() => activate(view.open!)}><Check />Задание настроено</button>
          : <div className="b bp static"><Check />Задание настроено</div>
      )}
      {view.state === 'closed' && view.open && (
        <ActionButton action={view.open} className="b wide" />
      )}
    </section>
  )
}

const weekdayLabels = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']

/** Частота и дни: сегмент чисел и кружки дней из обычных действий карточки, как в макете OnbTasks. */
function SetupChoices({ view, actions }: { view: Of<'setup'>; actions: Action[] }) {
  const env = useEnv()
  const activate = useActivate()
  const press = (item: Action) => () => activate(item)
  const frequency = view.step === 'frequency'
  const choices = actions.filter(item => (frequency ? /^\d+$/.test(item.label) : weekdayLabels.includes(item.label)))
  const rest = actions.filter(item => !choices.includes(item) && !item.primary)
  const primary = actions.filter(item => item.primary)
  return (
    <>
      <div className="grp">
        <div className="lbl">{frequency ? 'Сколько раз в неделю' : 'В какие дни'}
          {frequency && view.target !== undefined && <em>цель уровня — {view.target}</em>}
          {!frequency && view.note && <em>{view.note.replace(/^Выберите /, '').replace(/\sдн\.$/, '')}</em>}
        </div>
        {frequency
          ? (
            <div className="seg">
              {choices.map((item, i) => (
                <button type="button" key={i} className={item.selected ? 'sel' : undefined} aria-pressed={item.selected ?? false}
                  disabled={actionBlocked(item, env.disabled)} onClick={press(item)}>{item.label}</button>
              ))}
            </div>
          )
          : (
            <div className="plates">
              {choices.map((item, i) => (
                <button type="button" key={i} className={item.selected ? 'sel' : undefined} aria-pressed={item.selected ?? false}
                  disabled={actionBlocked(item, env.disabled)} onClick={press(item)}>{item.label}</button>
              ))}
            </div>
          )}
      </div>
      {rest.map((item, i) => (
        <button type="button" key={i} className="ghost" disabled={actionBlocked(item, env.disabled)} onClick={press(item)}>{item.label}</button>
      ))}
      {primary.map((item, i) => (
        <button type="button" key={i} className="b bp" disabled={actionBlocked(item, env.disabled)} onClick={press(item)}>{item.label}</button>
      ))}
    </>
  )
}

function SetupBody({ card, view }: { card: Card; view: Of<'setup'> }) {
  const env = useEnv()
  const activate = useActivate()
  const [value, setValue] = useState(card.field?.value ?? '')
  const field = card.field
  const options: string[] = field?.options?.length ? [...new Set(field.options)] : []
  function submit(event: FormEvent) {
    event.preventDefault()
    if (field && !env.disabled) env.onAction(field.action, value)
  }
  if ((view.step === 'frequency' || view.step === 'days') && card.actions?.length) {
    return <SetupChoices view={view} actions={card.actions} />
  }
  return (
    <>
      {card.actions?.some(a => !a.primary) && (
        <div className="grp">
          <div className="acts">
            {card.actions.filter(a => !a.primary).map((a, i) => (
              <button type="button" key={i} className={`b${a.selected ? ' sel' : ''}`} aria-pressed={a.selected}
                disabled={actionBlocked(a, env.disabled)} onClick={() => activate(a)}>{a.selected && <Check />}{a.label}</button>
            ))}
          </div>
        </div>
      )}
      {field && (
        <form className="grp" onSubmit={submit}>
          <label className="f">{field.label}
            {options.length
              ? <select className="inp" value={value} disabled={env.disabled} onChange={event => setValue(event.target.value)}>
                <option value="" disabled>{field.placeholder || 'Выберите вариант'}</option>
                {options.map(option => <option key={option} value={option}>{option}</option>)}
              </select>
              : <input className="inp" type={field.type === 'timezone' ? 'text' : field.type} value={value} placeholder={field.placeholder}
                autoComplete="off" disabled={env.disabled} onChange={event => setValue(event.target.value)} />}
          </label>
          <button type="submit" className="b bp" disabled={env.disabled}>{field.submit}</button>
        </form>
      )}
      {card.actions?.filter(a => a.primary).map((a: Action, i) => (
        <button type="button" key={i} className="b bp" disabled={actionBlocked(a, env.disabled)} onClick={() => activate(a)}>{a.label}</button>
      ))}
    </>
  )
}

export function FinishView({ view }: { view: Of<'finish'> }) {
  return (
    <>
      <section className="wod" aria-label="Твой план">
        <span className="chalk" aria-hidden="true">GO</span>
        <div className="hd"><b>Твой план</b><small>НЕДЕЛЯ 1</small></div>
        {view.plan.map((row, i) => (
          <div className="row" key={i}><span className="e" aria-hidden="true">{row.emoji}</span><div>{row.text}</div></div>
        ))}
      </section>
      <ActionButton action={view.start} className="big">{view.start.label}<Icon name="arrow" className="big-arrow" /></ActionButton>
    </>
  )
}

