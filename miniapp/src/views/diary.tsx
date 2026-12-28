import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type KeyboardEvent, type MouseEvent, type Ref, type TouchEvent } from 'react'
import type { Action, View } from '../api'
import { Icon } from '../icons'
import { actionBlocked, useActivate, useEnv } from './context'
import { t } from '../texts'
import { closeDialog, openDialog } from '../dialog'
import { ActionButton, Arrow, Ring } from './parts'

type Of<T extends View['type']> = Extract<View, { type: T }>

/** Фото из кэша: object URL живёт, пока картинка на экране. */
function usePhoto(src: string) {
  const { photos } = useEnv()
  const subscribe = useCallback((listener: () => void) => photos.subscribe(src, listener), [photos, src])
  const state = useSyncExternalStore(subscribe, () => photos.read(src))
  const [url, setUrl] = useState<string>()
  const blob = state?.blob
  useLayoutEffect(() => {
    if (!blob) return
    const next = URL.createObjectURL(blob)
    setUrl(next)
    return () => {
      URL.revokeObjectURL(next)
      setUrl(undefined)
    }
  }, [blob])
  return { url, failed: state?.failed === true, retry: () => photos.retry(src) }
}

function DayArrow({ link, icon, label, empty }: { link?: Action; icon: string; label: string; empty: string }) {
  const env = useEnv()
  const activate = useActivate()
  return (
    <button type="button" className="ddarrow" aria-label={link ? `${label}: ${link.label}` : empty}
      disabled={actionBlocked(link, env.disabled)} onClick={() => link && activate(link)}>
      <Icon name={icon} />
    </button>
  )
}

export function DiaryDayView({ view }: { view: Of<'diary_day'> }) {
  return (
    <nav className="dday" aria-label="Выбор дня">
      <DayArrow link={view.prev} icon="back" label="Предыдущий день с записями" empty="Более ранних записей нет" />
      <div>
        <b>{view.label}</b>
        <small>{view.date}</small>
      </div>
      <DayArrow link={view.next} icon="chevron-right" label="Следующий день" empty="Более поздних записей нет" />
    </nav>
  )
}

function PhotoTile({ src, name, more, onOpen }: {
  src: string
  name: string
  more: number
  onOpen: (opener: HTMLButtonElement) => void
}) {
  const { url, failed, retry } = usePhoto(src)
  return (
    <button type="button" className={`ph${url ? '' : failed ? ' ph--failed' : ' ph--loading'}`}
      aria-label={failed ? `${name}: не загрузилось, повторить` : `${name}${more ? `, и ещё ${more}` : ''}: открыть`}
      onClick={event => (failed ? retry() : onOpen(event.currentTarget))}>
      {url && <img src={url} alt="" />}
      {failed && <span className="ph-error">{t('app.diary.photo_failed')}<small>{t('app.diary.photo_retry')}</small></span>}
      {more > 0 && !failed && <span className="ph-more" aria-hidden="true">+{more}</span>}
    </button>
  )
}

/** Просмотр фото записи на весь экран. */
function PhotoViewer({ photos, start, name, onClose }: { photos: string[]; start: number; name: string; onClose: () => void }) {
  const [index, setIndex] = useState(start)
  const dialog = useRef<HTMLDialogElement>(null)
  const touch = useRef<number | undefined>(undefined)
  const shown = Math.min(index, photos.length - 1)
  const { url, failed, retry } = usePhoto(photos[shown])
  const many = photos.length > 1
  const close = () => dialog.current && closeDialog(dialog.current)
  const step = (delta: number) => setIndex((shown + delta + photos.length) % photos.length)

  useEffect(() => {
    const node = dialog.current
    if (node) openDialog(node)
  }, [])

  return (
    <dialog ref={dialog} className="viewer" aria-label={name} onClose={onClose}
      onClick={(event: MouseEvent<HTMLDialogElement>) => {
        // Тап по фону вокруг фото закрывает просмотр.
        if (!(event.target as Element).closest('img, button')) close()
      }}
      onKeyDown={(event: KeyboardEvent) => {
        if (many && event.key === 'ArrowLeft') step(-1)
        if (many && event.key === 'ArrowRight') step(1)
      }}
      onTouchStart={(event: TouchEvent) => { touch.current = event.touches.length === 1 ? event.touches[0].clientX : undefined }}
      onTouchEnd={(event: TouchEvent) => {
        if (!many || touch.current === undefined) return
        const delta = event.changedTouches[0].clientX - touch.current
        if (Math.abs(delta) > 50) step(delta > 0 ? -1 : 1)
      }}>
      <div className="viewer-top">
        <span role="status">{many ? `${shown + 1} / ${photos.length}` : ''}</span>
        <button type="button" aria-label="Закрыть" onClick={close}>✕</button>
      </div>
      <div className="viewer-stage">
        {url ? <img src={url} alt={`Фото ${shown + 1} из ${photos.length}`} />
          : failed ? <button type="button" className="viewer-retry" onClick={retry}>{t('app.diary.photo_failed_full')}</button>
          : <p>{t('app.diary.photo_loading')}</p>}
      </div>
      {many && (
        <div className="viewer-nav">
          <button type="button" aria-label="Предыдущее фото" onClick={() => step(-1)}><Icon name="back" /></button>
          <button type="button" aria-label="Следующее фото" onClick={() => step(1)}><Icon name="chevron-right" /></button>
        </div>
      )}
    </dialog>
  )
}

export function DiaryEntryView({ view }: { view: Of<'diary_entry'> }) {
  const [open, setOpen] = useState<number>()
  const opener = useRef<HTMLButtonElement>(null)
  const shown = view.photos.slice(0, 4)
  const name = `${view.unset ? 'Приём не выбран' : view.meal}, ${view.time}`
  return (
    <article className={`dentry${view.unset ? ' dentry--unset' : ''}`} aria-label={name}>
      {shown.length > 0 && (
        <div className={`dphotos n${shown.length}`}>
          {shown.map((src, index) => (
            <PhotoTile key={src} src={src} name={`Фото ${index + 1} из ${view.photos.length}`}
              more={index === 3 ? view.photos.length - 4 : 0}
              onOpen={button => { opener.current = button; setOpen(index) }} />
          ))}
        </div>
      )}
      <div className="dbody">
        <div className="dhead">
          <span className="dem" aria-hidden="true">{view.emoji}</span>
          <div>
            <h2>{view.unset ? 'Приём не выбран' : view.meal}</h2>
            {view.unset && <small>{t('app.diary.unset_hint')}</small>}
          </div>
          <time>{view.time}</time>
        </div>
        {view.text && <p>{view.text}</p>}
      </div>
      {open !== undefined && (
        <PhotoViewer photos={view.photos} start={open} name={name}
          onClose={() => { setOpen(undefined); opener.current?.focus() }} />
      )}
    </article>
  )
}

function ChatButton({ className }: { className: string }) {
  const env = useEnv()
  return <button type="button" className={className} onClick={() => env.onClose()}>{t('app.common.open_chat')}<Arrow /></button>
}

export function DiaryFoot() {
  return (
    <div className="dfoot">
      <p>{t('app.diary.footer')}</p>
      <ChatButton className="b" />
    </div>
  )
}

export function DiaryEmptyView({ view }: { view: Of<'diary_empty'> }) {
  return (
    <section className="card dempty">
      <svg aria-hidden="true" viewBox="0 0 200 130">
        <ellipse className="shadow" cx="100" cy="116" rx="74" ry="7" />
        <circle className="rim" cx="100" cy="62" r="52" />
        <circle className="well" cx="100" cy="62" r="35" />
        <circle cx="100" cy="62" r="5" fill="#e3194b" />
        <path className="cutlery" d="M22 20v24a10 10 0 0 0 20 0V20M32 20v90M178 20c-10 8-14 24-14 46h14v44" />
      </svg>
      <h2>{view.title}</h2>
      <p>{view.text}</p>
      <ChatButton className="b bp" />
    </section>
  )
}

function Lock({ className }: { className?: string }) {
  return (
    <svg className={className} aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
      <rect x="4.5" y="10.5" width="15" height="10.5" rx="3" />
      <path d="M8 10.5V7.5a4 4 0 0 1 8 0v3M12 14.5v2.5" />
    </svg>
  )
}

/** Закрытый дневник: шапка экрана и причина одним блоком. */
export function DiaryLockedView({ view, title, headingRef }: {
  view: Of<'diary_locked'>
  title: string
  headingRef: Ref<HTMLHeadingElement>
}) {
  return (
    <section className="dlock" aria-labelledby="screen-title">
      <Ring />
      <h1 id="screen-title" tabIndex={-1} ref={headingRef}>{title}</h1>
      <span className="dlock-icon"><Lock /></span>
      <h2>{view.title}</h2>
      {view.level !== undefined && (
        <>
          <b>{t('app.diary.unlock_level', { level: view.level })}</b>
          <div className="dscale" aria-hidden="true">
            {Array.from({ length: view.total }, (_, i) => i + 1).map(n => (
              <i key={n} className={n === view.level ? 'goal' : n < view.current ? 'done' : n === view.current ? 'now' : undefined}>
                {n === view.level && <Lock />}
              </i>
            ))}
          </div>
          <small>{t('app.diary.current_level', { current: view.current, total: view.total })}</small>
        </>
      )}
      <p>{view.text}</p>
      <ActionButton action={view.open} className="dlock-open" />
    </section>
  )
}
