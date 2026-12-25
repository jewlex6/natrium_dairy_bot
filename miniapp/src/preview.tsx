/**
 * Предпросмотр для редактора уровня в админке: те же компоненты экрана, что и в Mini App.
 * Ни Telegram, ни сети: экран присылает родительская страница через postMessage, действия ничего не делают.
 */
import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import type { Screen } from './api'
import { Dock, MoreMenu } from './AppNav'
import { Icon } from './icons'
import { createPhotoStore } from './photos'
import { ScreenContent } from './ScreenContent'
import { LoadingState, StateScreen, type PreviewState } from './views/state'
import { setTexts, t } from './texts'
import { applyTheme } from './telegram'
import '@fontsource-variable/manrope/index.css'
import '@fontsource-variable/unbounded/index.css'
import logoUrl from './assets/logo.svg'
import './style.css'

const nothing = () => {}
const unchanged = async () => false
/** Меню приложения вокруг экрана: нужно, когда в админке правят его подписи. */
type Nav = 'bar' | 'more' | 'back'
const studied: ReadonlySet<string> = new Set()
const photos = createPhotoStore(() => Promise.reject(new Error('предпросмотр без сети')))

function Preview() {
  // `state` — экран ошибки или ожидания: его Mini App рисует без ответа сервера.
  const [shownNow, setShown] = useState<{ screen?: Screen; state?: PreviewState; nav?: Nav }>({})
  const { screen, state, nav } = shownNow
  const linkProps = { current: screen?.page ?? 'home', busy: false, onNavigate: nothing }
  const heading = useRef<HTMLHeadingElement>(null)
  const shown = useRef('')

  useEffect(() => {
    function receive(event: MessageEvent) {
      if (event.origin !== window.location.origin || event.source !== window.parent) return
      const data = event.data
      if (data?.type !== 'natrium-preview') return
      applyTheme(undefined, document.documentElement, data.theme === 'dark' ? 'dark' : 'light')
      const next = data.screen as Screen | undefined
      const nextState = typeof data.state === 'string' ? data.state as PreviewState : undefined
      // Правки из родителя важнее тех, что пришли с экраном: это черновик.
      setTexts(data.texts ?? next?.texts)
      // Другой экран начинаем сверху; тот же, но с правками, остаётся на месте.
      const key = nextState ?? (next ? `${next.page}:${next.hero?.type}` : '')
      if (key !== shown.current) window.scrollTo(0, 0)
      shown.current = key
      setShown({ screen: next, state: nextState, nav: data.nav as Nav | undefined })
    }
    window.addEventListener('message', receive)
    window.parent.postMessage({ type: 'natrium-preview-ready' }, window.location.origin)
    return () => window.removeEventListener('message', receive)
  }, [])

  return (
    <div className={`app${nav ? ' app--navigation' : ''}`} onClickCapture={event => {
      if ((event.target as Element).closest('a')) event.preventDefault()
    }}>
      <header className="top">
        <div className="logo"><img src={logoUrl} alt="natrium" width="85" height="40" /></div>
        {nav && <MoreMenu {...linkProps} open={nav === 'more'} setOpen={nothing} />}
      </header>
      <main id="main">
        {nav === 'back' && <button className="back" type="button"><Icon name="back" /> {t('app.common.back')}</button>}
        {state === 'loading' && <LoadingState headingRef={heading} />}
        {state && state !== 'loading' && (
          <StateScreen kind={state} headingRef={heading} onRetry={state === 'telegram' ? undefined : nothing}
            onClose={state === 'telegram' ? undefined : nothing} />
        )}
        {!state && screen && (
          <ScreenContent key={screen.page} screen={screen} disabled={false} headingRef={heading} studied={studied}
            photos={photos} onNavigate={nothing} onAction={unchanged} onExternal={nothing} onClose={nothing}
            onStudy={nothing} />
        )}
      </main>
      {nav && <Dock {...linkProps} />}
    </div>
  )
}

applyTheme(undefined, document.documentElement, 'light')
// В рамке телефона полоса прокрутки лишняя: на телефоне её тоже нет.
document.documentElement.style.scrollbarWidth = 'none'
createRoot(document.getElementById('root')!).render(<Preview />)
