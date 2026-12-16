import type { Ref } from 'react'

/** Вид экрана-состояния: по статусу ответа сервера или отсутствию Telegram. */
export type StateKind = 'session' | 'access' | 'network' | 'screen' | 'telegram'

export function stateKind(status: number | undefined): StateKind {
  if (status === 401) return 'session'
  if (status === 403) return 'access'
  if (status === undefined || status === 0 || status >= 500) return 'network'
  return 'screen'
}

const copy: Record<StateKind, { badge: string; title: string; text: string }> = {
  session: {
    badge: '🔑',
    title: 'Сессия устала',
    text: 'Приложение было открыто слишком долго. Закройте его и снова нажмите кнопку в чате с ботом — всё подтянется за секунду.',
  },
  access: {
    badge: '🔒',
    title: 'Доступ на паузе',
    text: 'Сейчас у вас нет доступа к программе. Загляните в бота — там видно, что с доступом и как его продлить.',
  },
  network: {
    badge: '📡',
    title: 'Штанга сорвалась',
    text: 'Не получилось связаться с Натриумом. Проверьте интернет и попробуйте ещё раз.',
  },
  screen: {
    badge: '🧭',
    title: 'Экран сбился',
    text: 'Пока вы смотрели, что-то поменялось. Обновите экран — покажем актуальное.',
  },
  telegram: {
    badge: '✈️',
    title: 'Откройте в Telegram',
    text: 'Откройте бота Натриум и нажмите кнопку привычек. Так приложение сможет показать ваши задачи и прогресс.',
  },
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
  const { badge, title, text } = copy[kind]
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
          {closeFirst && onClose && <button type="button" className="big" onClick={onClose}>Вернуться в бота</button>}
          {onRetry && <button type="button" className={closeFirst ? 'b' : 'big'} onClick={onRetry}>
            {closeFirst ? 'Попробовать ещё раз' : 'Обновить экран'}
          </button>}
          {!closeFirst && onClose && <button type="button" className="b" onClick={onClose}>Закрыть</button>}
        </div>
      )}
    </section>
  )
}
