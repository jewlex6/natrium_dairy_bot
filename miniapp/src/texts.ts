/**
 * Подписи интерфейса. Заводские лежат в texts.json (его делает `natrium app-texts` из natrium/seed/app_texts.py),
 * правки из админки приходят с сервера: в ответе экрана и в index.html.
 */
import defaults from './texts.json' with { type: 'json' }

export type TextKey = keyof typeof defaults
type Values = Record<string, string | number>

let overrides: Record<string, string> = {}

/** Применяет правки целиком: чего в `map` нет, то снова заводское. */
export function setTexts(map: unknown) {
  overrides = typeof map === 'object' && map !== null ? map as Record<string, string> : {}
}

/** Подписи, вложенные сервером в index.html: нужны экранам, которые рисуются без ответа сервера. */
export function embeddedTexts(root: Pick<Document, 'getElementById'>): unknown {
  try {
    return JSON.parse(root.getElementById('natrium-texts')?.textContent ?? '{}')
  } catch {
    return {}
  }
}

const placeholder = /\{(\w+)\}/g
// Не Object.hasOwn: его нет на iOS 15.0–15.3.
const has = (object: object, key: string) => Object.prototype.hasOwnProperty.call(object, key)
const body = (key: TextKey) => (typeof overrides[key] === 'string' ? overrides[key] : defaults[key])
const fill = (template: string, values: Values) =>
  template.replace(placeholder, (match, name: string) => (has(values, name) ? String(values[name]) : match))

export function t(key: TextKey, values: Values = {}) {
  return fill(body(key), values)
}

function form(n: number) {
  const last = Math.abs(n) % 10
  const last2 = Math.abs(n) % 100
  if (last === 1 && last2 !== 11) return 0
  return last >= 2 && last <= 4 && !(last2 >= 12 && last2 <= 14) ? 1 : 2
}

export function plural(key: TextKey, n: number, values: Values = {}) {
  let forms = body(key).split('|')
  if (forms.length !== 3) forms = defaults[key].split('|')
  return fill(forms[form(n)], { n, ...values })
}

/** Подпись, где подстановки — фрагменты с разметкой: `parts('app.task.goal_label', { goal: <b>6</b> })`. */
export function parts<T>(key: TextKey, values: Record<string, T>): (string | T)[] {
  return body(key).split(placeholder)
    .map((piece, i) => (i % 2 === 0 ? piece : has(values, piece) ? values[piece] : `{${piece}}`))
    .filter(piece => piece !== '')
}
