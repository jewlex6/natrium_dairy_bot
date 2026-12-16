import type { Screen } from './api.ts'
import { actionAt, actionPath } from './contract.ts'

export type BackgroundDeps = {
  /** Отправить действие. Любой POST гасит токены всего экрана, поэтому ответ несёт новый экран. */
  post: (token: string) => Promise<Screen>
  /** Тихо перечитать показанный экран; undefined, если сейчас идёт другой запрос (тогда он сам перечитает после). */
  refetch: () => Promise<Screen | undefined>
  /** Показанный сейчас экран. */
  screen: () => Screen | undefined
  /** Ключ показанного маршрута: ответ POST применяется, только если маршрут не изменился. */
  route: () => string
  /** Заменить показанный экран без индикации, без сброса прокрутки и фокуса. */
  apply: (screen: Screen) => void
}

/**
 * Фоновые POST (`study`): выполняются по очереди, ответ молча подменяет экран.
 * Токен следующего действия берётся из нового экрана по тому же месту, где он был на старом.
 */
export function createBackgroundPosts(deps: BackgroundDeps) {
  let tail: Promise<void> = Promise.resolve()
  let running = 0

  async function refresh() {
    const route = deps.route()
    try {
      const fresh = await deps.refetch()
      if (fresh && deps.route() === route) deps.apply(fresh)
    } catch { /* Ошибка фонового обновления не показывается: следующее действие пользователя перечитает экран. */ }
  }

  async function send(token: string, origin: Screen | undefined, enqueuedRoute: string) {
    const route = deps.route()
    const current = deps.screen()
    let actual: string | undefined = token
    if (origin && current && current !== origin) {
      // Экран заменили (ответ предыдущего фонового POST): ищем то же действие на новом экране.
      const path = route === enqueuedRoute ? actionPath(origin, token) : undefined
      actual = path ? actionAt(current, path) : undefined
    }
    if (!actual) return
    try {
      const result = await deps.post(actual)
      if (deps.route() === route) deps.apply(result)
      else await refresh()
    } catch {
      await refresh()
    }
  }

  return {
    /** Выполняется ли сейчас или ждёт очереди фоновая отправка. */
    get busy() { return running > 0 },
    /** Ставит в очередь отправку действия, видимого на текущем экране. */
    enqueue(token: string): Promise<void> {
      const origin = deps.screen()
      const route = deps.route()
      running++
      const job = tail.then(() => send(token, origin, route)).finally(() => { running-- })
      tail = job
      return job
    },
    /** Тихо перечитать показанный экран. */
    refresh,
    /** Дождаться всех поставленных отправок. */
    idle: () => tail,
  }
}
