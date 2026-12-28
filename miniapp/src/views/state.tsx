import type { Ref } from 'react'
import defaults from '../texts.json'
import { ErrorBoundary } from '../boundary'
import { t, type TextKey } from '../texts'
import { StaticHero } from './heroes'
import { LoadingBarbell } from './parts'

/** Вид экрана-состояния: по статусу ответа сервера или отсутствию Telegram. */
export type StateKind = 'session' | 'access' | 'network' | 'screen' | 'telegram'
/** Имена для предпросмотра в админке; тот же список — в natrium/seed/text_sections.py (STATES). */
export type PreviewState = StateKind | 'loading'

export function stateKind(status: number | undefined): StateKind {
  if (status === 401) return 'session'
  if (status === 403) return 'access'
  if (status === undefined || status === 0 || status >= 500) return 'network'
  return 'screen'
}

const copy: Record<StateKind, { badge: string; title: TextKey; text: TextKey }> = {
  session: { badge: '🔑', title: 'app.state.session_title', text: 'app.state.session_text' },
  access: { badge: '🔒', title: 'app.state.access_title', text: 'app.state.access_text' },
  network: { badge: '📡', title: 'app.state.network_title', text: 'app.state.network_text' },
  screen: { badge: '🧭', title: 'app.state.screen_title', text: 'app.state.screen_text' },
  telegram: { badge: '✈️', title: 'app.state.telegram_title', text: 'app.state.telegram_text' },
}

/** Ожидание первого ответа: шапка со штангой и заготовки карточек. */
export function LoadingState({ headingRef }: { headingRef: Ref<HTMLHeadingElement> }) {
  return (
    <>
      <StaticHero title={t('app.state.loading')} headingRef={headingRef} loading text={t('app.state.loading_text')}>
        <LoadingBarbell />
      </StaticHero>
      <div className="content" aria-hidden="true">
        <div className="skel"><i style={{ width: '46%' }} /><i style={{ width: '88%' }} /><i style={{ width: '70%' }} /></div>
        <div className="skel"><i style={{ width: '38%' }} /><i style={{ width: '92%' }} /><i style={{ width: '64%' }} /><i style={{ width: '80%' }} /></div>
        <div className="skel"><i style={{ width: '52%' }} /><i style={{ width: '76%' }} /></div>
      </div>
    </>
  )
}

/** Упавшая штанга: гриф на полу и откатившийся блин. */
function DroppedBarbell({ badge }: { badge: string }) {
  return (
    <div className="fall" aria-hidden="true">
      <svg viewBox="0 0 320 150">
        <line x1="14" y1="134" x2="306" y2="134" className="fall-floor" />
        <g className="fall-bar">
          <g transform="rotate(-7 150 112)">
            <rect x="26" y="106" width="226" height="8" rx="4" className="fall-grip" />
            <rect x="44" y="99" width="10" height="22" rx="3" className="fall-collar" />
            <rect x="56" y="72" width="14" height="76" rx="6" fill="#e3194b" />
            <rect x="74" y="80" width="12" height="60" rx="5" className="fall-dark" />
            <rect x="90" y="88" width="8" height="44" rx="4" fill="#e3194b" />
            <rect x="214" y="99" width="10" height="22" rx="3" className="fall-collar" />
            <rect x="200" y="88" width="8" height="44" rx="4" fill="#e3194b" />
          </g>
        </g>
        <g className="fall-plate">
          <circle cx="270" cy="106" r="28" fill="#e3194b" />
          <circle cx="270" cy="106" r="19" fill="none" stroke="#ffffff" strokeOpacity="0.35" strokeWidth="2" />
          <circle cx="270" cy="106" r="7" className="fall-hole" />
          <rect x="268" y="80" width="4" height="9" rx="2" fill="#ffffff" fillOpacity="0.6" />
        </g>
      </svg>
      <span className="fall-badge">{badge}</span>
    </div>
  )
}

export function StateScreen({ kind, detail, headingRef, onRetry, onClose }: {
  kind: StateKind
  detail?: string
  headingRef: Ref<HTMLHeadingElement>
  onRetry?: () => void
  onClose?: () => void
}) {
  const { badge } = copy[kind]
  const title = t(copy[kind].title)
  const text = t(copy[kind].text)
  const closeFirst = kind === 'session' || kind === 'access'
  const note = kind === 'screen' && detail ? detail : undefined
  return (
    <section className={`state state--${kind}`} aria-labelledby="screen-title">
      <DroppedBarbell badge={badge} />
      <h1 id="screen-title" tabIndex={-1} ref={headingRef}>{title}</h1>
      <p role="alert">{text}</p>
      {note && <p className="state-note">{note}</p>}
      {(onRetry || onClose) && (
        <div className="state-acts">
          {closeFirst && onClose && <button type="button" className="big" onClick={onClose}>{t('app.state.to_bot')}</button>}
          {onRetry && <button type="button" className={closeFirst ? 'b' : 'big'} onClick={onRetry}>
            {t(closeFirst ? 'app.state.retry' : 'app.common.refresh')}
          </button>}
          {!closeFirst && onClose && <button type="button" className="b" onClick={onClose}>{t('app.common.close')}</button>}
        </div>
      )}
    </section>
  )
}

type Crash = { headingRef?: Ref<HTMLHeadingElement>; onRetry?: () => void; onClose?: () => void }

/** Запасной вид на случай, когда не рисуется и сам `StateScreen`: заводские подписи без `t()`. */
function BareCrash({ onRetry, onClose }: Crash) {
  return (
    <section className="state state--screen">
      <h1>{defaults['app.state.screen_title']}</h1>
      <div className="state-acts">
        {onRetry && <button type="button" className="big" onClick={onRetry}>{defaults['app.common.refresh']}</button>}
        {onClose && <button type="button" className="b" onClick={onClose}>{defaults['app.common.close']}</button>}
      </div>
    </section>
  )
}

/** Что показать вместо экрана, упавшего при отрисовке. */
export function CrashScreen({ headingRef, onRetry, onClose }: Crash) {
  return (
    <ErrorBoundary fallback={<BareCrash onRetry={onRetry} onClose={onClose} />}>
      <StateScreen kind="screen" headingRef={headingRef ?? null} onRetry={onRetry} onClose={onClose} />
    </ErrorBoundary>
  )
}
