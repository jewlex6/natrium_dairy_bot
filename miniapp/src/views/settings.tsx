import { Fragment, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from 'react'
import type { Action, Card, View } from '../api'
import { dialArc, goalYear, normalizeTimeInput, parseTime, polar, snapToWindow, stepTime, timeInWindow, windowHours, zoneLabel, zoneName, zoneOffset, zoneTime } from '../format'
import { Icon } from '../icons'
import { ActionButton, Check, ClockFace, DifficultyTag, LevelTag } from './parts'
import { useActivate, useEnv, actionBlocked } from './context'
import { t } from '../texts'
import { serverZone } from '../zones'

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
  const onboarding = env.page === 'onboarding'
  const [picked, setPicked] = useState<'morning' | 'evening'>(view.value === 'evening' ? 'evening' : 'morning')
  const options = [
    { key: 'morning', action: view.morning, label: t('app.settings.morning'), hint: view.hint_morning, cls: 'sun', art: <Sun /> },
    { key: 'evening', action: view.evening, label: t('app.settings.evening'), hint: view.hint_evening, cls: 'moon', art: <Moon /> },
  ] as const
  const current = onboarding ? picked : view.value
  const chosen = options.find(option => option.key === current) ?? options[0]
  return (
    <FormShell card={card} icon="🕗" title={t('app.settings.mode_title')} bareActions>
      <div className={`dn${env.page === 'settings' ? ' sm' : ''}`} role="radiogroup" aria-label="Когда получать чек-лист">
        {options.map(option => {
          const on = current === option.key
          return (
            <button type="button" key={option.key} className={`${option.cls}${on ? ' on' : ''}`} role="radio" aria-checked={on}
              disabled={actionBlocked(option.action, env.disabled)}
              onClick={() => { if (onboarding) setPicked(option.key); else if (!on) activate(option.action) }}>
              {option.art}
              {on && <span className="ck"><Check /></span>}
              <b>{option.label}</b><small>{option.hint}</small>
            </button>
          )
        })}
      </div>
      {env.page !== 'settings' && card.text && <p className="hint">{card.text}</p>}
      {onboarding && (
        <div className="acts">
          <button type="button" className="b bp" disabled={actionBlocked(chosen.action, env.disabled)} onClick={() => activate(chosen.action)}>{t('app.settings.next')}</button>
        </div>
      )}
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

const ROW = 40

type WheelItem = { value: number; label: string; muted?: boolean }

/** Барабан со scroll-snap: значение фиксируется по окончании прокрутки. */
function Wheel({ items, value, label, disabled, onCommit }: {
  items: WheelItem[]
  value: number
  label: string
  disabled: boolean
  onCommit: (value: number) => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  const timer = useRef<number | undefined>(undefined)
  const realign = useRef<number | undefined>(undefined)
  const own = useRef<number | undefined>(undefined)
  const busy = useRef(false)
  const latest = useRef({ items, value, onCommit })
  latest.current = { items, value, onCommit }
  const index = Math.max(0, items.findIndex(item => item.value === value))
  const reduced = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches

  function place() {
    const el = ref.current
    if (!el || busy.current || Math.abs(el.scrollTop - index * ROW) <= 1) return
    own.current = index * ROW
    el.scrollTop = index * ROW
  }
  // Без анимации: при открытии и когда значение поменяли снаружи (кнопки ±, прижим к окну).
  useLayoutEffect(place)

  function commit() {
    window.clearTimeout(timer.current)
    busy.current = false
    const el = ref.current
    if (!el) return
    const { items: rows, value: current, onCommit: save } = latest.current
    const row = rows[Math.min(Math.max(Math.round(el.scrollTop / ROW), 0), rows.length - 1)]
    if (row && row.value !== current) save(row.value)
    // Значение могло не измениться (прижато к окну): возвращаем барабан на строку выбранного.
    // Новый жест пользователя отменяет этот возврат, иначе он перебил бы начатую прокрутку.
    window.clearTimeout(realign.current)
    realign.current = window.setTimeout(() => {
      const { items: list, value: now } = latest.current
      const at = Math.max(0, list.findIndex(item => item.value === now))
      if (ref.current && Math.abs(ref.current.scrollTop - at * ROW) > 1) {
        own.current = undefined
        ref.current.scrollTo({ top: at * ROW, behavior: reduced() ? 'auto' : 'smooth' })
      }
    }, 80)
  }
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const end = () => commit()
    el.addEventListener('scrollend', end)
    return () => {
      el.removeEventListener('scrollend', end)
      window.clearTimeout(timer.current)
      window.clearTimeout(realign.current)
    }
  }, [])

  function go(next: number) {
    const row = items[Math.min(Math.max(next, 0), items.length - 1)]
    if (row) onCommit(row.value)
  }
  function key(event: KeyboardEvent) {
    if (disabled) return
    const keys: Record<string, () => void> = {
      ArrowUp: () => go(index + 1), ArrowDown: () => go(index - 1),
      Home: () => go(0), End: () => go(items.length - 1),
    }
    const handler = keys[event.key]
    if (!handler) return
    event.preventDefault()
    handler()
  }
  const current = items[index]
  return (
    <div ref={ref} className="wheel" role="spinbutton" tabIndex={disabled ? -1 : 0} aria-label={label}
      aria-valuemin={items[0]?.value} aria-valuemax={items[items.length - 1]?.value}
      aria-valuenow={current?.value} aria-valuetext={current?.label} aria-disabled={disabled || undefined}
      onKeyDown={key} onScroll={event => {
        // Прокрутку, выставленную самим барабаном, не считаем жестом пользователя.
        if (own.current !== undefined && Math.abs(event.currentTarget.scrollTop - own.current) <= 1) return
        busy.current = true
        window.clearTimeout(realign.current)
        window.clearTimeout(timer.current)
        timer.current = window.setTimeout(commit, 120)
      }}>
      {items.map((item, i) => (
        <div key={item.value} className={`wr${item.muted ? ' mu' : ''}${i === index ? ' on' : ''}`} aria-hidden="true"
          onClick={() => {
            if (disabled) return
            window.clearTimeout(realign.current)
            if (i === index) onCommit(item.value)
            else ref.current?.scrollTo({ top: i * ROW, behavior: reduced() ? 'auto' : 'smooth' })
          }}>{item.label}</div>
      ))}
    </div>
  )
}

export function TimeView({ view, card }: { view: Of<'time'>; card: Card }) {
  const env = useEnv()
  const initial = normalizeTimeInput(view.field.value ?? view.value, view.from, view.to)
    ?? normalizeTimeInput(view.value, view.from, view.to) ?? view.from
  const [value, setValue] = useState(initial)
  const [open, setOpen] = useState(false)
  const hintId = useId()
  const panelId = useId()
  const from = parseTime(view.from) ?? 0
  const to = parseTime(view.to) ?? 1439
  const minutes = parseTime(value) ?? from
  const hour = Math.floor(minutes / 60)
  const minute = minutes % 60
  const hours = useMemo<WheelItem[]>(
    () => windowHours(view.from, view.to).map(h => ({ value: h, label: String(h).padStart(2, '0') })), [view.from, view.to])
  const mins = useMemo<WheelItem[]>(
    () => Array.from({ length: 60 }, (_, m) => ({
      value: m, label: String(m).padStart(2, '0'), muted: !timeInWindow(hour * 60 + m, view.from, view.to),
    })), [hour, view.from, view.to])
  function step(delta: number) {
    setValue(stepTime(value, delta, view.from, view.to))
  }
  function submit(event: FormEvent) {
    event.preventDefault()
    if (!env.disabled) env.onAction(view.field.action, value)
  }
  return (
    <FormShell card={card} icon="⏰" title={t('app.settings.time_title')} extra={<em>{view.from}–{view.to}</em>}>
      <Dial minutes={minutes} from={from} to={to} />
      <form onSubmit={submit} className="time-form">
        <div className="tm">
          <button type="button" aria-label="На 15 минут раньше" disabled={env.disabled} onClick={() => step(-15)}>−</button>
          <button type="button" className="tv" aria-label={`${view.field.label}: ${value}`} aria-expanded={open} aria-controls={panelId}
            aria-describedby={hintId} disabled={env.disabled} onClick={() => setOpen(on => !on)}>{value}</button>
          <button type="button" aria-label="На 15 минут позже" disabled={env.disabled} onClick={() => step(15)}>+</button>
        </div>
        <div id={panelId} hidden={!open}>
          {open && (
            <div className="wheels">
              <i className="band" aria-hidden="true" />
              <Wheel items={hours} value={hour} label="Часы" disabled={env.disabled}
                onCommit={h => setValue(snapToWindow(h, minute, view.from, view.to))} />
              <span className="sep" aria-hidden="true">:</span>
              <Wheel items={mins} value={minute} label="Минуты" disabled={env.disabled}
                onCommit={m => setValue(snapToWindow(hour, m, view.from, view.to))} />
            </div>
          )}
        </div>
        <p className="hint center" id={hintId}>{t('app.settings.time_hint', { first: view.from, last: view.to })}</p>
        <div className="acts">
          <button type="submit" className="b bp" disabled={env.disabled}>{view.field.submit}</button>
        </div>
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

function minutesIn(zone: string) {
  const time = zoneTime(zone)
  return time ? parseTime(time) : undefined
}

export function TimezoneView({ view, card }: { view: Of<'timezone'>; card: Card }) {
  const env = useEnv()
  const detected = useMemo(detectZone, [])
  // Подсказки и проверка — по списку сервера: браузер знает имена, которых сервер не принимает.
  const zones = view.field.options ?? []
  const phone = detected === undefined ? undefined : serverZone(detected, view.field.options, view.aliases)
  /** Пояс телефона определился, но сервер его не знает: выбирают вручную, без ✓ на чужом значении. */
  const unknown = detected !== undefined && phone === undefined
  // В онбординге пояс на сервере — только значение по умолчанию: пользователь его ещё не подтвердил.
  const onboarding = env.page === 'onboarding'
  const saved = onboarding ? undefined : view.value || undefined
  // В онбординге сначала выбран пояс телефона (его показывает верхняя карточка), иначе — пояс с сервера.
  const [selected, setSelected] = useState((onboarding ? (unknown ? '' : phone ?? view.value) : view.value) ?? '')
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
    const zone = serverZone(value.trim(), zones, view.aliases)
    if (zone) setSelected(zone)
  }

  // Верхняя карточка показывает выбранный пояс; на следующий шаг ведёт только подтверждение (✓ или «Сохранить»).
  const source = t(selected === phone ? 'app.settings.zone_detected'
    : selected === view.value ? 'app.settings.zone_default' : 'app.settings.zone_chosen')
  const detectedCard = !saved && (
    <section className="auto" aria-live="polite">
      <span className="pin" aria-hidden="true"><Icon name="pin" /></span>
      {selected
        ? <div><small>{source}</small><b>{zoneLabel(selected)}</b><span>{t('app.settings.zone_now', { time: zoneTime(selected) ?? '' })}</span></div>
        : <div><small>{t('app.settings.zone_phone')}</small><b>{t('app.settings.zone_unknown')}</b><span>{t('app.settings.zone_manual')}</span></div>}
      {selected
        ? <button type="button" className="ck" aria-label={`Подтвердить часовой пояс ${zoneLabel(selected)}`} disabled={env.disabled}
          onClick={() => submit()}><Check /></button>
        : !unknown && view.detect && <ActionButton action={view.detect} className="chg" />}
    </section>
  )

  return (
    <>
      {detectedCard}
      <FormShell card={card} icon="🌍" title={t('app.settings.zone_title')} bareActions>
        {saved && (
          <div className="auto flat">
            <span className="pin" aria-hidden="true"><Icon name="pin" /></span>
            <div><small>{t('app.settings.zone_current')}</small><b>{savedLabel}</b>{savedNow && <span>{t('app.settings.zone_now', { time: savedNow })}</span>}</div>
            <button type="button" className="chg" aria-expanded={manual} onClick={() => setManual(!manual)}>{t('app.settings.zone_change')}</button>
          </div>
        )}
        {manual && (
          <>
            <div className="lbl">{t(saved ? 'app.settings.zone_choose' : 'app.settings.zone_other')}</div>
            <div className="tz">
              {list.map(zone => (
                <button type="button" key={zone} className={zone === selected ? 'on' : undefined} aria-pressed={zone === selected}
                  onClick={() => setSelected(zone)}>
                  <ClockFace minutes={minutesIn(zone)} />
                  <span><span className="tz-city">{zoneName(zone)}</span><small>{zoneOffset(zone)}{onboarding && zone === view.value ? ` ${t('app.settings.zone_default_mark')}` : ''}</small></span>
                  <b>{zoneTime(zone)}</b>
                </button>
              ))}
            </div>
            <label className="f visually-hidden-label">
              <span className="visually-hidden">{view.field.label}</span>
              <input className="inp" list="zones" placeholder={t('app.settings.zone_search')} value={query} autoComplete="off"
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
    <FormShell card={card} icon="🔔" title={t('app.settings.reminders_title')} bareActions>
      <div className="rem">
        <span className="bell" aria-hidden="true"><Icon name="bell" /></span>
        <div><b>{t(view.enabled ? 'app.settings.reminders_on_short' : 'app.settings.reminders_off_short')}</b><small>{view.text}</small></div>
        <button type="button" className={`sw${view.enabled ? '' : ' off'}`} role="switch" aria-checked={view.enabled} aria-label={t('app.settings.reminders_title')}
          disabled={actionBlocked(view.toggle, env.disabled)} onClick={() => activate(view.toggle)} />
      </div>
    </FormShell>
  )
}

const goalChips = ['app.settings.chip_run', 'app.settings.chip_sleep', 'app.settings.chip_energy', 'app.settings.chip_pullups'] as const

export function GoalView({ view, card, bare }: { view: Of<'goal'>; card: Card; bare?: boolean }) {
  const env = useEnv()
  const settings = env.page === 'settings'
  const saved = view.value?.trim() || ''
  const [text, setText] = useState(view.field.value ?? saved)
  const [editing, setEditing] = useState(!saved)
  const emptyLabel = settings && !editing ? t('app.settings.goal_add') : '…'
  const shown = (editing ? text : saved) || emptyLabel
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (env.disabled) return
    const value = text.trim()
    const succeeded = await env.onAction(view.field.action, value)
    if (settings && succeeded) {
      setText(value)
      setEditing(false)
    }
  }
  const editLabel = t(saved ? 'app.settings.goal_edit' : 'app.settings.goal_add')
  const editButton = (settings || saved) && !editing && (
    <button type="button" className="ed" aria-label={settings ? `${editLabel} — ${view.label}` : editLabel}
      disabled={settings && env.disabled}
      onClick={() => {
        if (settings) setText(saved)
        setEditing(true)
      }}>
      <Icon name="edit" />
    </button>
  )
  const noteContent = <><small>{view.label}</small><b>{shown}</b></>
  const preview = view.style === 'bib'
    ? (
      <div className={`bib${settings ? ' sm' : ''}`} aria-label="Стартовый номер с целью">
        <i className="pin p1" /><i className="pin p2" /><i className="pin p3" /><i className="pin p4" />
        {editButton}
        <div className="tl">{view.label}</div>
        <div className="no">{goalYear()}</div>
        <div className="gl">{shown}</div>
      </div>
    )
    : settings ? (
      <div className="note">
        {editButton}
        {noteContent}
      </div>
    ) : (
      <button type="button" className="note" onClick={() => setEditing(true)} disabled={editing}>
        {noteContent}
        {saved && !editing && <span>{t('app.settings.goal_tap')}</span>}
      </button>
    )
  const Wrap = bare ? Fragment : FormShell
  // Открытая форма рисует `view.skip` сама; у свёрнутой с сохранённой целью остаётся кнопка карточки.
  const wrapProps = bare ? {} : { card, icon: '🏁', title: t('app.settings.goals_title'), bareActions: editing && view.skip !== undefined }
  return (
    <Wrap {...(wrapProps as { card: Card; icon: string; title: string; bareActions: boolean })}>
      {preview}
      {editing && (
        <form className="goal-form" onSubmit={submit}>
          <label className="f">{view.field.label}
            <input className="inp" value={text} placeholder={view.field.placeholder} autoComplete="off" disabled={env.disabled}
              onChange={event => setText(event.target.value)} />
          </label>
          {view.style === 'bib' && !saved && (
            <div className="chips">
              {goalChips.map(key => (
                <button type="button" key={key} className="chip" onClick={() => setText(t(key).replace(/^\S+\s/, ''))}>{t(key)}</button>
              ))}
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
          ? <button type="button" className="b bp" disabled={actionBlocked(view.open, env.disabled)} onClick={() => activate(view.open!)}><Check />{t('app.setup.ready')}</button>
          : <div className="b bp static"><Check />{t('app.setup.ready')}</div>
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
  const allDays = !frequency ? actions.find(item => item.all_days) : undefined
  const rest = actions.filter(item => !choices.includes(item) && item !== allDays && !item.primary)
  const primary = actions.filter(item => item.primary)
  return (
    <>
      <div className="grp">
        <div className="lbl">{frequency ? (view.note ?? t('app.setup.times_label')) : t('app.setup.days_label')}
          {frequency && view.target !== undefined && <em>{t('app.setup.level_target', { target: view.target })}</em>}
          {!frequency && view.hint && <em>{view.hint}</em>}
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
        {allDays && <button type="button" className={`b setup-all-days${allDays.selected ? ' sel' : ''}`}
          aria-pressed={allDays.selected ?? false} disabled={actionBlocked(allDays, env.disabled)}
          onClick={press(allDays)}>{allDays.selected && <Check />}{allDays.label}</button>}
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
                <option value="" disabled>{field.placeholder || t('app.common.choose_option')}</option>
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
      <section className="wod" aria-label={t('app.onboarding.plan_head')}>
        <span className="chalk" aria-hidden="true">GO</span>
        <div className="hd"><b>{t('app.onboarding.plan_head')}</b><small>{t('app.onboarding.plan_week')}</small></div>
        {view.plan.map((row, i) => (
          <div className="row" key={i}><span className="e" aria-hidden="true">{row.emoji}</span><div>{row.text}</div></div>
        ))}
      </section>
      <ActionButton action={view.start} className="big">{view.start.label}<Icon name="arrow" className="big-arrow" /></ActionButton>
    </>
  )
}

