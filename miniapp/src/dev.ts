import { HabitsError, photoPath, type Route, type Screen } from './api'

/** Синтетическое «фото еды» без сети: тарелка с разноцветной едой, свой набор для каждого адреса. */
function drawPhoto(src: string): Promise<Blob> {
  let seed = [...src].reduce((sum, char) => (sum * 31 + char.charCodeAt(0)) % 100_003, 7)
  const random = () => (seed = (seed * 75 + 74) % 65_537) / 65_537
  const canvas = document.createElement('canvas')
  canvas.width = 900
  canvas.height = 675
  const draw = canvas.getContext('2d')!
  const circle = (x: number, y: number, r: number, fill: string) => {
    draw.fillStyle = fill
    draw.beginPath()
    draw.arc(x, y, r, 0, Math.PI * 2)
    draw.fill()
  }
  draw.fillStyle = ['#8a5a3b', '#4f6d7a', '#6b7b4f', '#7d4f63'][Math.floor(random() * 4)]
  draw.fillRect(0, 0, canvas.width, canvas.height)
  circle(450, 340, 290, '#f4eeee')
  circle(450, 340, 230, '#ffffff')
  const food = ['#e8a33d', '#6f9e3f', '#c8452f', '#f1d9a0', '#8c5a2b', '#3f8f6b']
  for (let i = 0; i < 16; i++) {
    const angle = random() * Math.PI * 2
    const distance = random() * 160
    circle(450 + Math.cos(angle) * distance, 340 + Math.sin(angle) * distance, 30 + random() * 45, food[Math.floor(random() * food.length)])
  }
  return new Promise((resolve, reject) => {
    canvas.toBlob(blob => (blob ? resolve(blob) : reject(new Error('canvas'))), 'image/jpeg', 0.85)
  })
}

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
    photo: async (src: string, _signal: AbortSignal) => {
      if (!photoPath.test(src)) throw new HabitsError(0, 'Недопустимый адрес фото.')
      return drawPhoto(src)
    },
    get: (_route: Route, signal: AbortSignal) => load(signal),
    post: (_action: string, _value: string | undefined, signal: AbortSignal) => load(signal),
  }
}
