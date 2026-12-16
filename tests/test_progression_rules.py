"""Чистые правила недели (этап 03, §4): без БД."""

from natrium.services.progression_rules import (
    PrevWeek,
    WeekInput,
    challenge_position,
    evaluate_week,
    stage_of,
    stage_title,
)


def week(**kw) -> WeekInput:
    base = dict(per_week=6, target=6, plan_b=False, accelerated=False, already_checkpointed=False, done=6,
                prev=PrevWeek(), cadence="daily", min_start=3, target_choices=(), has_plan_b=True)
    base.update(kw)
    return WeekInput(**base)


def after(result, **kw) -> PrevWeek:
    """Серии этой недели как «прошлая неделя» для следующей."""
    base = dict(per_week=6, plan_b=False, streak=result.streak, low_streak=result.low_streak,
                plan_b_streak=result.plan_b_streak)
    base.update(kw)
    return PrevWeek(**base)


def test_normal_checkpoint_needs_two_successful_weeks_at_target():
    first = evaluate_week(week())
    assert first.success and first.streak == 1 and first.outcome == "success" and first.offer is None
    second = evaluate_week(week(prev=after(first)))
    assert second.outcome == "checkpoint" and second.checkpoint and second.streak == 2


def test_failed_week_resets_streak_and_level_stays():
    first = evaluate_week(week())
    broken = evaluate_week(week(done=5, prev=after(first)))  # 5 из 6: неуспех, но не меньше половины
    assert not broken.success and not broken.low and broken.streak == 0 and broken.outcome == "fail"
    again = evaluate_week(week(prev=after(broken)))
    assert again.streak == 1 and again.outcome == "success"


def test_accelerated_checkpoint_after_one_week():
    result = evaluate_week(week(accelerated=True))
    assert result.outcome == "checkpoint" and result.streak == 1


def test_accelerated_failure_drops_acceleration_and_offers_keep_or_lower():
    result = evaluate_week(week(accelerated=True, done=4))
    assert result.outcome == "accelerated_failed" and result.drop_accelerated and result.streak == 0
    assert result.offer.kind == "accelerated_failed"
    assert result.offer.options == ("keep", "f:3", "f:4", "f:5")


def test_accelerated_failure_for_weekly_offers_smaller_choices_only():
    result = evaluate_week(week(accelerated=True, done=0, per_week=2, target=2, cadence="weekly",
                                min_start=None, target_choices=(1, 2)))
    assert result.offer.options == ("keep", "f:1")
    no_choice = evaluate_week(week(accelerated=True, done=0, per_week=1, target=1, cadence="weekly",
                                   min_start=None, target_choices=()))
    assert no_choice.offer.options == ("keep",)


def test_raise_frequency_after_two_weeks_up_to_target_and_repeat_every_two_weeks():
    p = PrevWeek()
    outcomes = []
    for _ in range(4):
        result = evaluate_week(week(per_week=3, done=3, prev=p))
        outcomes.append((result.streak, result.outcome))
        p = after(result, per_week=3)
    assert outcomes == [(1, "success"), (2, "raise_frequency"), (3, "success"), (4, "raise_frequency")]
    offer = evaluate_week(week(per_week=3, done=3, prev=PrevWeek(3, False, 1))).offer
    assert offer.kind == "raise_frequency" and offer.options == ("f:4", "f:5", "stay")


def test_raise_options_are_capped_by_target():
    offer = evaluate_week(week(per_week=5, done=5, prev=PrevWeek(5, False, 1))).offer
    assert offer.options == ("f:6", "stay")


def test_streak_resets_when_frequency_changed_between_weeks():
    result = evaluate_week(week(per_week=5, done=5, prev=PrevWeek(3, False, 4)))
    assert result.streak == 1 and result.offer is None


def test_checkpoint_requires_per_week_at_target():
    result = evaluate_week(week(per_week=5, done=5, prev=PrevWeek(5, False, 1)))
    assert result.outcome == "raise_frequency"  # две недели на 5 — это ещё не чек-поинт цели 6


def test_low_two_weeks_in_a_row_offers_lower_plan_b_keep_and_resets_counter():
    first = evaluate_week(week(done=2))
    assert first.low and first.low_streak == 1 and first.offer is None
    second = evaluate_week(week(done=1, prev=after(first)))
    assert second.outcome == "low_performance" and second.low_streak == 0
    assert second.offer.options == ("f:3", "f:4", "f:5", "plan_b", "keep")
    third = evaluate_week(week(done=0, prev=after(second)))
    assert third.low_streak == 1 and third.offer is None  # следующее предложение — через ещё две такие недели


def test_half_of_goal_is_not_low():
    assert not evaluate_week(week(done=3)).low  # ровно половина — не «меньше половины»
    assert evaluate_week(week(done=2)).low


def test_low_offer_without_plan_b_text_has_no_plan_b_option():
    first = evaluate_week(week(done=0, has_plan_b=False))
    second = evaluate_week(week(done=0, has_plan_b=False, prev=after(first)))
    assert "plan_b" not in second.offer.options


def test_low_week_in_the_middle_resets_low_streak():
    first = evaluate_week(week(done=0))
    ok = evaluate_week(week(done=4, prev=after(first)))
    assert ok.low_streak == 0
    assert evaluate_week(week(done=0, prev=after(ok))).offer is None


def test_plan_b_is_counted_separately_and_never_gives_checkpoint():
    a = evaluate_week(week(plan_b=True))
    assert a.outcome == "plan_b" and a.plan_b_streak == 1 and a.streak == 0 and a.offer is None
    b = evaluate_week(week(plan_b=True, prev=after(a, plan_b=True)))
    assert b.plan_b_streak == 2 and not b.checkpoint
    assert b.offer.kind == "plan_b_return" and b.offer.options == ("main", "stay")
    c = evaluate_week(week(plan_b=True, prev=after(b, plan_b=True)))
    assert c.plan_b_streak == 3 and c.offer is None
    d = evaluate_week(week(plan_b=True, done=1, prev=after(c, plan_b=True)))
    assert d.plan_b_streak == 0 and d.outcome == "plan_b"


def test_returning_from_plan_b_starts_main_streak_from_zero():
    prev = PrevWeek(6, True, 0, 0, 4)
    result = evaluate_week(week(prev=prev))
    assert result.streak == 1 and result.plan_b_streak == 0 and result.outcome == "success"


def test_holding_has_no_offers_or_checkpoint_but_keeps_statistics():
    result = evaluate_week(week(already_checkpointed=True, done=0, prev=PrevWeek(6, False, 2, 1)))
    assert result.outcome == "holding" and result.offer is None and not result.checkpoint
    assert not result.success and result.streak == 2 and result.low_streak == 1
    assert evaluate_week(week(already_checkpointed=True)).success


def test_restore_progress_from_last_week_of_the_assignment():
    # отложенное задание вернулось через несколько недель: берётся последняя строка, а не «предыдущая неделя»
    restored = evaluate_week(week(prev=PrevWeek(6, False, 1)))
    assert restored.outcome == "checkpoint" and restored.streak == 2


def test_weekly_low_options_use_smaller_choices():
    first = evaluate_week(week(per_week=2, target=2, done=0, cadence="weekly", min_start=None, target_choices=(1, 2)))
    second = evaluate_week(week(per_week=2, target=2, done=0, cadence="weekly", min_start=None,
                                target_choices=(1, 2), prev=after(first, per_week=2)))
    assert second.offer.options == ("f:1", "plan_b", "keep")


def test_challenge_stage_helpers():
    assert [challenge_position(w) for w in (1, 2, 16, 17, 32, 33)] == [1, 2, 16, 1, 16, 1]
    assert [stage_of(w) for w in (1, 4, 5, 8, 9, 16, 17)] == [1, 1, 2, 2, 3, 4, 5]
    assert stage_title(1) == "Фундамент" and stage_title(4) == "Свой режим" and stage_title(5) == "Этап 5"
