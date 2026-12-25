import { useMemo, type Ref } from 'react'
import type { Card, Route, Screen, View } from './api'
import { groupCards, heroOf, viewOf } from './contract'
import { ViewContext, type NavigateMode, type ViewEnv } from './views/context'
import { HeroBlock } from './views/heroes'
import { LegacyCard } from './views/legacy'
import { DiaryDayView, DiaryEmptyView, DiaryEntryView, DiaryFoot, DiaryLockedView } from './views/diary'
import type { PhotoStore } from './photos'
import { t } from './texts'
import { ChallengesView, ChecklistView, NextChecklistView, SectionsView } from './views/home'
import { SurveyView } from './views/survey'
import { LadderView, RopeCurrent, RopeView, TransitionView } from './views/path'
import { DonutsView, ExplainView, MedalView, PlatesView, PointsView } from './views/stats'
import { FilterView, LevelsRowView, PagerView, TopicView } from './views/library'
import { CouponsView, HeadingView, MaterialView, PrepView, TaskView, TaskWhatView, WhyView } from './views/tasks'
import { FinishView, GoalView, ModeView, RemindersView, SetupView, TimeView, TimezoneView } from './views/settings'

/** Компонент для известного типа `view`. */
function CardView({ card, view }: { card: Card; view: View }) {
  switch (view.type) {
    case 'checklist': return <ChecklistView view={view} />
    case 'freeze_purchase': return null // приходит внутри `points`: блок «Заморозки» в статистике
    case 'next_checklist': return <NextChecklistView view={view} />
    case 'sections': return <SectionsView view={view} />
    case 'challenges': return <ChallengesView view={view} />
    case 'task': return <TaskView view={view} />
    case 'task_what': return <TaskWhatView view={view} />
    case 'why': return <WhyView view={view} />
    case 'prep': return <PrepView view={view} />
    case 'material': return <MaterialView view={view} />
    case 'heading': return <HeadingView view={view} />
    case 'rope': return <RopeView view={view} />
    case 'ladder': return <LadderView view={view} />
    case 'transition': return <TransitionView view={view} />
    case 'points': return <PointsView view={view} />
    case 'plates': return <PlatesView view={view} />
    case 'donuts': return <DonutsView view={view} />
    case 'explain': return <ExplainView view={view} />
    case 'medal': return <MedalView view={view} />
    case 'topic': return <TopicView view={view} />
    case 'levels_row': return <LevelsRowView view={view} />
    case 'filter': return <FilterView view={view} />
    case 'pager': return <PagerView view={view} />
    case 'mode': return <ModeView view={view} card={card} />
    case 'time': return <TimeView view={view} card={card} />
    case 'timezone': return <TimezoneView view={view} card={card} />
    case 'reminders': return <RemindersView view={view} card={card} />
    case 'goal': return <GoalView view={view} card={card} />
    case 'setup': return <SetupView view={view} card={card} />
    case 'coupons': return <CouponsView view={view} card={card} />
    case 'finish': return <FinishView view={view} />
    case 'survey': return <SurveyView view={view} />
    case 'diary_day': return <DiaryDayView view={view} />
    case 'diary_entry': return <DiaryEntryView view={view} />
    case 'diary_empty': return <DiaryEmptyView view={view} />
    case 'diary_locked': return null // рисуется вместо шапки: заголовок и причина одним блоком
  }
}

/** Карточка по контракту: типизированный `view` либо прежняя универсальная карточка. */
export function CardItem({ card }: { card: Card }) {
  const view = viewOf(card)
  return view ? <CardView card={card} view={view} /> : <LegacyCard card={card} />
}

export function ScreenContent({ screen, disabled, headingRef, studied, photos, onNavigate, onAction, onExternal, onClose, onStudy }: {
  screen: Screen
  disabled: boolean
  headingRef: Ref<HTMLHeadingElement>
  studied: ReadonlySet<string>
  photos: PhotoStore
  onNavigate: (route: Route, mode?: NavigateMode) => void
  onAction: ViewEnv['onAction']
  onExternal: (url: string) => void
  onClose: () => void
  onStudy: (action: string) => void
}) {
  const env = useMemo<ViewEnv>(() => ({
    disabled, page: screen.page, onAction, onNavigate, onExternal, onClose, onStudy, studied, photos,
  }), [disabled, screen.page, onAction, onNavigate, onExternal, onClose, onStudy, studied, photos])
  const groups = groupCards(screen.cards, screen.page === 'settings' ? ['rope', 'medal', 'goal'] : ['rope', 'medal'])
  const hero = heroOf(screen)
  const locked = screen.cards.map(viewOf).find(view => view?.type === 'diary_locked')

  return (
    <ViewContext.Provider value={env}>
      {locked
        ? <DiaryLockedView view={locked} title={screen.title} headingRef={headingRef} />
        : <HeroBlock hero={hero} screen={screen} headingRef={headingRef} />}
      <div className="content">
        {screen.notice && <p className="notice" role="status">{screen.notice}</p>}
        {screen.cards.length === 0 && !screen.notice && <p className="card empty">{t('app.common.empty_section')}</p>}
        {groups.map((group, index) => {
          if (group.type === 'rope') {
            const ropes = group.cards.map(card => viewOf(card)).filter((v): v is Extract<View, { type: 'rope' }> => v?.type === 'rope')
            return (
              <div key={index} className="stage">
                <section className="ropes">{ropes.map((rope, i) => <RopeView key={i} view={rope} />)}</section>
                <RopeCurrent ropes={ropes} />
              </div>
            )
          }
          if (group.type === 'medal') {
            return (
              <div key={index} className="medals">
                {group.cards.map((card, i) => <CardItem key={i} card={card} />)}
              </div>
            )
          }
          if (group.type === 'goal') {
            return (
              <section key={index} className="setg">
                <div className="k"><i aria-hidden="true">🏁</i>{t('app.settings.goals_title')}</div>
                {group.cards.map((card, i) => {
                  const view = viewOf(card)
                  return view?.type === 'goal' ? <GoalView key={i} view={view} card={card} bare /> : null
                })}
              </section>
            )
          }
          // Заголовок в ключе: при смене уровня раскрытый материал не переезжает на соседнюю карточку.
          // Челленджи — без места в списке: после отметки раскрытые строки остаются раскрытыми.
          const key = viewOf(group.cards[0])?.type === 'challenges' ? 'challenges' : `${index}:${group.cards[0].title ?? ''}`
          return <CardItem key={key} card={group.cards[0]} />
        })}
        {screen.cards.some(card => viewOf(card)?.type === 'diary_entry') && <DiaryFoot />}
      </div>
    </ViewContext.Provider>
  )
}
