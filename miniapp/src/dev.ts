import { HabitsError, type Route, type Screen } from './api'

/**
 * Режим разработки без бэкенда: экран берётся из `/__fixtures/<имя>.json`
 * (docs/design/redesign/fixtures, запасной каталог miniapp/dev-fixtures). Только `import.meta.env.DEV`.
 */
export function createFixtureApi(name: string) {
  async function load(signal: AbortSignal): Promise<Screen> {
    if (name.toLowerCase() === 'loading') {
      return new Promise<Screen>((_resolve, reject) => {
        signal.addEventListener('abort', () => reject(new Error('aborted')), { once: true })
      })
    }
    const failure = /^error-(\d{1,3})$/.exec(name)
    if (failure) throw new HabitsError(Number(failure[1]), 'Ошибка из dev-режима')
    const response = await fetch(`/__fixtures/${name}.json`, { signal, cache: 'no-store' })
    if (!response.ok) throw new Error(`Фикстура ${name} не найдена`)
    return await response.json() as Screen
  }
  return {
    get: (_route: Route, signal: AbortSignal) => load(signal),
    post: (_action: string, _value: string | undefined, signal: AbortSignal) => load(signal),
  }
}
