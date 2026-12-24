from collections import Counter

from natrium.seed.catalog_data import LEVELS, MINI_CHALLENGES, NUTRITION_CHALLENGES


def test_december_level_counts_and_frequency():
    assert len({lv["key"] for lv in LEVELS}) == len(LEVELS) == 26
    assert Counter((lv["direction_code"], lv["tier"]) for lv in LEVELS) == {
        ("nutrition", "main"): 7, ("nutrition", "advanced"): 2,
        ("sleep", "main"): 6, ("sleep", "advanced"): 2,
        ("activity", "main"): 6, ("activity", "advanced"): 3,
    }
    levels = {lv["key"]: lv for lv in LEVELS}
    for direction, count in (("nutrition", 9), ("sleep", 8), ("activity", 9)):
        assert [lv["position"] for lv in LEVELS if lv["direction_code"] == direction] == list(range(1, count + 1))
    assert levels["nutrition.meal_prep"]["target_choices"] == [1, 2]
    assert levels["nutrition.food_diary"]["rules"]["diary_prompt"] == (
        "Это вся еда за сегодня? Если что-то забылось, запиши хотя бы текстом"
    )
    assert levels["sleep.no_screens_30"]["rules"]["screen_free_minutes"] == 60
    assert levels["sleep.duration_8h"]["target_per_week"] == 5
    schedule = levels["sleep.consistent_schedule"]
    assert (schedule["target_per_week"], schedule["min_start_per_week"], schedule["plan_b_target_per_week"]) == (7, 5, 6)
    assert {param["key"] for param in schedule["required_params"]} == {"wake_window_start", "bedtime"}
    for mins, plan_b in ((20, 10), (30, 20), (45, 30), (60, 45), (75, 60)):
        rules = levels[f"activity.walk_{mins}"]["rules"]
        assert (rules["walk_minutes"], rules["steps_alternative"]) == (mins, mins * 100)
        assert (rules["plan_b_walk_minutes"], rules["plan_b_steps_alternative"]) == (plan_b, plan_b * 100)
        assert rules["can_split_min_minutes"] == 10
    for key in ("activity.strength_twice", "activity.additional_training"):
        lv = levels[key]
        assert (lv["target_per_week"], lv["min_start_per_week"], lv["target_choices"]) == (2, 1, None)
    final = levels["activity.combined_training"]
    assert (final["target_per_week"], final["min_start_per_week"], final["target_choices"]) == (4, 3, [4, 5])
    assert [(item["kind"], item["count"]) for item in final["rules"]["composition"]] == [
        ("strength", 2), ("other", 2),
    ]
    for lv in LEVELS:
        assert lv["plan_b_text"] and lv["prep_step_text"] and lv["materials"]
        for track in lv["rules"].get("replaces_tracks", []):
            assert track in {other["rules"]["track"] for other in LEVELS}


def test_challenge_queue_and_reserve():
    assert [c["position"] for c in MINI_CHALLENGES] == list(range(1, 27))
    positions = {c["key"]: c["position"] for c in MINI_CHALLENGES}
    assert len(positions) == 26
    assert all(len(key) <= 32 for key in positions)
    assert {key: tuple(positions[c] for c in choices) for key, choices in NUTRITION_CHALLENGES.items()} == {
        "nutrition.vegetables": (1, 2), "nutrition.protein": (3, 4), "nutrition.fats": (5, 6),
        "nutrition.plate": (7,), "nutrition.water": (9,), "nutrition.meal_prep": (11,),
        "nutrition.food_diary": (13,),
    }
    assert positions["challenge.07"] == 19
    assert positions["challenge.16"] == 26
