/** Меню приложения: кнопка «Ещё» с разделами и нижняя панель. Общие для Mini App и предпросмотра в админке. */
import type { MouseEvent } from 'react'
import type { Route } from './api'
import { Icon } from './icons'
import { mainLinks, moreLinks, routeUrl } from './navigation'
import { t } from './texts'

type Links = { current: string; busy: boolean; onNavigate: (route: Route) => void }

function renderLink(link: (typeof mainLinks)[number], { current, busy, onNavigate }: Links) {
  const next = { page: link.page }
  const follow = (event: MouseEvent<HTMLAnchorElement>) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    onNavigate(next)
  }
  const active = current === link.page
  return (
    <a key={link.page} href={routeUrl(next, new URL(window.location.href)).href} onClick={follow}
      className={active ? 'on' : undefined} aria-label={link.title && t(link.title)}
      aria-current={active ? 'page' : undefined} aria-disabled={busy || undefined}>
      <Icon name={link.icon} className="nav-icon" />
      <span>{t(link.label)}</span>
    </a>
  )
}

export function MoreMenu({ open, setOpen, ...links }: Links & { open: boolean; setOpen: (open: boolean) => void }) {
  return (
    <div className="menu-wrap" onBlur={event => {
      if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false)
    }}>
      <button type="button" className="pill" aria-expanded={open} aria-controls="more-navigation"
        onClick={() => setOpen(!open)}
        onKeyDown={event => { if (event.key === 'Escape') setOpen(false) }}>
        {t('app.nav.more')} <Icon name="chevron" className="chevron" />
      </button>
      <nav id="more-navigation" className="menu" aria-label="Другие разделы" hidden={!open}
        onKeyDown={event => {
          if (event.key !== 'Escape') return
          setOpen(false)
          const trigger = event.currentTarget.previousElementSibling
          if (trigger instanceof HTMLElement) trigger.focus()
        }}>
        {moreLinks.map(link => renderLink(link, links))}
      </nav>
    </div>
  )
}

export function Dock(links: Links) {
  return (
    <nav className="dock" aria-label="Основные разделы">
      {mainLinks.map(link => renderLink(link, links))}
    </nav>
  )
}
