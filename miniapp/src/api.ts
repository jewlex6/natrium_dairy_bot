import { t } from './texts.ts'

export type Action = {
  label: string
  selected?: boolean
  primary?: boolean
  /** «Все дни» в выборе дней задания. */
  all_days?: boolean
} & (
  | { action: string; page?: never; target?: never; url?: never }
  | { page: string; target?: string; action?: never; url?: never }
  | { url: string; action?: never; page?: never; target?: never }
)

export type Field = {
  action: string
  label: string
  type: 'text' | 'time' | 'timezone' | 'number'
  value?: string
  placeholder?: string
  submit: string
  options?: string[]
}

type CalendarCell = { day: number; symbol: string; label: string } | null

export type Calendar = {
  weeks: [CalendarCell, CalendarCell, CalendarCell, CalendarCell, CalendarCell, CalendarCell, CalendarCell][]
}

export type Difficulty = 1 | 2 | 3 | 4 | 5

export type InputField = Field

export type SetupStep = 'variant' | 'frequency' | 'days' | 'params' | 'prep' | 'done'

export type WeekDay = {
  label: string
  state: 'done' | 'frozen' | 'today' | 'missed' | 'future' | 'off'
}

export type Hero =
  | { type: 'title'; title: string; text?: string }
  | {
    type: 'streak'; week: number; stage: string; streak: number; points: number; status: string
    days: WeekDay[]
  }
  | {
    type: 'task'; emoji: string; title: string; direction: string; level: number
    difficulty: Difficulty; week_done?: number; week_total?: number
  }
  | { type: 'direction'; emoji: string; title: string; text: string; done: number; total: number }
  | { type: 'shelf'; emoji: string; title: string; text: string; studied: number; total: number; hint?: string }
  | { type: 'onboarding'; step: number; steps: number; label?: string; title: string; text?: string; back?: Action }

export type ChecklistRow = {
  emoji: string
  text: string
  hint?: string
  state: 'done' | 'wait' | 'not_today' | 'postponed' | 'failed' | 'missed'
}

export type LadderLevel = {
  level: number
  title: string
  difficulty: Difficulty
  state: 'done' | 'current' | 'pending' | 'scheduled' | 'locked'
  note?: string
  action?: Action
}

/** Мини-челлендж одного направления. Без `text` — на этой неделе его нет. */
export type ChallengeRow = {
  code: string
  emoji: string
  title: string
  text?: string
  points?: number
  completed: boolean
  mark?: Action
  /** Раскрыть сразу: ставит только предпросмотр админки. */
  expanded?: boolean
}

export type View =
  | { type: 'checklist'; date: string; rows: ChecklistRow[]; open?: Action }
  | { type: 'freeze_purchase'; freezes: number; capacity: 2; price: number; available_points: number; missing_points: number; buy?: Action }
  | { type: 'next_checklist'; when: string; time?: string; relative?: string; send?: Action; note?: string }
  | { type: 'sections'; links: Action[] }
  | { type: 'challenges'; week: number; rows: ChallengeRow[] }
  | {
    type: 'task'; emoji: string; direction: string; title: string; level: number; difficulty: Difficulty
    text?: string; is_new?: boolean; week_done?: number; week_total?: number; goal?: string
    checkpoint_weeks?: number; primary?: Action; about?: Action; scheduled?: string
  }
  | { type: 'task_what'; text: string; chips: string[]; window?: { from: string; to: string } }
  | { type: 'why'; text: string; detail?: string }
  | { type: 'prep'; points: number; title: string; text: string; done: boolean; action?: Action }
  | {
    type: 'material'; kind: 'post' | 'video' | 'podcast' | 'card' | 'template'; title: string; text?: string
    meta?: string; source?: string; url?: string; study?: Action; ready: boolean; studied: boolean; is_new?: boolean
  }
  | { type: 'heading'; text: string }
  | {
    type: 'rope'; emoji: string; title: string; done: number; total: number; current?: string
    maintenance: boolean; open: Action
  }
  | { type: 'ladder'; levels: LadderLevel[] }
  | { type: 'transition'; steps: string[]; text: string }
  | {
    type: 'points'; points: number; status: string; ladder: { title: string; from: number }[]; next_hint?: string
    streak: number; best: number; freezes: number; freeze?: Extract<View, { type: 'freeze_purchase' }>; calendar: Action
  }
  | {
    type: 'plates'; title: string; text: string
    rows: { emoji: string; title: string; done: number; total: number }[]
  }
  | { type: 'donuts'; title: string; text: string; items: { label: string; percent: number }[] }
  | { type: 'explain'; title: string; text: string }
  | { type: 'medal'; icon: string; title: string; condition: string; unlocked?: string }
  | {
    type: 'topic'; emoji: string; title: string; studied: number; total: number; new_count: number
    separate: boolean; open: Action
  }
  | {
    type: 'levels_row'
    /** Общие материалы темы. Нет в ответе прежнего сервера, как и `selected`. */
    general?: { open: Action; selected: boolean }
    items: {
      level: number; title: string; difficulty: Difficulty; state: 'done' | 'current' | 'locked'
      open?: Action; selected?: boolean
    }[]
  }
  | { type: 'filter'; items: { label: string; count: number; selected: boolean; open: Action }[] }
  | { type: 'pager'; shown: number; total: number; prev?: Action; next?: Action }
  | {
    type: 'mode'; value: 'morning' | 'evening'; morning: Action; evening: Action
    hint_morning: string; hint_evening: string
  }
  | { type: 'time'; value: string; from: string; to: string; field: InputField }
  /** `aliases` — старые имена поясов → действующие; нет в ответе прежнего сервера. */
  | { type: 'timezone'; value?: string; label?: string; now?: string; field: InputField; detect?: Action; aliases?: Record<string, string> }
  | { type: 'reminders'; enabled: boolean; text: string; toggle: Action }
  | { type: 'goal'; style: 'bib' | 'note'; label: string; value?: string; field: InputField; skip?: Action }
  | {
    type: 'setup'; emoji: string; direction: string; title: string; level: number; difficulty: Difficulty
    state: 'open' | 'done' | 'closed'; summary?: string; open?: Action
    step?: SetupStep; text?: string; note?: string; hint?: string; target?: number
  }
  | {
    type: 'coupons'
    items: { emoji: string; task: string; title: string; text: string; points: number; done: boolean; action?: Action }[]
  }
  | { type: 'finish'; plan: { emoji: string; text: string }[]; start: Action }
  | { type: 'diary_day'; label: string; date: string; prev?: Action; next?: Action }
  | { type: 'diary_entry'; emoji: string; meal: string; time: string; text?: string; photos: string[]; unset?: true }
  | { type: 'survey'; title: string; step?: string; text: string; options: Action[] }
  | { type: 'diary_empty'; title: string; text: string }
  | { type: 'diary_locked'; level?: number; current: number; total: number; title: string; text: string; open: Action }

export type Card = {
  title?: string
  text?: string
  metrics?: { label: string; value: string }[]
  actions?: Action[]
  field?: Field
  calendar?: Calendar
  view?: View
}

export type Screen = {
  page: string
  title: string
  subtitle?: string
  progress?: { current: number; total: number }
  hero?: Hero
  cards: Card[]
  notice?: string
  /** Подписи интерфейса, изменённые в админке. */
  texts?: Record<string, string>
}

export type Route = { page: string; target?: string }

export const pages = ['home', 'tasks', 'settings', 'stats', 'path', 'achievements', 'library', 'onboarding', 'diary']

export function readRoute(url: URL): Route {
  const page = url.searchParams.get('page')
  if (!page || !pages.includes(page)) return { page: 'home' }
  return { page, target: url.searchParams.get('target') ?? undefined }
}

export function routeParams({ page, target }: Route) {
  const params = new URLSearchParams({ page })
  if (target !== undefined) params.set('target', target)
  return params
}

export function httpsLink(value: string): string | undefined {
  try {
    const url = new URL(value)
    return url.protocol === 'https:' ? url.href : undefined
  } catch {
    return undefined
  }
}

export class HabitsError extends Error {
  readonly status: number
  /** 409 с собственным текстом сервера: его показывают вместо общего «действие не выполнено». */
  readonly explain: boolean
  /** Действие точно отклонено, а не прошло только повторное чтение: проверять результат не нужно. */
  rejected?: boolean

  constructor(status: number, message: string, explain = false) {
    super(message)
    this.status = status
    this.explain = explain
  }
}

/** Единственный вид адреса фото: заголовок авторизации не должен уходить никуда больше. */
export const photoPath = /^\/api\/diary\/photo\/\d+\/\d+$/

/** Сигнал запроса: отмена снаружи или таймаут 20 с. `done` снимает таймер и подписку. */
function deadline(signal: AbortSignal) {
  const controller = new AbortController()
  const abort = () => controller.abort()
  if (signal.aborted) abort()
  signal.addEventListener('abort', abort, { once: true })
  const timeout = setTimeout(abort, 20_000)
  return {
    signal: controller.signal,
    done: () => {
      clearTimeout(timeout)
      signal.removeEventListener('abort', abort)
    },
  }
}

export function createHabitsApi(initData: string, send: typeof fetch = fetch) {
  async function request(path: string, signal: AbortSignal, command?: { action: string; value?: string }): Promise<Screen> {
    const limit = deadline(signal)
    try {
      const headers = new Headers({ Authorization: `tma ${initData}` })
      if (command) headers.set('Content-Type', 'application/json')
      const response = await send(path, {
        method: command ? 'POST' : 'GET',
        body: command ? JSON.stringify(command) : undefined,
        headers,
        signal: limit.signal,
        cache: 'no-store',
        redirect: 'error',
      })
      const data = await response.json().catch(() => null)
      if (!response.ok) {
        const fallback = response.status === 401 ? t('app.state.fallback_session')
          : response.status === 403 ? t('app.state.fallback_access')
          : t('app.state.fallback_request')
        const detail = typeof data?.detail === 'string' && data.detail.trim() ? data.detail : fallback
        throw new HabitsError(response.status, detail, data?.explain === true)
      }
      if (typeof data?.page !== 'string' || typeof data.title !== 'string' || !Array.isArray(data.cards)) {
        throw new HabitsError(0, t('app.state.bad_answer'))
      }
      return data as Screen
    } catch (error) {
      if (error instanceof HabitsError) throw error
      throw new HabitsError(0, t('app.state.no_connection'))
    } finally {
      limit.done()
    }
  }

  async function photo(src: string, signal: AbortSignal): Promise<Blob> {
    if (!photoPath.test(src)) throw new HabitsError(0, 'Недопустимый адрес фото.')
    const limit = deadline(signal)
    try {
      const response = await send(src, {
        headers: new Headers({ Authorization: `tma ${initData}` }),
        signal: limit.signal,
        cache: 'no-store',
        redirect: 'error',
      })
      if (!response.ok) throw new HabitsError(response.status, 'Фото не загрузилось.')
      return await response.blob()
    } catch (error) {
      if (error instanceof HabitsError) throw error
      throw new HabitsError(0, 'Фото не загрузилось.')
    } finally {
      limit.done()
    }
  }

  return {
    photo,
    get: (route: Route, signal: AbortSignal) => request(`/api/habits?${routeParams(route)}`, signal),
    post: (action: string, value: string | undefined, signal: AbortSignal) => (
      request('/api/habits', signal, { action, value })
    ),
  }
}
