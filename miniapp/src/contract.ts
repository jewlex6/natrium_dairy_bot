import type { Card, Hero, Screen, View } from './api.ts'

/** Поля-массивы, без которых компонент типа не может отрисоваться. Иначе карточка падает в универсальный вид. */
const requiredArrays: Record<View['type'], string[]> = {
  checklist: ['rows'],
  next_checklist: [],
  freeze_purchase: [],
  sections: ['links'],
  challenges: ['rows'],
  task: [],
  task_what: ['chips'],
  why: [],
  prep: [],
  material: [],
  heading: [],
  rope: [],
  ladder: ['levels'],
  transition: ['steps'],
  points: ['ladder'],
  plates: ['rows'],
  donuts: ['items'],
  explain: [],
  medal: [],
  topic: [],
  levels_row: ['items'],
  filter: ['items'],
  pager: [],
  mode: [],
  time: [],
  timezone: [],
  reminders: [],
  goal: [],
  setup: [],
  coupons: ['items'],
  finish: ['plan'],
  diary_day: [],
  diary_entry: ['photos'],
  diary_empty: [],
  diary_locked: [],
  survey: ['options'],
}

const requiredObjects: Partial<Record<View['type'], string[]>> = {
  rope: ['open'],
  topic: ['open'],
  points: ['calendar'],
  mode: ['morning', 'evening'],
  time: ['field'],
  timezone: ['field'],
  reminders: ['toggle'],
  goal: ['field'],
  finish: ['start'],
}

const isText = (value: unknown) => typeof value === 'string'
const isPageLink = (value: unknown) => isRecord(value) && isText(value.label) && isText(value.page)

/** Эти виды проверяются целиком: с битыми данными остаётся запасная карточка с title/text. */
const validViews: Partial<Record<View['type'], (view: Record<string, unknown>) => boolean>> = {
  challenges: view => Number.isInteger(view.week) && Number(view.week) >= 1 && (view.rows as unknown[]).every(isChallengeRow),
  diary_day: view => isText(view.label) && isText(view.date)
    && [view.prev, view.next].every(link => link === undefined || isPageLink(link)),
  diary_entry: view => isText(view.emoji) && isText(view.meal) && isText(view.time)
    && (view.photos as unknown[]).every(isText)
    && (view.text === undefined || isText(view.text)) && (view.unset === undefined || view.unset === true),
  survey: view => isText(view.title) && isText(view.text) && (view.step === undefined || isText(view.step))
    && (view.options as unknown[]).every(option => isRecord(option) && isText(option.label) && isText(option.action)),
  diary_empty: view => isText(view.title) && isText(view.text),
  diary_locked: view => {
    const { level, current, total } = view
    // level нет, если уровень дневника отключён в каталоге.
    return [level ?? 1, current, total].every(n => Number.isInteger(n) && Number(n) >= 1)
      && Number(total) <= 30 && Number(level ?? 1) <= Number(total) && Number(current) <= Number(total)
      && isText(view.title) && isText(view.text) && isPageLink(view.open)
  },
}

function isChallengeRow(row: unknown) {
  if (!isRecord(row) || !isText(row.code) || !isText(row.emoji) || !isText(row.title) || typeof row.completed !== 'boolean') return false
  if (row.expanded !== undefined && typeof row.expanded !== 'boolean') return false
  // Пропуск: ни очков, ни отметки.
  if (row.text === undefined) return row.points === undefined && row.mark === undefined && !row.completed
  const { mark } = row
  return isText(row.text) && Number.isInteger(row.points)
    && (mark === undefined || (!row.completed && isRecord(mark) && isText(mark.label) && isText(mark.action)))
}

const heroTypes: Hero['type'][] = ['title', 'streak', 'task', 'direction', 'shelf', 'onboarding']

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function isKnownViewType(type: unknown): type is View['type'] {
  return typeof type === 'string' && Object.prototype.hasOwnProperty.call(requiredArrays, type)
}

/** Типизированное представление карточки либо undefined: тогда рисуется прежняя универсальная карточка. */
export function viewOf(card: Pick<Card, 'view'>): View | undefined {
  const view: unknown = card.view
  if (!isRecord(view) || !isKnownViewType(view.type)) return undefined
  const type = view.type
  if (type === 'freeze_purchase') {
    if (view.capacity !== 2 || !Number.isInteger(view.freezes) || Number(view.freezes) < 0 || Number(view.freezes) > 2
      || !Number.isInteger(view.price) || Number(view.price) <= 0
      || !Number.isInteger(view.available_points) || Number(view.available_points) < 0
      || view.missing_points !== Math.max(Number(view.price) - Number(view.available_points), 0)) return undefined
    if (view.buy !== undefined && (!isRecord(view.buy) || typeof view.buy.action !== 'string'
      || typeof view.buy.label !== 'string' || view.freezes === view.capacity || view.missing_points !== 0)) return undefined
  }
  if (requiredArrays[type].some(key => !Array.isArray(view[key]))) return undefined
  if (requiredObjects[type]?.some(key => !isRecord(view[key]))) return undefined
  if (validViews[type]?.(view) === false) return undefined
  if (type === 'next_checklist') return nextChecklist(view) as View
  if (type === 'levels_row') return levelsRow(view) as View
  return view as View
}

/** Кнопка «Отправить сейчас» и подпись необязательны: битые отбрасываются, сама карточка остаётся. */
function nextChecklist(view: Record<string, unknown>) {
  const { send, note, ...rest } = view
  const valid = isRecord(send) && isText(send.label) && isText(send.action)
  return { ...rest, ...(valid ? { send } : {}), ...(isText(note) ? { note } : {}) }
}

/** Общий пункт списка уровней необязателен: битый отбрасывается, список остаётся. */
function levelsRow(view: Record<string, unknown>) {
  const { general, ...rest } = view
  const valid = isRecord(general) && isRecord(general.open) && isText(general.open.page)
  return { ...rest, ...(valid ? { general } : {}) }
}

/** Типизированная шапка экрана либо undefined: тогда рисуются прежние title/subtitle/progress. */
export function heroOf(screen: Pick<Screen, 'hero'>): Hero | undefined {
  const hero: unknown = screen.hero
  if (!isRecord(hero) || !heroTypes.includes(hero.type as Hero['type'])) return undefined
  if (hero.type === 'streak' && !Array.isArray(hero.days)) return undefined
  return hero as Hero
}

/** Идущие подряд карточки одного типа, которые макет рисует единым блоком (канаты, медали). */
export function groupCards<T extends Card>(cards: T[], groupTypes: readonly View['type'][]) {
  const groups: { type?: View['type']; cards: T[] }[] = []
  for (const card of cards) {
    const type = viewOf(card)?.type
    const grouped = type !== undefined && groupTypes.includes(type)
    const last = groups[groups.length - 1]
    if (grouped && last?.type === type) last.cards.push(card)
    else groups.push({ type: grouped ? type : undefined, cards: [card] })
  }
  return groups
}

/** Имя фикстуры из `?fixture=` (только режим разработки, имя — безопасный файловый токен). */
export function fixtureName(search: string, dev: boolean): string | undefined {
  if (!dev) return undefined
  const name = new URLSearchParams(search).get('fixture')
  return name && /^[\w-]{1,64}$/.test(name) ? name : undefined
}

type Path = (string | number)[]

/** Путь к объекту с полем `action === token` внутри экрана (кнопка или поле ввода) либо undefined. */
export function actionPath(value: unknown, token: string, path: Path = []): Path | undefined {
  if (Array.isArray(value)) {
    for (let i = 0; i < value.length; i++) {
      const found = actionPath(value[i], token, [...path, i])
      if (found) return found
    }
  } else if (isRecord(value)) {
    if (value.action === token) return path
    for (const [key, child] of Object.entries(value)) {
      const found = actionPath(child, token, [...path, key])
      if (found) return found
    }
  }
  return undefined
}

/** Токен действия по тому же пути на новом экране: после POST сервер выдаёт новые токены для всех кнопок. */
export function actionAt(screen: unknown, path: Path): string | undefined {
  let node: unknown = screen
  for (const key of path) {
    if (Array.isArray(node) && typeof key === 'number') node = node[key]
    else if (isRecord(node) && typeof key === 'string') node = node[key]
    else return undefined
  }
  return isRecord(node) && typeof node.action === 'string' ? node.action : undefined
}
