import { HabitsError, type Route, type Screen } from './api.ts'

type Api = {
  get: (route: Route, signal: AbortSignal) => Promise<Screen>
  post: (action: string, value: string | undefined, signal: AbortSignal) => Promise<Screen>
}

/** `stale` — действие не выполнено, потому что экран устарел; `message` — собственный текст сервера. */
export type Sent = { screen: Screen; stale?: { message?: string } }

/** Действие пользователя. На 409 экран один раз перечитывается: повторить нажатие решает сам человек. */
export async function sendCommand(
  api: Api, route: Route, command: { action: string; value?: string }, signal: AbortSignal,
): Promise<Sent> {
  try {
    return { screen: await api.post(command.action, command.value, signal) }
  } catch (error) {
    if (!(error instanceof HabitsError) || error.status !== 409) throw error
    try {
      return { screen: await api.get(route, signal), stale: { message: error.explain ? error.message : undefined } }
    } catch (second) {
      if (second instanceof HabitsError) second.rejected = true
      throw second
    }
  }
}
