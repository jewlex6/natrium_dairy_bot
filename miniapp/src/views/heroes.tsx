import { Fragment, type ReactNode, type Ref } from 'react'
import type { Hero, Screen } from '../api'
import { parts, plural, t } from '../texts'
import { ActionButton, Barbell, DifficultyTag, LevelTag, Ring, WeekBell } from './parts'

function Flame() {
  return (
    <svg className="flame" aria-hidden="true" viewBox="0 0 56 64">
      <path d="M28 3c6 14 20 22 20 38a20 20 0 0 1-40 0c0-9 5-15 10-19 0 7 3 11 7 12-2-11 0-21 3-31z" fill="#e3194b" />
      <path d="M28 31c5 6 9 10 9 16a9 9 0 0 1-18 0c0-5 4-9 9-16z" fill="#ffc2d0" />
    </svg>
  )
}

const bookSizes = ['', 't', 's', '', 's', 't']

/** Паутина в правом верхнем углу полки; книги всегда рисуются поверх неё. */
function Web() {
  return (
    <svg className="web" viewBox="0 0 70 66" width="70" height="66" aria-hidden="true">
      <path d="M70 0L4.1 3.5M70 0L14.8 23.4M70 0L23.3 46.7M70 0L46.6 55.2M70 0L66.5 65.9M54 .8Q56.6 3.1 55.3 6.3Q58.6 7.7 58.7 11.3Q62.3 11.4 63.7 14.7Q66.9 13.4 69.2 16M40 1.6Q44.9 5.8 42.4 11.7Q48.6 14.4 48.8 21.2Q55.6 21.4 58.3 27.6Q64.2 25.1 68.4 30M26.1 2.3Q33.1 8.5 29.5 17.2Q38.6 21.2 38.9 31.1Q48.8 31.4 52.8 40.5Q61.5 36.9 67.7 43.9M13.1 3Q22.2 11 17.5 22.3Q29.4 27.4 29.7 40.3Q42.6 40.6 47.7 52.5Q59 47.8 67 56.9" />
      <g className="spider">
        <path d="M-2-1.6Q-5-3.6-6.5-6.2M-2-.5Q-5-1.3-6.5-1.9M-2 .6Q-5 1.6-6.5 2.6M-2 1.6Q-5 3.6-6.5 6.4M2-1.6Q5-3.6 6.5-6.2M2-.5Q5-1.3 6.5-1.9M2 .6Q5 1.6 6.5 2.6M2 1.6Q5 3.6 6.5 6.4" />
        <circle cy="1.6" r="3" /><circle cy="-2.2" r="1.9" />
      </g>
    </svg>
  )
}

/** Деревянная полка: по книге на материал (не больше 40), лишние ряды встают на свои доски. */
function Bookshelf({ studied, total }: { studied: number; total: number }) {
  const shown = Math.min(Math.max(total, 0), 40)
  return (
    <div className="bshelf" role="img" aria-label={shown ? `Изучено ${studied} из ${total}` : 'Книги скоро появятся'}>
      <Web />
      {shown === 0 && <em>{t('app.library.shelf_empty')}</em>}
      {Array.from({ length: shown }, (_, i) => (
        <i key={i} className={`${i < studied ? `on c${i % 4}` : 'off'} ${bookSizes[i % bookSizes.length]}`.trim()} />
      ))}
    </div>
  )
}

const dayMarks: Record<string, string> = { done: '✓', frozen: '❄️', missed: '×' }
const dayClasses: Record<string, string> = { done: 'ok', frozen: 'fr', today: 'now', missed: 'miss', off: 'off', future: '' }

function Progress({ label, value, total }: { label: string; value: number; total: number }) {
  const safe = Math.max(0, Math.min(value, total))
  return (
    <>
      <div className="stp"><span>{label}</span><b>{value} / {total}</b></div>
      <div className="bar" role="progressbar" aria-label={t('app.path.progress')} aria-valuemin={0} aria-valuemax={total} aria-valuenow={safe}>
        <i style={{ width: `${total > 0 ? (safe / total) * 100 : 0}%` }} />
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
        {show && <Progress label={t('app.path.progress')} value={progress.current} total={progress.total} />}
      </section>
    )
  }

  switch (hero.type) {
    case 'streak':
      return (
        <section className="hero" aria-labelledby="screen-title">
          <Ring />
          {heading(screen?.title ?? '', 'visually-hidden')}
          <p>{t('app.home.week_stage', { week: hero.week, stage: hero.stage })}</p>
          <div className="streak">
            <Flame />
            <div><b>{hero.streak}</b><small>{plural('app.home.streak_days', hero.streak)}</small><span className="status">{hero.status}</span></div>
            <div className="pts"><b>{hero.points}</b><small>{plural('app.home.points', hero.points)}</small></div>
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
              <span>{t('app.tasks.this_week')}<b>{hero.week_done ?? 0} / {hero.week_total}</b></span>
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
          {hero.total > 0 && <Progress label={t('app.path.progress_done')} value={hero.done} total={hero.total} />}
        </section>
      )
    case 'shelf':
      return (
        <section className="hero" aria-labelledby="screen-title">
          <Ring />
          {heading(`${hero.emoji} ${hero.title}`)}
          <p>{hero.text}</p>
          <Bookshelf studied={hero.studied} total={hero.total} />
          <div className="shelf-m">
            <span>{t('app.library.shelf_mine')}</span>
            <span>{parts('app.library.shelf_count', { count: <Fragment key="count"><b>{hero.studied}</b> / {hero.total}</Fragment> })}</span>
          </div>
          {hero.hint && <div className="goalm"><span aria-hidden="true">🏅</span><div>{hero.hint}</div></div>}
        </section>
      )
    case 'onboarding': {
      const done = hero.step >= hero.steps
      return (
        <section className="hero" aria-labelledby="screen-title">
          <Ring />
          {hero.back && <ActionButton action={hero.back} className="hero-back"><span aria-hidden="true">‹</span> {t('app.common.back')}</ActionButton>}
          {heading(hero.title)}
          {hero.text && <p>{hero.text}</p>}
          <Barbell step={hero.step} steps={hero.steps} className={done ? 'up' : undefined} />
          <div className="stp"><span>{done ? t('app.onboarding.all_ready') : `${t('app.onboarding.step', { n: hero.step })}${hero.label ? ` · ${hero.label}` : ''}`}</span><b>{hero.step} / {hero.steps}</b></div>
        </section>
      )
    }
    default:
      return (
        <section className="hero" aria-labelledby="screen-title">
          <Ring />
          {heading(hero.title)}
          {hero.text && <p>{hero.text}</p>}
          {progress && <Progress label={t('app.path.progress')} value={progress.current} total={progress.total} />}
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
