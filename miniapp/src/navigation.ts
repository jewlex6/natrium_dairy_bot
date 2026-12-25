import { readRoute, routeParams, type Route } from './api.ts'
import type { TextKey } from './texts.ts'

type NavLink = { page: string; label: TextKey; icon: string; title?: TextKey }

/** Нижняя панель. title — полное название раздела, когда на вкладке оно не помещается. */
export const mainLinks: NavLink[] = [
  { page: 'home', label: 'app.nav.home', icon: 'home' },
  { page: 'tasks', label: 'app.nav.tasks', icon: 'tasks' },
  { page: 'diary', label: 'app.nav.diary', icon: 'diary', title: 'app.nav.diary_full' },
  { page: 'path', label: 'app.nav.path', icon: 'path' },
  { page: 'stats', label: 'app.nav.stats', icon: 'stats' },
]

export const moreLinks: NavLink[] = [
  { page: 'achievements', label: 'app.nav.achievements', icon: 'achievements' },
  { page: 'library', label: 'app.nav.library', icon: 'library' },
  { page: 'settings', label: 'app.nav.settings', icon: 'settings' },
]

export function sameRoute(a: Route, b: Route) {
  return a.page === b.page && a.target === b.target
}

export function screenRoute(requested: Route, page: string): Route {
  return requested.page === page ? requested : { page }
}

export function routeUrl(route: Route, current: URL) {
  const url = new URL(current)
  const params = routeParams(route)
  for (const key of ['page', 'target']) {
    url.searchParams.delete(key)
    const value = params.get(key)
    if (value !== null) url.searchParams.set(key, value)
  }
  return url
}

export function currentRoute() {
  return readRoute(new URL(window.location.href))
}

export function historyDepth(): number {
  const depth = window.history.state?.habitsDepth
  return Number.isSafeInteger(depth) && depth > 0 ? depth : 0
}

export function writeHistory(route: Route, mode: 'push' | 'replace', depth: number) {
  const url = routeUrl(route, new URL(window.location.href))
  const state = { ...window.history.state, habitsDepth: depth }
  if (mode === 'push') window.history.pushState(state, '', url)
  else window.history.replaceState(state, '', url)
}

/**
 * Тема библиотеки, если это её полка: общий список или материалы уровня (не карточка задания).
 * Переходы внутри одной темы (выбор уровня, фильтр) остаются на месте: без прокрутки и без экрана загрузки.
 */
export function shelfTopic({ page, target }: { page: string; target?: string }) {
  if (page !== 'library') return undefined
  return /^([a-z]+):(?:lv:)?\d+(?::[a-z]+)?$/.exec(target ?? '')?.[1]
}
