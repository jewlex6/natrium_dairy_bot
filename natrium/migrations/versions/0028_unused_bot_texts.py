"""Удаление шаблонов старых экранов чата, которые заменила Mini App. Бот эти тексты не отправляет."""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None

UNUSED_KEYS = """
    ach.closed_head ach.closed_line ach.got_head ach.got_line ach.none_yet ach.points_head ach.points_none
    ach.reason.challenge ach.reason.checklist_filled ach.reason.checkpoint ach.reason.comeback
    ach.reason.daily_done ach.reason.perfect_day ach.reason.prep_step ach.reason.week_goal ach.reason.weekly_done
    checklist.not_set_up goals.ask_long goals.ask_short goals.empty goals.screen how.1 how.2 how.3 how.4 how.5
    how.6 lib.empty lib.intro lib.item_link lib.item_preparing lib.items_head lib.level_gone lib.levels_head
    lib.preparing_mark lib.topic.activity lib.topic.habits lib.topic.nutrition lib.topic.sleep lib.topic_title
    menu.btn.back menu.btn.calendar menu.btn.challenge menu.btn.challenge_done menu.btn.deep menu.btn.goal_long
    menu.btn.goal_short menu.btn.goals menu.btn.path menu.btn.prep menu.btn.preps menu.btn.refresh
    menu.btn.settings menu.btn.setup menu.btn.stats menu.btn.tasks menu.btn.tips menu.btn.weekly menu.btn.why
    menu.header menu.prep_done menu.title.achievements menu.title.calendar menu.title.goals menu.title.library
    menu.title.path menu.title.stats menu.title.tasks menu.unavailable onboarding.already_configured
    onboarding.already_hint onboarding.bad_time onboarding.bad_timezone onboarding.card onboarding.card_checkpoint
    onboarding.card_done onboarding.card_done_already onboarding.card_done_freq onboarding.card_done_param
    onboarding.card_done_plan onboarding.card_done_prep_done onboarding.card_done_prep_skipped
    onboarding.card_done_wake_window onboarding.card_tip onboarding.days_already onboarding.days_already_hint
    onboarding.days_daily onboarding.days_not_exact onboarding.days_too_few onboarding.days_weekly onboarding.done
    onboarding.entry onboarding.freq_daily onboarding.freq_weekly onboarding.goal_long onboarding.goal_long_done
    onboarding.goal_long_skipped onboarding.goal_short onboarding.goal_short_done onboarding.goal_short_skipped
    onboarding.goal_too_long onboarding.mode onboarding.mode_done_evening onboarding.mode_done_morning
    onboarding.param_generic onboarding.param_wake_window_start onboarding.prep onboarding.resumed
    onboarding.tasks_intro onboarding.time onboarding.time_evening onboarding.time_morning
    onboarding.time_out_of_range onboarding.tz onboarding.tz_done onboarding.tz_other onboarding.tz_pick
    path.advanced path.direction path.direction_done path.footer path.level_current path.level_done
    path.level_locked path.level_pending path.level_scheduled progress.card_started_next progress.card_started_now
    progress.cb_card_gone settings.mode_evening settings.mode_morning settings.mode_pick settings.next
    settings.next_now settings.off settings.on settings.reminders_off settings.reminders_on settings.saved
    settings.time_ask settings.time_ask_mode settings.title start.back start.welcome stats.calendar_total
    stats.exec_head stats.fill_head stats.last_status stats.level_done stats.level_line stats.levels_head
    stats.next_status stats.no_days stats.no_tasks stats.points stats.streak stats.window_label stats.window_line
    tasks.cards_header tasks.challenge tasks.cp_accelerated tasks.cp_now tasks.cp_passed tasks.cp_plan_b
    tasks.cp_raise tasks.cp_weeks tasks.empty tasks.freq_own tasks.freq_same tasks.goals tasks.habit_no
    tasks.habit_none tasks.habit_sometimes tasks.habit_yes tasks.habits tasks.line tasks.maintenance tasks.nearest
    tasks.next tasks.next_advanced tasks.next_maintenance tasks.next_unlock tasks.pending tasks.prep
    tasks.preps.counter tasks.preps.done tasks.preps.empty tasks.preps.help tasks.preps.item tasks.preps.mark
    tasks.preps.todo tasks.week tasks.week_word tasks.what
""".split()


def upgrade() -> None:
    op.execute(sa.text("DELETE FROM bot_texts WHERE key IN :keys").bindparams(
        sa.bindparam("keys", UNUSED_KEYS, expanding=True)))


def downgrade() -> None:
    """Удалённые тексты возвращает seed прежней версии приложения."""
