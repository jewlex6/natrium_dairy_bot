import type { ReactNode, Ref } from 'react'
import type { Hero, Screen } from '../api'
import { plural } from '../format'
import { ActionButton, Barbell, DifficultyTag, LevelTag, Ring, WeekBell } from './parts'

function Flame() {
  return (
    <svg className="flame" aria-hidden="true" viewBox="0 0 56 64">
      <path d="M28 3c6 14 20 22 20 38a20 20 0 0 1-40 0c0-9 5-15 10-19 0 7 3 11 7 12-2-11 0-21 3-31z" fill="#e3194b" />
      <path d="M28 31c5 6 9 10 9 16a9 9 0 0 1-18 0c0-5 4-9 9-16z" fill="#ffc2d0" />
    </svg>
  )
}

const dayMarks: Record<string, string> = { done: '✓', frozen: '❄️', missed: '×' }
const dayClasses: Record<string, string> = { done: 'ok', frozen: 'fr', today: 'now', missed: 'miss', off: 'off', future: '' }

function Progress({ label, value, total }: { label: string; value: number; total: number }) {
  const safe = Math.max(0, Math.min(value, total))
  return (
    <>
      <div className="stp"><span>{label}</span><b>{value} / {total}</b></div>
      <div className="bar" role="progressbar" aria-label="Прогресс" aria-valuemin={0} aria-valuemax={total} aria-valuenow={safe}>
        <i style={{ width: `${(safe / total) * 100}%` }} />
      </div>
    </>
  )
}

/** Шапка экрана: типизированная `hero` либо прежние title/subtitle/progress. */
export function HeroBlock({ hero, screen, headingRef }: {
  hero?: Hero
  screen?: Pick<Screen, 'title' | 'subtitle' | 'progress'>
  headingRef: Ref<HTMLHeadingElement>
}) {
  const progress = screen?.progress && Number.isFinite(screen.progress.current) && screen.progress.total > 0 ? screen.progress : undefined
  const heading = (text: string, className?: string) => (
    <h1 id="screen-title" tabIndex={-1} ref={headingRef} className={className}>{text}</h1>
  )

  if (!hero) {
    const progress = screen?.progress
    const show = progress && Number.isFinite(progress.current) && Number.isFinite(progress.total) && progress.total > 0
    return (
      <section className="hero" aria-labelledby="screen-title">
        <Ring />
        {heading(screen?.title ?? '')}
        {screen?.subtitle && <p>{screen.subtitle}</p>}
        {show && <Progress label="Прогресс" value={progress.current} total={progress.total} />}
      </section>
    )
  }

  switch (hero.type) {
    case 'streak':
      return (
        <section className="hero" aria-labelledby="screen-title">
          <Ring />
          {heading(screen?.title ?? '', 'visually-hidden')}
          <p>Неделя {hero.week} · Этап {hero.stage}</p>
          <div className="streak">
            <Flame />
            <div><b>{hero.streak}</b><small>{plural(hero.streak, ['день подряд', 'дня подряд', 'дней подряд'])}</small><span className="status">{hero.status}</span></div>
            <div className="pts"><b>{hero.points}</b><small>{plural(hero.points, ['очко', 'очка', 'очков'])}</small></div>
          </div>
          <div className="week" aria-label="Эта неделя">
            {hero.days.map((day, index) => (
              <span key={index}><i className={dayClasses[day.state] || undefined}>{dayMarks[day.state]}</i>{day.label}</span>
            ))}
          </div>
        </section>
      )
    case 'task':
      return (
        <section className="hero thero" aria-labelledby="screen-title">
          <Ring />
          <span className="em" aria-hidden="true">{hero.emoji}</span>
          {heading(hero.title)}
          <div className="tags">
            <LevelTag level={hero.level} /><DifficultyTag value={hero.difficulty} />
            <span className="newb tint">{hero.direction}</span>
          </div>
          {hero.week_total !== undefined && hero.week_total > 0 && (
            <div className="wkp">
              <span>Эта неделя<b>{hero.week_done ?? 0} / {hero.week_total}</b></span>
              <WeekBell done={hero.week_done ?? 0} total={hero.week_total} dark />
            </div>
          )}
        </section>
      )
    case 'direction':
      return (
        <section className="hero" aria-labelledby="screen-title">
          <Ring />
          {heading(`${hero.emoji} ${hero.title}`)}
          <p>{hero.text}</p>
          {hero.total > 0 && <Progress label="Пройдено" value={hero.done} total={hero.total} />}
        </section>
      )
    case 'shelf': {
      const shown = Math.min(Math.max(hero.total, 0), 40)
      return (
        <section className="hero" aria-labelledby="screen-title">
          <Ring />
          {heading(`${hero.emoji} ${hero.title}`)}
          <p>{hero.text}</p>
          <div className="shelf" aria-hidden="true">
            {Array.from({ length: shown }, (_, i) => <i key={i} className={i < hero.studied ? 'on' : undefined} />)}
          </div>
          <div className="shelf-m"><span>Твоя полка</span><span><b>{hero.studied}</b> / {hero.total} изучено</span></div>
          {hero.hint && <div className="goalm"><span aria-hidden="true">🏅</span><div>{hero.hint}</div></div>}
        </section>
      )
    }
    case 'onboarding': {
      const done = hero.step >= hero.steps
      return (
        <section className="hero" aria-labelledby="screen-title">
          <Ring />
          {hero.back && <ActionButton action={hero.back} className="hero-back"><span aria-hidden="true">‹</span> Назад</ActionButton>}
          {heading(hero.title)}
          {hero.text && <p>{hero.text}</p>}
          <Barbell step={hero.step} steps={hero.steps} className={done ? 'up' : undefined} />
          <div className="stp"><span>{done ? 'Всё готово' : `Шаг ${hero.step}${hero.label ? ` · ${hero.label}` : ''}`}</span><b>{hero.step} / {hero.steps}</b></div>
        </section>
      )
    }
    default:
      return (
        <section className="hero" aria-labelledby="screen-title">
          <Ring />
          {heading(hero.title)}
          {hero.text && <p>{hero.text}</p>}
          {progress && <Progress label="Прогресс" value={progress.current} total={progress.total} />}
        </section>
      )
  }
}

/** Шапка служебных состояний: загрузка, ошибка, «Откройте в Telegram». */
export function StaticHero({ title, text, headingRef, children, loading }: {
  title: string
  text?: string
  headingRef: Ref<HTMLHeadingElement>
  children?: ReactNode
  loading?: boolean
}) {
  return (
    <section className={`hero${loading ? ' hero--loading' : ''}`} aria-labelledby="screen-title">
      <Ring />
      {children}
      <h1 id="screen-title" tabIndex={-1} ref={headingRef}>{title}</h1>
      {text && <p>{text}</p>}
    </section>
  )
}
