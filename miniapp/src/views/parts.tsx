import { useId, type ReactNode } from 'react'
import type { Action, Difficulty } from '../api'
import { difficultyNames, difficultyOf } from '../format'
import { Icon } from '../icons'
import { actionBlocked, useActivate, useEnv } from './context'

/** Кольца и орбитальная точка тёмной шапки. */
export function Ring() {
  return (
    <svg className="ring" aria-hidden="true" viewBox="0 0 300 300">
      <g fill="none" stroke="#ffffff" strokeOpacity="0.1" strokeWidth="1.5">
        <circle cx="150" cy="150" r="64" /><circle cx="150" cy="150" r="104" /><circle cx="150" cy="150" r="146" />
      </g>
      <g className="orbit"><circle cx="86" cy="150" r="6" fill="#e3194b" /></g>
    </svg>
  )
}

export function LevelTag({ level }: { level: number }) {
  return <span className="lv">Ур.<b>{level}</b></span>
}

export function DifficultyTag({ value }: { value: Difficulty }) {
  const d = difficultyOf(value)
  return (
    <span className={`df d${d}`}>
      <i aria-hidden="true">{[1, 2, 3, 4, 5].map(n => <s key={n} className={n <= d ? 'on' : undefined} />)}</i>
      {difficultyNames[d]}
    </span>
  )
}

/** Кнопка для действия сервера: действие, переход или внешняя ссылка. */
export function ActionButton({ action, className = 'b', children, ...rest }: {
  action: Action | undefined
  className?: string
  children?: ReactNode
  title?: string
}) {
  const env = useEnv()
  const activate = useActivate()
  if (!action) return null
  return (
    <button type="button" className={className} disabled={actionBlocked(action, env.disabled)}
      aria-pressed={action.selected} onClick={() => activate(action)} {...rest}>
      {children ?? action.label}
      {children === undefined && action.url !== undefined && <Icon name="external" className="b-ext" />}
    </button>
  )
}

const plateHeights = [62, 62, 52, 52, 42, 34, 28]

/** Штанга-прогресс онбординга: блины навешиваются по шагам. */
export function Barbell({ step, steps, className, label }: { step: number; steps: number; className?: string; label?: string }) {
  const total = Math.max(1, Math.round(steps))
  const filled = Math.max(0, Math.min(Math.round(step), total))
  const plates = Array.from({ length: total }, (_, k) => {
    const h = plateHeights[Math.min(k, plateHeights.length - 1)]
    const y = (74 - h) / 2
    const xr = 238 + 13 * k
    const xl = 91 - 13 * k
    return { k, h, y, xr, xl }
  })
  const left = Math.min(...plates.map(p => p.xl), 91)
  const right = Math.max(...plates.map(p => p.xr + 11), 249)
  const pad = Math.max(0, 6 - left, right - 334)
  return (
    <div className={`bb${className ? ` ${className}` : ''}`} role="progressbar" aria-label={label ?? 'Прогресс настройки'}
      aria-valuemin={0} aria-valuemax={total} aria-valuenow={filled}>
      <svg aria-hidden="true" viewBox={`${-pad} 0 ${340 + pad * 2} 74`}>
        <rect x="6" y="34" width="328" height="6" rx="3" fill="#8f8486" />
        <rect x="118" y="32.5" width="104" height="9" rx="4.5" fill="#5f5557" />
        <rect x="104" y="24" width="10" height="26" rx="3" fill="#c9bcbf" />
        <rect x="226" y="24" width="10" height="26" rx="3" fill="#c9bcbf" />
        {plates.map(p => {
          const fill = p.k % 2 === 0 ? '#e3194b' : '#f4eeee'
          if (p.k >= filled) {
            return (
              <g key={p.k}>
                <rect x={p.xr + 0.75} y={p.y + 0.75} width="9.5" height={p.h - 1.5} rx="3" fill="none" stroke="#ffffff40" strokeWidth="1.5" strokeDasharray="3 3" />
                <rect x={p.xl + 0.75} y={p.y + 0.75} width="9.5" height={p.h - 1.5} rx="3" fill="none" stroke="#ffffff40" strokeWidth="1.5" strokeDasharray="3 3" />
              </g>
            )
          }
          const fresh = p.k === filled - 1
          return (
            <g key={p.k}>
              <g className={fresh ? 'nr' : undefined}><rect x={p.xr} y={p.y} width="11" height={p.h} rx="3.5" fill={fill} /></g>
              <g className={fresh ? 'nl' : undefined}><rect x={p.xl} y={p.y} width="11" height={p.h} rx="3.5" fill={fill} /></g>
            </g>
          )
        })}
      </svg>
    </div>
  )
}

/** Анимация загрузки: плиты летят на штангу. */
export function LoadingBarbell() {
  const pairs = [
    { k: 0, h: 62, fill: '#e3194b' },
    { k: 1, h: 62, fill: '#f4eeee' },
    { k: 2, h: 52, fill: '#e3194b' },
  ]
  return (
    <div className="bb load" style={{ width: '100%' }}>
      <svg aria-hidden="true" viewBox="0 0 340 74">
        <rect x="6" y="34" width="328" height="6" rx="3" fill="#8f8486" />
        <rect x="118" y="32.5" width="104" height="9" rx="4.5" fill="#5f5557" />
        <rect x="104" y="24" width="10" height="26" rx="3" fill="#c9bcbf" />
        <rect x="226" y="24" width="10" height="26" rx="3" fill="#c9bcbf" />
        {pairs.map(p => (
          <g key={p.k}>
            <g className={`r${p.k + 1}`}><rect x={238 + 13 * p.k} y={(74 - p.h) / 2} width="11" height={p.h} rx="3.5" fill={p.fill} /></g>
            <g className={`l${p.k + 1}`}><rect x={91 - 13 * p.k} y={(74 - p.h) / 2} width="11" height={p.h} rx="3.5" fill={p.fill} /></g>
          </g>
        ))}
      </svg>
    </div>
  )
}

const BELL_SHAPE = 'M27 27C20 8 28 3 40 3C52 3 60 8 53 27C62 32 67 40 67 49C67 60 61 67 55 71L25 71C19 67 13 60 13 49C13 40 18 32 27 27ZM34 24L46 24C50 13 47 10 40 10C33 10 30 13 34 24Z'

/** Гиря «сделано / всего» для недели в задании: каждая отметка заполняет один слой снизу вверх. */
export function WeekBell({ done, total, dark }: { done: number; total: number; dark?: boolean }) {
  const clip = `bell${useId().replace(/\W/g, '')}`
  const n = Math.max(1, Math.min(Math.round(total), 14))
  const filled = Math.max(0, Math.min(Math.round(done), n))
  const layer = 68 / n
  return (
    <svg className="wbell" viewBox="0 0 80 74" role="img" aria-label={`${done} из ${total}`}>
      <clipPath id={clip}><path clipRule="evenodd" d={BELL_SHAPE} /></clipPath>
      <g clipPath={`url(#${clip})`}>
        {Array.from({ length: n }, (_, k) => (
          <rect key={k} width="80" y={71 - layer * (k + 1) + (k === n - 1 ? 0 : 0.9)} height={layer - (k === 0 || k === n - 1 ? 0.9 : 1.8)}
            fill={k < filled ? '#e3194b' : dark ? '#ffffff24' : 'var(--line)'} />
        ))}
      </g>
    </svg>
  )
}

/** Полуштанга «сделано / всего» в статистике за 7 дней. */
export function HalfBarbell({ done, total }: { done: number; total: number }) {
  const n = Math.max(1, Math.min(Math.round(total), 14))
  const filled = Math.max(0, Math.min(Math.round(done), n))
  const sleeve = 15 * n + 13
  const width = Math.max(220, 44 + 15 * n + 12)
  return (
    <div className="half" role="img" aria-label={`${done} из ${total}`}>
      <svg viewBox={`0 0 ${width} 54`} aria-hidden="true">
        <rect x="0" y="24" width="30" height="6" rx="3" fill="#8f8486" />
        <rect x="0" y="23" width="22" height="8" rx="3" fill="#6f6466" />
        <rect x="30" y="13" width="9" height="28" rx="3" fill="#c9bcbf" />
        <rect x="39" y="23.5" width={sleeve} height="7" rx="3.5" fill="#b3a7a9" />
        {Array.from({ length: n }, (_, k) => k < filled
          ? <rect key={k} x={44 + 15 * k} y="2" width="10" height="50" rx="3.5" fill="#e3194b" />
          : <rect key={k} x={44 + 15 * k + 0.75} y="2.75" width="8.5" height="48.5" rx="3" fill="none" stroke="var(--line)" strokeWidth="1.5" strokeDasharray="3 3" />)}
        <rect x={44 + 15 * n + 6} y="20" width="6" height="14" rx="2" fill="#a99c9e" />
      </svg>
    </div>
  )
}

export function Check({ size = 14, width = 3 }: { size?: number; width?: number }) {
  return (
    <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth={width} strokeLinecap="round" strokeLinejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>
  )
}

export function Arrow({ size = 14 }: { size?: number }) {
  return (
    <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2.4" strokeLinecap="round"><path d="M7 17L17 7M9 7h8v8" /></svg>
  )
}

/** Аналоговые часы 40×40 с обычным циферблатом. */
export function ClockFace({ minutes, size = 40, ticking }: { minutes?: number; size?: number; ticking?: boolean }) {
  const ticks = Array.from({ length: 12 }, (_, i) => {
    const a = (i * 30 * Math.PI) / 180
    const major = i % 3 === 0
    const r1 = major ? 13 : 14.5
    return { i, major, x1: 20 + r1 * Math.sin(a), y1: 20 - r1 * Math.cos(a), x2: 20 + 16 * Math.sin(a), y2: 20 - 16 * Math.cos(a) }
  })
  const hands = minutes === undefined ? undefined : {
    hour: ((minutes % 720) / 720) * 360,
    minute: ((minutes % 60) / 60) * 360,
  }
  const end = (len: number, deg: number) => ({ x: 20 + len * Math.sin((deg * Math.PI) / 180), y: 20 - len * Math.cos((deg * Math.PI) / 180) })
  return (
    <svg aria-hidden="true" width={size} height={size} viewBox="0 0 40 40" className="clk">
      <circle cx="20" cy="20" r="18" fill="var(--p)" stroke="var(--line)" strokeWidth="1.5" />
      {ticks.map(t => <line key={t.i} x1={t.x1} y1={t.y1} x2={t.x2} y2={t.y2} stroke="var(--mu)" strokeWidth={t.major ? 1.6 : 1} strokeLinecap="round" />)}
      {hands && <>
        <line x1="20" y1="20" x2={end(8, hands.hour).x} y2={end(8, hands.hour).y} stroke="var(--ink)" strokeWidth="2.6" strokeLinecap="round" />
        <line x1="20" y1="20" x2={end(12.5, hands.minute).x} y2={end(12.5, hands.minute).y} stroke="var(--ink)" strokeWidth="1.8" strokeLinecap="round" />
      </>}
      {ticking && <g className="sec-hand"><line x1="20" y1="20" x2="20" y2="6" stroke="#e3194b" strokeWidth="1" strokeLinecap="round" /></g>}
      <circle cx="20" cy="20" r="2" fill="#e3194b" />
    </svg>
  )
}
