export type Action = {
  label: string
  selected?: boolean
  primary?: boolean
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
  | { type: 'onboarding'; step: number; steps: number; label?: string; title: string; text?: string }

export type ChecklistRow = {
  emoji: string
  text: string
  hint?: string
  state: 'done' | 'wait' | 'not_today' | 'postponed' | 'failed' | 'missed'
}

export type PrepInfo = { state: 'available' | 'done'; points: number; action?: Action; text: string }

export type LadderLevel = {
  level: number
  title: string
  difficulty: Difficulty
  state: 'done' | 'current' | 'pending' | 'scheduled' | 'locked'
  note?: string
  action?: Action
}

export type View =
  | { type: 'checklist'; date: string; rows: ChecklistRow[]; open?: Action }
  | { type: 'next_checklist'; when: string; time?: string; relative?: string }
  | { type: 'sections'; links: Action[] }
  | { type: 'challenge'; title: string; text: string; points?: number; completed: boolean; open?: Action }
  | {
    type: 'task'; emoji: string; direction: string; title: string; level: number; difficulty: Difficulty
    text?: string; is_new?: boolean; week_done?: number; week_total?: number; goal?: string
    checkpoint_weeks?: number; prep?: PrepInfo; primary?: Action; about?: Action; scheduled?: string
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
    streak: number; best: number; freezes: number; calendar: Action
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
    items: { level: number; title: string; difficulty: Difficulty; state: 'done' | 'current' | 'locked'; open?: Action }[]
  }
  | { type: 'filter'; items: { label: string; count: number; selected: boolean; open: Action }[] }
  | { type: 'pager'; shown: number; total: number; prev?: Action; next?: Action }
  | {
    type: 'mode'; value: 'morning' | 'evening'; morning: Action; evening: Action
    hint_morning: string; hint_evening: string
  }
  | { type: 'time'; value: string; from: string; to: string; field: InputField }
  | { type: 'timezone'; value?: string; label?: string; now?: string; field: InputField; detect?: Action }
  | { type: 'reminders'; enabled: boolean; text: string; toggle: Action }
  | { type: 'goal'; style: 'bib' | 'note'; label: string; value?: string; field: InputField; skip?: Action }
  | {
    type: 'setup'; emoji: string; direction: string; title: string; level: number; difficulty: Difficulty
    state: 'open' | 'done' | 'closed'; summary?: string; open?: Action
    step?: SetupStep; text?: string; note?: string; target?: number
  }
  | {
    type: 'coupons'
    items: { emoji: string; task: string; title: string; text: string; points: number; done: boolean; action?: Action }[]
  }
  | { type: 'finish'; plan: { emoji: string; text: string }[]; start: Action }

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
}

export type Route = { page: string; target?: string }

export const pages = ['home', 'tasks', 'settings', 'stats', 'path', 'achievements', 'library', 'onboarding']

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

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export function createHabitsApi(initData: string, send: typeof fetch = fetch) {
  async function request(path: string, signal: AbortSignal, command?: { action: string; value?: string }): Promise<Screen> {
    const controller = new AbortController()
    const abort = () => controller.abort()
    if (signal.aborted) abort()
    signal.addEventListener('abort', abort, { once: true })
    const timeout = setTimeout(abort, 20_000)
    try {
      const headers = new Headers({ Authorization: `tma ${initData}` })
      if (command) headers.set('Content-Type', 'application/json')
      const response = await send(path, {
        method: command ? 'POST' : 'GET',
        body: command ? JSON.stringify(command) : undefined,
        headers,
        signal: controller.signal,
        cache: 'no-store',
        redirect: 'error',
      })
      const data = await response.json().catch(() => null)
      if (!response.ok) {
        const fallback = response.status === 401 ? 'Сессия истекла. Откройте Натриум заново из бота.'
          : response.status === 403 ? 'Доступ к привычкам ограничен. Проверьте доступ в боте.'
          : 'Не удалось выполнить запрос. Попробуйте обновить экран.'
        throw new HabitsError(response.status, typeof data?.detail === 'string' && data.detail.trim() ? data.detail : fallback)
      }
      if (typeof data?.page !== 'string' || typeof data.title !== 'string' || !Array.isArray(data.cards)) {
        throw new HabitsError(0, 'Не удалось прочитать ответ Натриума.')
      }
      return data as Screen
    } catch (error) {
      if (error instanceof HabitsError) throw error
      throw new HabitsError(0, 'Не удалось связаться с Натриумом. Проверьте подключение.')
    } finally {
      clearTimeout(timeout)
      signal.removeEventListener('abort', abort)
    }
  }

  return {
    get: (route: Route, signal: AbortSignal) => request(`/api/habits?${routeParams(route)}`, signal),
    post: (action: string, value: string | undefined, signal: AbortSignal) => (
      request('/api/habits', signal, { action, value })
    ),
  }
}
