type BackButton = {
  show(): void
  hide(): void
  onClick(listener: () => void): void
  offClick(listener: () => void): void
}

type TelegramApp = {
  initData: string
  ready?(): void
  expand?(): void
  close?(): void
  openLink?(url: string): void
  onEvent?(event: 'activated', listener: () => void): void
  offEvent?(event: 'activated', listener: () => void): void
  BackButton?: BackButton
  colorScheme?: 'light' | 'dark'
  setHeaderColor?(color: string): void
  setBackgroundColor?(color: string): void
  setBottomBarColor?(color: string): void
  onEvent?(event: 'themeChanged', listener: () => void): void
  offEvent?(event: 'themeChanged', listener: () => void): void
}

declare global {
  interface Window {
    Telegram?: { WebApp?: TelegramApp }
  }
}

export function bindBackButton(button: BackButton | undefined, onBack: () => void) {
  button?.onClick(onBack)
  button?.show()
  return () => {
    button?.offClick(onBack)
    button?.hide()
  }
}

const surfaces = { light: '#f7f3f2', dark: '#171314' }

/** Подстраивает тему приложения и цвета шапки Telegram под светлую или тёмную схему клиента. */
export function applyTheme(app: TelegramApp | undefined, root: HTMLElement = document.documentElement, override?: string | null) {
  const forced = override === 'dark' || override === 'light' ? override : undefined
  const scheme = forced ?? app?.colorScheme
    ?? (window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')
  root.dataset.theme = scheme
  root.classList.toggle('dark', scheme === 'dark')
  const color = surfaces[scheme]
  for (const paint of [app?.setHeaderColor, app?.setBackgroundColor, app?.setBottomBarColor]) {
    try { paint?.call(app, color) } catch { /* Старые клиенты Telegram не меняют цвета. */ }
  }
}
