import type { Difficulty } from './api.ts'

export const difficultyNames: Record<Difficulty, string> = {
  1: 'Разминка',
  2: 'Рабочий вес',
  3: 'Тяжело',
  4: 'Зверски',
  5: 'Нереально',
}

export function difficultyOf(value: unknown): Difficulty {
  const n = Math.round(Number(value))
  return (n >= 1 && n <= 5 ? n : 1) as Difficulty
}

export function plural(n: number, forms: [string, string, string]) {
  const mod100 = Math.abs(n) % 100
  const mod10 = mod100 % 10
  if (mod100 > 10 && mod100 < 20) return forms[2]
  if (mod10 === 1) return forms[0]
  if (mod10 >= 2 && mod10 <= 4) return forms[1]
  return forms[2]
}

export function parseTime(value: string | undefined): number | undefined {
  const match = /^(\d{1,2}):(\d{2})$/.exec(value?.trim() ?? '')
  if (!match) return undefined
  const hours = Number(match[1])
  const minutes = Number(match[2])
  return hours < 24 && minutes < 60 ? hours * 60 + minutes : undefined
}

export function formatTime(minutes: number) {
  const m = ((Math.round(minutes) % 1440) + 1440) % 1440
  return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`
}

/** Время из текстового поля внутри допустимого окна, включая переход через полночь. */
export function normalizeTimeInput(value: string, from: string, to: string): string | undefined {
  const text = value.trim().replace(/^(\d{2})(\d{2})$/, '$1:$2')
  const minutes = parseTime(text)
  const start = parseTime(from)
  const end = parseTime(to)
  if (minutes === undefined || start === undefined || end === undefined) return undefined
  const offset = (minutes - start + 1440) % 1440
  const span = (end - start + 1440) % 1440
  return offset <= span ? formatTime(minutes) : undefined
}

/** Сдвиг времени на шаг в пределах окна [from, to]; окно может переходить через полночь. */
export function stepTime(value: string, delta: number, from: string, to: string): string {
  const current = parseTime(value)
  const start = parseTime(from)
  const end = parseTime(to)
  if (current === undefined) return value
  if (start === undefined || end === undefined) return formatTime(current + delta)
  const span = (end - start + 1440) % 1440
  const offset = (current - start + 1440) % 1440
  const next = Math.min(Math.max(offset + delta, 0), span)
  return formatTime(start + next)
}

/** Подпись окна на 24-часовой шкале: «7–9» или «7:30–9:30». */
export function windowLabel(from: number, to: number) {
  const part = (m: number) => (m % 60 === 0 ? String(Math.floor(m / 60) % 24) : `${Math.floor(m / 60) % 24}:${String(m % 60).padStart(2, '0')}`)
  return `${part(from)}–${part(to)}`
}

/** Участки окна подъёма на шкале 0–24 ч в процентах; окно через полночь даёт два участка. */
export function windowSegments(from: number, to: number): { left: number; width: number }[] {
  const pct = (m: number) => (m / 1440) * 100
  if (to > from) return [{ left: pct(from), width: pct(to - from) }]
  return [{ left: pct(from), width: pct(1440 - from) }, { left: 0, width: pct(to) }].filter(s => s.width > 0)
}

export function polar(cx: number, cy: number, r: number, degrees: number) {
  const rad = (degrees * Math.PI) / 180
  return { x: cx + r * Math.sin(rad), y: cy - r * Math.cos(rad) }
}

/** Дуга допустимого времени на 24-часовом циферблате (0 ч — сверху). */
export function dialArc(from: number, to: number, cx = 116, cy = 116, r = 91) {
  const a = (from / 1440) * 360
  const span = ((to - from + 1440) % 1440 / 1440) * 360
  const start = polar(cx, cy, r, a)
  const end = polar(cx, cy, r, a + span)
  return `M${start.x.toFixed(1)} ${start.y.toFixed(1)} A${r} ${r} 0 ${span > 180 ? 1 : 0} 1 ${end.x.toFixed(1)} ${end.y.toFixed(1)}`
}

/** Углы стрелок аналоговых часов 12 ч. */
export function clockAngles(minutes: number) {
  const m = ((minutes % 1440) + 1440) % 1440
  return { hour: ((m % 720) / 720) * 360, minute: ((m % 60) / 60) * 360 }
}

/** Город и смещение для IANA-зоны: «Москва · UTC+3». Без сети, через Intl. */
const cityNames: Record<string, string> = {
  'Europe/Kaliningrad': 'Калининград',
  'Europe/Moscow': 'Москва',
  'Europe/Samara': 'Самара',
  'Asia/Yekaterinburg': 'Екатеринбург',
  'Asia/Omsk': 'Омск',
  'Asia/Novosibirsk': 'Новосибирск',
  'Asia/Krasnoyarsk': 'Красноярск',
  'Asia/Irkutsk': 'Иркутск',
  'Asia/Yakutsk': 'Якутск',
  'Asia/Vladivostok': 'Владивосток',
  'Asia/Magadan': 'Магадан',
  'Asia/Kamchatka': 'Камчатка',
}

export function zoneOffset(zone: string, at = new Date()): string {
  try {
    const part = new Intl.DateTimeFormat('en-US', { timeZone: zone, timeZoneName: 'shortOffset' })
      .formatToParts(at).find(p => p.type === 'timeZoneName')?.value ?? ''
    const match = /GMT([+-])(\d{1,2})(?::(\d{2}))?/.exec(part)
    if (!match) return 'UTC'
    return `UTC${match[1] === '-' ? '−' : '+'}${Number(match[2])}${match[3] ? `:${match[3]}` : ''}`
  } catch {
    return ''
  }
}

export function zoneName(zone: string) {
  return cityNames[zone] ?? zone.split('/').pop()?.replaceAll('_', ' ') ?? zone
}

export function zoneLabel(zone: string, at = new Date()) {
  const offset = zoneOffset(zone, at)
  return offset ? `${zoneName(zone)} · ${offset}` : zoneName(zone)
}

export function zoneTime(zone: string, at = new Date()): string | undefined {
  try {
    return new Intl.DateTimeFormat('ru-RU', { timeZone: zone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(at)
  } catch {
    return undefined
  }
}

/** Год на номере «Моя цель на год»: во второй половине года — следующий. */
export function goalYear(now = new Date()) {
  return now.getMonth() >= 6 ? now.getFullYear() + 1 : now.getFullYear()
}

/** Часы, допустимые в окне [from, to] (окно может переходить через полночь), в порядке следования по окну. */
export function windowHours(from: string, to: string): number[] {
  const start = parseTime(from)
  const end = parseTime(to)
  if (start === undefined || end === undefined) return Array.from({ length: 24 }, (_, i) => i)
  const first = Math.floor(start / 60)
  const count = ((Math.floor(end / 60) - first + 24) % 24) + 1
  return Array.from({ length: count }, (_, i) => (first + i) % 24)
}

/** Входит ли время в окно [from, to] (окно может переходить через полночь). */
export function timeInWindow(minutes: number, from: string, to: string): boolean {
  const start = parseTime(from)
  const end = parseTime(to)
  if (start === undefined || end === undefined) return true
  return (minutes - start + 1440) % 1440 <= (end - start + 1440) % 1440
}

/** Время барабана, прижатое к ближайшему допустимому в окне [from, to]; при равенстве расстояний берётся начало окна. */
export function snapToWindow(hour: number, minute: number, from: string, to: string): string {
  const start = parseTime(from)
  const end = parseTime(to)
  const minutes = (((hour * 60 + minute) % 1440) + 1440) % 1440
  if (start === undefined || end === undefined || timeInWindow(minutes, from, to)) return formatTime(minutes)
  const offset = (minutes - start + 1440) % 1440
  const span = (end - start + 1440) % 1440
  return formatTime(1440 - offset <= offset - span ? start : end)
}
