import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { createHabitsApi, HabitsError, httpsLink, type Route, type Screen } from './api'
import { createBackgroundPosts } from './background'
import { createPhotoStore } from './photos'
import { actionAt, actionPath, fixtureName, heroOf } from './contract'
import { ScreenContent } from './ScreenContent'
import { currentRoute, historyDepth, mainLinks, moreLinks, routeUrl, sameRoute, screenRoute, shelfTopic, writeHistory } from './navigation'
import { applyTheme, bindBackButton } from './telegram'
import { Icon } from './icons'
import { StaticHero } from './views/heroes'
import { StateScreen, stateKind } from './views/state'
import { LoadingBarbell } from './views/parts'
import '@fontsource-variable/manrope/index.css'
import '@fontsource-variable/unbounded/index.css'
import logoUrl from './assets/logo.svg'
import './style.css'

const telegram = window.Telegram?.WebApp
const forcedTheme = import.meta.env.DEV ? new URLSearchParams(window.location.search).get('theme') : null
applyTheme(telegram, document.documentElement, forcedTheme)

type HabitsApi = ReturnType<typeof createHabitsApi>
type Request = { kind: 'get' | 'post'; controller: AbortController }
type View = { route: Route; screen: Screen }
type Failure = { text: string; status?: number; checkResult?: boolean }

function App({ api, fixture }: { api: HabitsApi; fixture?: string }) {
  const [route, setRoute] = useState(currentRoute)
  const [view, setView] = useState<View>()
  const [failure, setFailure] = useState<Failure>()
  const [pending, setPending] = useState<Request['kind']>()
  const [menuOpen, setMenuOpen] = useState(false)
  /** Переход внутри полки библиотеки: пока грузится ответ, прежний экран остаётся на месте. */
  const [staying, setStaying] = useState(false)
  const [studied, setStudied] = useState<ReadonlySet<string>>(() => new Set())
  const request = useRef<Request | undefined>(undefined)
  const deferredPop = useRef(false)
  const focusNext = useRef(false)
  const heading = useRef<HTMLHeadingElement>(null)
  const lastRead = useRef(0)
  const viewRef = useRef<View | undefined>(undefined)
  viewRef.current = view
  /** Фоновый POST закончился, пока шёл другой запрос: тот мог получить токены до него, экран надо перечитать. */
  const staleAfter = useRef(false)
  const background = useMemo(() => createBackgroundPosts({
    post: token => api.post(token, undefined, new AbortController().signal),
    refetch: async () => {
      if (request.current) { staleAfter.current = true; return undefined }
      return await api.get(viewRef.current?.route ?? currentRoute(), new AbortController().signal)
    },
    screen: () => viewRef.current?.screen,
    route: () => (viewRef.current ? JSON.stringify(viewRef.current.route) : ''),
    apply: screen => {
      const shown = viewRef.current
      if (!shown) return
      if (request.current) staleAfter.current = true
      viewRef.current = { route: shown.route, screen }
      setView(viewRef.current)
    },
  }), [api])
  const photos = useMemo(() => createPhotoStore(api.photo), [api])
  const authorized = Boolean(telegram?.initData) || Boolean(fixture)

  const run = useCallback(async (requested: Route, command?: { action: string; value?: string }): Promise<boolean> => {
    if (!authorized || request.current?.kind === 'post' || (command && request.current)) return false
    request.current?.controller.abort()
    const job: Request = { kind: command ? 'post' : 'get', controller: new AbortController() }
    request.current = job
    setPending(job.kind)
    setFailure(undefined)
    setRoute(requested)
    try {
      const result = command
        ? await api.post(command.action, command.value, job.controller.signal)
        : await api.get(requested, job.controller.signal)
      if (request.current !== job || deferredPop.current) return false
      const resolved = screenRoute(requested, result.page)
      if (!sameRoute(requested, resolved)) {
        const resetDepth = requested.page === 'onboarding' || resolved.page === 'onboarding'
        writeHistory(resolved, 'replace', resetDepth ? 0 : historyDepth())
        focusNext.current = true
        window.scrollTo(0, 0)
      }
      setRoute(resolved)
      setView({ route: resolved, screen: result })
      return true
    } catch (error) {
      if (request.current !== job || deferredPop.current) return false
      const uncertain = Boolean(command && error instanceof HabitsError && (error.status === 0 || error.status >= 500))
      setFailure({
        text: error instanceof HabitsError ? error.message : 'Не удалось обновить экран.',
        status: error instanceof HabitsError ? error.status : undefined,
        checkResult: uncertain,
      })
      return false
    } finally {
      if (request.current === job) {
        request.current = undefined
        if (job.kind === 'get') lastRead.current = Date.now()
        setPending(undefined)
        if (staleAfter.current) {
          staleAfter.current = false
          void background.refresh()
        }
        if (deferredPop.current) {
          deferredPop.current = false
          void run(currentRoute())
        }
      }
    }
  }, [api, authorized, background])

  const navigate = useCallback((next: Route, mode: 'push' | 'replace' | 'stay' = 'push') => {
    if (request.current?.kind === 'post') return
    const previous = currentRoute()
    const stay = mode === 'stay' && shelfTopic(next) !== undefined && shelfTopic(next) === shelfTopic(previous)
    setStaying(stay)
    if (stay) {
      // Та же запись истории: «Назад» ведёт в список тем, а не по всем выбранным уровням.
      writeHistory(next, 'replace', historyDepth())
    } else if (!sameRoute(next, previous) || mode === 'replace') {
      const replace = mode === 'replace'
      writeHistory(next, replace ? 'replace' : 'push', replace ? 0 : historyDepth() + 1)
      focusNext.current = true
      window.scrollTo(0, 0)
    }
    setMenuOpen(false)
    void run(next)
  }, [run])

  const onAction = useCallback(async (action: string, value?: string) => {
    if (!background.busy) {
      return run(currentRoute(), { action, value })
    }
    // Фоновый `study` ещё идёт и гасит токены экрана: дожидаемся его и берём токен с нового экрана.
    const origin = viewRef.current
    await background.idle()
    const current = viewRef.current
    if (!origin || !current || JSON.stringify(origin.route) !== JSON.stringify(current.route)) return false
    const path = current.screen === origin.screen ? [] : actionPath(origin.screen, action)
    const token = path ? (path.length ? actionAt(current.screen, path) : action) : undefined
    return token ? run(currentRoute(), { action: token, value }) : false
  }, [background, run])

  /** `study`: фоновая отправка без индикации и без показа ошибки; ответ молча заменяет экран. */
  const study = useCallback((action: string) => {
    setStudied(previous => new Set(previous).add(action))
    void background.enqueue(action)
  }, [background])

  const close = useCallback(() => {
    if (telegram?.close) telegram.close()
    else window.close()
  }, [])

  const topic = shelfTopic(route)
  const held = staying && !failure && view && topic !== undefined && shelfTopic(view.route) === topic
  const mountedScreen = view && (held || sameRoute(route, view.route)) ? view.screen : undefined
  const onboarding = route.page === 'onboarding' || view?.screen.page === 'onboarding'
  const showNavigation = authorized && Boolean(view) && !onboarding
  const canGoBack = authorized && !onboarding && (historyDepth() > 0 || route.page !== 'home' || route.target !== undefined)

  const topLevel = [...mainLinks, ...moreLinks].some(link => link.page === route.page)
  const showBack = canGoBack && (route.target !== undefined || !topLevel)

  const back = useCallback(() => {
    // Открыто фото дневника или окно покупки: «Назад» Telegram закрывает его, а не страницу.
    const viewer = document.querySelector<HTMLDialogElement>('dialog[open]')
    if (viewer) {
      viewer.close()
      return
    }
    if (request.current?.kind === 'post') return
    if (historyDepth() > 0) window.history.back()
    else navigate({ page: 'home' }, 'replace')
  }, [navigate])

  useEffect(() => {
    telegram?.ready?.()
    telegram?.expand?.()
    void run(currentRoute())

    function pop() {
      setMenuOpen(false)
      setStaying(false)
      focusNext.current = true
      window.scrollTo(0, 0)
      if (request.current?.kind === 'post') {
        deferredPop.current = true
        return
      }
      void run(currentRoute())
    }
    function resume() {
      if (!document.hidden && !request.current && Date.now() - lastRead.current >= 750) {
        void run(currentRoute())
      }
    }
    window.addEventListener('popstate', pop)
    document.addEventListener('visibilitychange', resume)
    telegram?.onEvent?.('activated', resume)
    const retheme = () => applyTheme(telegram, document.documentElement, forcedTheme)
    telegram?.onEvent?.('themeChanged', retheme)
    return () => {
      telegram?.offEvent?.('themeChanged', retheme)
      window.removeEventListener('popstate', pop)
      document.removeEventListener('visibilitychange', resume)
      telegram?.offEvent?.('activated', resume)
      const job = request.current
      request.current = undefined
      job?.controller.abort()
    }
  }, [run])

  const hero = mountedScreen ? heroOf(mountedScreen) : undefined
  const stepBack = onboarding && hero?.type === 'onboarding' ? hero.back?.action : undefined
  const stepBackBlocked = useRef(false)
  stepBackBlocked.current = Boolean(pending || failure?.checkResult)
  const onStepBack = useCallback(() => {
    if (stepBack && !stepBackBlocked.current) void onAction(stepBack)
  }, [onAction, stepBack])

  useEffect(() => {
    if (canGoBack) return bindBackButton(telegram?.BackButton, back)
    // В онбординге нативная «Назад» ведёт на предыдущий шаг, если сервер его выдал.
    if (stepBack) return bindBackButton(telegram?.BackButton, onStepBack)
    telegram?.BackButton?.hide()
  }, [back, canGoBack, onStepBack, stepBack])

  useEffect(() => {
    if (!pending && focusNext.current && (mountedScreen || failure)) {
      focusNext.current = false
      heading.current?.focus()
    }
  }, [failure, mountedScreen, pending])

  const openExternal = useCallback((url: string) => {
    const safe = httpsLink(url)
    if (!safe) return
    if (telegram?.openLink) {
      try {
        telegram.openLink(safe)
        return
      } catch { /* Use the browser if the WebView cannot open the link. */ }
    }
    window.open(safe, '_blank', 'noopener,noreferrer')
  }, [])

  function navigationLink(link: (typeof mainLinks)[number]) {
    const active = route.page === link.page
    const next = { page: link.page }
    const follow = (event: MouseEvent<HTMLAnchorElement>) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
      event.preventDefault()
      navigate(next)
    }
    return (
      <a key={link.page} href={routeUrl(next, new URL(window.location.href)).href} onClick={follow}
        className={active ? 'on' : undefined} aria-label={link.title}
        aria-current={active ? 'page' : undefined} aria-disabled={pending === 'post' || undefined}>
        <Icon name={link.icon} className="nav-icon" />
        <span>{link.label}</span>
      </a>
    )
  }

  const sectionLink = [...mainLinks, ...moreLinks].find(link => link.page === route.page)
  const section = sectionLink?.title ?? sectionLink?.label
  const stateTitle = !authorized ? 'Откройте в Telegram' : failure ? (section ?? 'Привычки') : 'Заряжаем штангу…'
  const errorBlock = failure && (
    <div className="err">
      <p role="alert">{failure.text}{failure.checkResult && ' Обновите экран, чтобы проверить результат действия.'}</p>
      <div className="acts">
        <button type="button" className="b" onClick={() => void run(currentRoute())}>Обновить экран</button>
        {telegram?.close && <button type="button" className="b" onClick={() => telegram.close?.()}>Закрыть</button>}
      </div>
    </div>
  )
  const loading = authorized && !mountedScreen && !failure

  return (
    <div className={`app${showNavigation ? ' app--navigation' : ''}${pending === 'post' ? ' app--busy' : ''}`}>
      <header className="top">
        <div className="logo"><img src={logoUrl} alt="natrium" width="85" height="40" /></div>
        {authorized && (
          <>
            <button type="button" className="ib" aria-label="Обновить" aria-busy={pending === 'get' || undefined}
              disabled={Boolean(pending)} onClick={() => void run(currentRoute())}>
              <Icon name="refresh" className="refresh-icon" />
            </button>
            {showNavigation && (
              <div className="menu-wrap" onBlur={event => {
                if (!event.currentTarget.contains(event.relatedTarget)) setMenuOpen(false)
              }}>
                <button type="button" className="pill" aria-expanded={menuOpen} aria-controls="more-navigation"
                  onClick={() => setMenuOpen(!menuOpen)}
                  onKeyDown={event => { if (event.key === 'Escape') setMenuOpen(false) }}>
                  Ещё <Icon name="chevron" className="chevron" />
                </button>
                <nav id="more-navigation" className="menu" aria-label="Другие разделы" hidden={!menuOpen}
                  onKeyDown={event => {
                    if (event.key !== 'Escape') return
                    setMenuOpen(false)
                    const trigger = event.currentTarget.previousElementSibling
                    if (trigger instanceof HTMLElement) trigger.focus()
                  }}>
                  {moreLinks.map(navigationLink)}
                </nav>
              </div>
            )}
          </>
        )}
      </header>
      {menuOpen && <div className="scrim" aria-hidden="true" onClick={() => setMenuOpen(false)} />}

      <main id="main">
        {showBack && <button className="back" type="button" onClick={back} disabled={pending === 'post'}>
          <Icon name="back" /> Назад
        </button>}
        <div className="live visually-hidden" role="status">{pending === 'post' ? 'Сохраняем…' : pending ? 'Обновляем…' : ''}</div>

        {mountedScreen && errorBlock}
        {mountedScreen && (
          <ScreenContent key={topic ? `library:${topic}` : JSON.stringify(route)} screen={mountedScreen} headingRef={heading} studied={studied} photos={photos}
            disabled={Boolean(pending || failure?.checkResult)}
            onNavigate={navigate} onAction={onAction} onExternal={openExternal} onClose={close} onStudy={study} />
        )}

        {!mountedScreen && (failure || !authorized) && (
          <StateScreen kind={authorized ? stateKind(failure?.status) : 'telegram'} detail={failure?.text}
            headingRef={heading} onRetry={authorized ? () => void run(currentRoute()) : undefined}
            onClose={telegram?.close ? close : undefined} />
        )}

        {!mountedScreen && !failure && authorized && (
          <StaticHero title={stateTitle} headingRef={heading} loading={loading}
            text={loading ? 'Загружаем ваши задания и прогресс' : undefined}>
            {loading && <LoadingBarbell />}
          </StaticHero>
        )}


        {loading && (
          <div className="content" aria-hidden="true">
            <div className="skel"><i style={{ width: '46%' }} /><i style={{ width: '88%' }} /><i style={{ width: '70%' }} /></div>
            <div className="skel"><i style={{ width: '38%' }} /><i style={{ width: '92%' }} /><i style={{ width: '64%' }} /><i style={{ width: '80%' }} /></div>
            <div className="skel"><i style={{ width: '52%' }} /><i style={{ width: '76%' }} /></div>
          </div>
        )}

      </main>

      {showNavigation && <nav className="dock" aria-label="Основные разделы">
        {mainLinks.map(navigationLink)}
      </nav>}
    </div>
  )
}

async function boot() {
  const fixture = fixtureName(window.location.search, import.meta.env.DEV)
  const api = import.meta.env.DEV && fixture
    ? (await import('./dev')).createFixtureApi(fixture)
    : createHabitsApi(telegram?.initData ?? '')
  createRoot(document.getElementById('root')!).render(<App api={api} fixture={fixture} />)
}

void boot()
