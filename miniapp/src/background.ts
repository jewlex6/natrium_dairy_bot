import { HabitsError, type Route, type Screen } from './api.ts'
import { actionAt, actionPath } from './contract.ts'

export type Shown = { route: Route; screen: Screen }

export type BackgroundDeps = {
  /** Отправить действие. Любой POST гасит токены всего экрана, поэтому ответ несёт новый экран. */
  post: (token: string) => Promise<Screen>
  /** Прочитать экран маршрута, ничего не меняя на виду. */
  read: (route: Route) => Promise<Screen>
  /** Показанные сейчас маршрут и экран. */
  shown: () => Shown | undefined
  /** Идущий запрос пользователя (GET или POST): обещание его конца; undefined — запросов нет. */
  request: () => Promise<void> | undefined
  /** Заменить показанный экран без индикации, без сброса прокрутки и фокуса. */
  apply: (screen: Screen) => void
  /** Показанный экран устарел, а читать его сейчас нельзя: перечитать после идущего запроса. */
  stale: () => void
  /** Отправлять нельзя: сессия истекла или результат прошлого действия неизвестен. */
  blocked: () => boolean
  /** Ошибка фонового запроса: по 401 приложение узнаёт, что сессия истекла. */
  failed: (error: unknown) => void
  /** Отметка так и не ушла. */
  lost: (token: string) => void
}

const same = (a: Route, b: Route) => a.page === b.page && a.target === b.target

/**
 * Фоновые POST (`study`): выполняются по очереди и ждут запросы пользователя — два POST погасили бы токены друг друга.
 * Токен берётся из нового экрана по тому же месту, где он был на старом. Если пользователь ушёл на другой экран
 * или сервер ответил 409, исходный экран один раз перечитывается.
 */
export function createBackgroundPosts(deps: BackgroundDeps) {
  let tail: Promise<void> = Promise.resolve()
  let running = 0

  async function settle() {
    for (let busy = deps.request(); busy; busy = deps.request()) await busy
  }

  async function refresh() {
    const shown = deps.shown()
    if (!shown || deps.blocked()) return
    if (deps.request()) return deps.stale()
    try {
      const fresh = await deps.read(shown.route)
      const now = deps.shown()
      if (now && same(now.route, shown.route)) deps.apply(fresh)
    } catch (error) {
      // Следующее действие пользователя перечитает экран.
      deps.failed(error)
    }
  }

  /** true — отметка дошла до сервера. */
  async function deliver(token: string, origin: Shown): Promise<boolean> {
    const path = actionPath(origin.screen, token)
    if (!path) return false
    await settle()
    const shown = deps.shown()
    let actual = shown && same(shown.route, origin.route)
      ? (shown.screen === origin.screen ? token : actionAt(shown.screen, path))
      : undefined
    let reread = false
    for (;;) {
      if (deps.blocked()) return false
      if (!actual) {
        if (reread) return false
        reread = true
        actual = actionAt(await deps.read(origin.route), path)
        await settle()
        continue
      }
      try {
        const result = await deps.post(actual)
        const now = deps.shown()
        // Ответ — экран того маршрута, откуда отметка: поверх другого его не рисуем, но токены там уже погашены.
        if (now && same(now.route, origin.route)) deps.apply(result)
        else await refresh()
        return true
      } catch (error) {
        deps.failed(error)
        if (!(error instanceof HabitsError && error.status === 409) || reread) return false
        actual = undefined
      }
    }
  }

  async function send(token: string, origin: Shown | undefined) {
    let delivered = false
    try {
      delivered = origin !== undefined && await deliver(token, origin)
    } catch (error) {
      deps.failed(error)
    }
    if (delivered) return
    deps.lost(token)
    await refresh()
  }

  return {
    /** Выполняется ли сейчас или ждёт очереди фоновая отправка. */
    get busy() { return running > 0 },
    /** Ставит в очередь отправку действия, видимого на текущем экране. */
    enqueue(token: string): Promise<void> {
      const origin = deps.shown()
      running++
      const job = tail.then(() => send(token, origin)).finally(() => { running-- })
      tail = job
      return job
    },
    /** Тихо перечитать показанный экран. */
    refresh,
    /** Дождаться всех поставленных отправок. */
    idle: () => tail,
  }
}
