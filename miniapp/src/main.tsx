import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { createHabitsApi, HabitsError, httpsLink, type Route, type Screen } from './api'
import { createBackgroundPosts } from './background'
import { ErrorBoundary } from './boundary'
import { sendCommand, type Sent } from './commands'
import { closeDialog } from './dialog'
import { createPhotoStore } from './photos'
import { actionAt, actionPath, fixtureName, heroOf } from './contract'
import { ScreenContent } from './ScreenContent'
import { Dock, MoreMenu } from './AppNav'
import { currentRoute, historyDepth, mainLinks, moreLinks, sameRoute, screenRoute, shelfTopic, writeHistory } from './navigation'
import { applyTheme, bindBackButton } from './telegram'
import { Icon } from './icons'
import { CrashScreen, LoadingState, StateScreen, stateKind } from './views/state'
import { embeddedTexts, setTexts, t } from './texts'
import '@fontsource-variable/manrope/index.css'
import '@fontsource-variable/unbounded/index.css'
import logoUrl from './assets/logo.svg'
import './style.css'

const telegram = window.Telegram?.WebApp
const forcedTheme = import.meta.env.DEV ? new URLSearchParams(window.location.search).get('theme') : null
applyTheme(telegram, document.documentElement, forcedTheme)

type HabitsApi = ReturnType<typeof createHabitsApi>
/** `done` разрешается, когда запрос закончен: его ждёт фоновая отправка. */
type Request = { kind: 'get' | 'post'; controller: AbortController; done: Promise<void> }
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
  /** 401: `initData` у открытого приложения не меняется, поэтому действия больше не пройдут. */
  const [expired, setExpired] = useState(false)
  const expiredRef = useRef(false)
  const failureRef = useRef<Failure | undefined>(undefined)
  const showNotice = useRef(false)
  const request = useRef<Request | undefined>(undefined)
  const deferredPop = useRef(false)
  const focusNext = useRef(false)
  const heading = useRef<HTMLHeadingElement>(null)
  const lastRead = useRef(0)
  const viewRef = useRef<View | undefined>(undefined)
  viewRef.current = view
  /** Фоновый POST закончился, пока шёл другой запрос: тот мог получить токены до него, экран надо перечитать. */
  const staleAfter = useRef(false)
  /** Ошибка на экране. Ref меняется сразу: фоновая отправка читает его раньше перерисовки. */
  const report = useCallback((next?: Failure) => {
    failureRef.current = next
    setFailure(next)
  }, [])
  const expire = useCallback((error: unknown) => {
    if (!(error instanceof HabitsError) || error.status !== 401) return
    expiredRef.current = true
    setExpired(true)
    setMenuOpen(false)
  }, [])
  const background = useMemo(() => createBackgroundPosts({
    post: token => api.post(token, undefined, new AbortController().signal),
    read: target => api.get(target, new AbortController().signal),
    shown: () => viewRef.current,
    request: () => request.current?.done,
    apply: screen => {
      const shown = viewRef.current
      if (!shown) return
      if (request.current) staleAfter.current = true
      setTexts(screen.texts)
      viewRef.current = { route: shown.route, screen }
      setView(viewRef.current)
    },
    stale: () => { staleAfter.current = true },
    blocked: () => expiredRef.current || Boolean(failureRef.current?.checkResult),
    failed: expire,
    lost: action => setStudied(previous => {
      const next = new Set(previous)
      next.delete(action)
      return next
    }),
  }), [api, expire])
  const photos = useMemo(() => createPhotoStore(api.photo), [api])
  const authorized = Boolean(telegram?.initData) || Boolean(fixture)

  const run = useCallback(async (requested: Route, command?: { action: string; value?: string }): Promise<boolean> => {
    if (!authorized || expiredRef.current || request.current?.kind === 'post' || (command && request.current)) return false
    request.current?.controller.abort()
    let release = () => {}
    const done = new Promise<void>(resolve => { release = resolve })
    const job: Request = { kind: command ? 'post' : 'get', controller: new AbortController(), done }
    request.current = job
    setPending(job.kind)
    report(undefined)
    setRoute(requested)
    try {
      const { screen: result, stale }: Sent = command
        ? await sendCommand(api, requested, command, job.controller.signal)
        : { screen: await api.get(requested, job.controller.signal) }
      if (request.current !== job || deferredPop.current) return false
      const resolved = screenRoute(requested, result.page)
      if (!sameRoute(requested, resolved)) {
        const resetDepth = requested.page === 'onboarding' || resolved.page === 'onboarding'
        writeHistory(resolved, 'replace', resetDepth ? 0 : historyDepth())
        focusNext.current = true
        window.scrollTo(0, 0)
      }
      setTexts(result.texts)
      setRoute(resolved)
      let screen = result
      if (stale) {
        // Окно поверх экрана спрятало бы сообщение.
        const dialog = document.querySelector<HTMLDialogElement>('dialog[open]')
        if (dialog) closeDialog(dialog)
        screen = { ...result, notice: stale.message ?? t('app.state.stale_retry') }
        showNotice.current = true
      }
      viewRef.current = { route: resolved, screen }
      setView(viewRef.current)
      return !stale
    } catch (error) {
      if (request.current !== job || deferredPop.current) return false
      const uncertain = Boolean(command && error instanceof HabitsError && !error.rejected
        && (error.status === 0 || error.status >= 500))
      expire(error)
      report({
        text: error instanceof HabitsError ? error.message : t('app.state.refresh_failed'),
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
      // Последним: ждущий фон должен увидеть уже следующий запрос, если он начался.
      release()
    }
  }, [api, authorized, background, expire, report])

  const navigate = useCallback((next: Route, mode: 'push' | 'replace' | 'stay' = 'push') => {
    if (expiredRef.current || request.current?.kind === 'post') return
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
    // Ссылка открывается и тогда, но отметка не уйдёт: не показываем «изучено».
    if (expiredRef.current || failureRef.current?.checkResult) return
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
      closeDialog(viewer)
      return
    }
    if (expiredRef.current || request.current?.kind === 'post') return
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
  const blocked = Boolean(pending || expired || failure?.checkResult)
  stepBackBlocked.current = blocked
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

  // Сообщение стоит вверху экрана, а нажимают часто внизу.
  useEffect(() => {
    if (expired) document.querySelector('.err')?.scrollIntoView({ block: 'nearest' })
  }, [expired])
  useEffect(() => {
    if (!showNotice.current) return
    showNotice.current = false
    document.querySelector('.content > .notice')?.scrollIntoView({ block: 'nearest' })
  }, [view])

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

  const linkProps = { current: route.page, busy: pending === 'post' || expired, onNavigate: navigate }

  const sectionLink = [...mainLinks, ...moreLinks].find(link => link.page === route.page)
  const sectionKey = sectionLink?.title ?? sectionLink?.label
  const closeButton = (className: string) => telegram?.close
    && <button type="button" className={className} onClick={() => telegram.close?.()}>{t('app.common.close')}</button>
  const errorBlock = expired ? (
    // Без «Обновить»: она даст тот же 401.
    <div className="err">
      <p role="alert">{t('app.state.fallback_session')}</p>
      <div className="acts">{closeButton('b bp')}</div>
    </div>
  ) : failure && (
    <div className="err">
      <p role="alert">{failure.text}{failure.checkResult && ` ${t('app.state.check_result')}`}</p>
      <div className="acts">
        <button type="button" className="b" onClick={() => void run(currentRoute())}>{t('app.common.refresh')}</button>
        {closeButton('b')}
      </div>
    </div>
  )
  const loading = authorized && !mountedScreen && !failure && !expired
  const retry = authorized && !expired ? () => void run(currentRoute()) : undefined

  return (
    <div className={`app${showNavigation ? ' app--navigation' : ''}${pending === 'post' ? ' app--busy' : ''}`}>
      <header className="top">
        <div className="logo"><img src={logoUrl} alt="natrium" width="85" height="40" /></div>
        {authorized && (
          <>
            {!expired && (
              <button type="button" className="ib" aria-label="Обновить" aria-busy={pending === 'get' || undefined}
                disabled={Boolean(pending)} onClick={() => void run(currentRoute())}>
                <Icon name="refresh" className="refresh-icon" />
              </button>
            )}
            {showNavigation && <MoreMenu {...linkProps} open={menuOpen} setOpen={setMenuOpen} />}
          </>
        )}
      </header>
      {menuOpen && <div className="scrim" aria-hidden="true" onClick={() => setMenuOpen(false)} />}

      <main id="main">
        {showBack && <button className="back" type="button" onClick={back} disabled={pending === 'post' || expired}>
          <Icon name="back" /> {t('app.common.back')}
        </button>}
        <div className="live visually-hidden" role="status">{pending === 'post' ? 'Сохраняем…' : pending ? 'Обновляем…' : ''}</div>

        {mountedScreen && errorBlock}
        {mountedScreen && (
          <ErrorBoundary resetKeys={[JSON.stringify(route), mountedScreen]}
            fallback={<CrashScreen headingRef={heading} onRetry={retry} onClose={telegram?.close ? close : undefined} />}>
            <ScreenContent key={topic ? `library:${topic}` : JSON.stringify(route)} screen={mountedScreen} headingRef={heading} studied={studied} photos={photos}
              disabled={blocked}
              onNavigate={navigate} onAction={onAction} onExternal={openExternal} onClose={close} onStudy={study} />
          </ErrorBoundary>
        )}

        {!mountedScreen && (failure || expired || !authorized) && (
          <StateScreen kind={!authorized ? 'telegram' : expired ? 'session' : stateKind(failure?.status)} detail={failure?.text}
            headingRef={heading} onRetry={retry} onClose={telegram?.close ? close : undefined} />
        )}

        {loading && <LoadingState headingRef={heading} />}

      </main>

      {showNavigation && <Dock {...linkProps} />}
    </div>
  )
}

async function boot() {
  // До первого ответа: экраны ошибок показывают подписи, вложенные в страницу.
  setTexts(embeddedTexts(document))
  const fixture = fixtureName(window.location.search, import.meta.env.DEV)
  const api = import.meta.env.DEV && fixture
    ? (await import('./dev')).createFixtureApi(fixture)
    : createHabitsApi(telegram?.initData ?? '')
  // Последняя граница: если упало и вне экрана, перезагрузка начинает заново. `initData` при этом остаётся
  // в адресе (hash) и в sessionStorage скрипта Telegram.
  const crash = (
    <div className="app">
      <main><CrashScreen onRetry={() => window.location.reload()} onClose={telegram?.close ? () => telegram.close?.() : undefined} /></main>
    </div>
  )
  createRoot(document.getElementById('root')!).render(
    <ErrorBoundary fallback={crash}><App api={api} fixture={fixture} /></ErrorBoundary>,
  )
}

void boot()
