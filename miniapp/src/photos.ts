/** `blob` — фото загружено, `failed` — не загрузилось; пока состояния нет, фото грузится. */
export type PhotoState = { blob?: Blob; failed?: boolean }

export type PhotoStore = ReturnType<typeof createPhotoStore>

/**
 * Кэш фото дневника на время жизни приложения: не больше `limit` загрузок одновременно.
 * Загруженных фото без зрителей хранится не больше `keep`, дольше всех не показанные вытесняются.
 */
export function createPhotoStore(load: (src: string, signal: AbortSignal) => Promise<Blob>, limit = 4, keep = 40) {
  const states = new Map<string, PhotoState>()
  const listeners = new Map<string, Set<() => void>>()
  const queue: string[] = []
  const active = new Set<string>()

  const notify = (src: string) => listeners.get(src)?.forEach(listener => listener())

  /** Фото только что ушло с экрана (или пришло без зрителей): в конец очереди на вытеснение, лишние убрать. */
  function retire(src: string) {
    const state = states.get(src)
    if (!state) return
    states.delete(src)
    states.set(src, state)
    const hidden = Array.from(states.keys()).filter(key => !listeners.has(key))
    hidden.slice(0, Math.max(0, hidden.length - keep)).forEach(key => states.delete(key))
  }

  function pump() {
    while (active.size < limit && queue.length) {
      const src = queue.shift()!
      active.add(src)
      void load(src, new AbortController().signal)
        .then((blob): PhotoState => ({ blob }), (): PhotoState => ({ failed: true }))
        .then(state => {
          active.delete(src)
          // Ошибку без зрителей не запоминаем: при следующем показе попробуем снова.
          if (state.blob || listeners.has(src)) states.set(src, state)
          notify(src)
          if (!listeners.has(src)) retire(src)
          pump()
        })
    }
  }

  function want(src: string) {
    if (states.has(src) || active.has(src) || queue.includes(src)) return
    queue.push(src)
    pump()
  }

  return {
    read: (src: string) => states.get(src),
    subscribe(src: string, listener: () => void) {
      const set = listeners.get(src) ?? new Set()
      listeners.set(src, set.add(listener))
      want(src)
      return () => {
        set.delete(listener)
        if (set.size) return
        listeners.delete(src)
        const queued = queue.indexOf(src)
        if (queued >= 0) queue.splice(queued, 1)
        if (states.get(src)?.failed) states.delete(src)
        else retire(src)
      }
    },
    retry(src: string) {
      if (!states.get(src)?.failed) return
      states.delete(src)
      notify(src)
      want(src)
    },
  }
}
