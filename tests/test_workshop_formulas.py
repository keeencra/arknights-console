"""Offline checks for the paired chip conversions, manuals and the two karma counters."""

from copy import deepcopy

import pytest

from core.planners.riic_review import skills
from core.services import workshop_data as workshop


def person(name, elite=2):
    return {"skills": skills({name: {"elite": elite, "level": 1}})[name]}


def test_all_chip_formulas_convert_three_to_two_in_tier_with_eight_possible_drops():
    pairs = [("医疗", "重装"), ("狙击", "术师"), ("先锋", "辅助"), ("近卫", "特种")]
    for tier, suffix in enumerate(("芯片", "芯片组"), start=1):
        pool = {role + suffix: 12.5 for pair in pairs for role in pair}
        for a, b in pairs:
            for source, target in ((a, b), (b, a)):
                product = target + suffix
                rule = workshop.extra_recipe(product)
                assert rule == {
                    "category": "chip", "cost": 0, "mood": tier, "rate": 10,
                    "parts": {source + suffix: 3}, "output": 2, "drops": pool,
                }
                assert workshop.recipe(product) is None
                rule["drops"].clear()
                assert workshop.extra_recipe(product)["drops"] == pool
    for item in ("医疗双芯片", "芯片助剂", "技巧概要·卷1", "固源岩组", "未知"):
        assert workshop.extra_recipe(item) is None


@pytest.mark.parametrize("tier", [2, 3])
def test_a_manual_byproduct_is_an_extra_copy_of_the_output(tier):
    item = f"技巧概要·卷{tier}"
    assert workshop.extra_recipe(item) == {
        "category": "book", "cost": 0, "mood": tier - 1, "rate": 10,
        "parts": {f"技巧概要·卷{tier - 1}": 3}, "output": 1, "drops": {item: 100},
    }


@pytest.mark.parametrize("name,elite,chip,book", [
    ("刻刀", 0, (2, 17), (2, 10)),
    ("刻刀", 1, (1, 17), (2, 10)),
    ("风笛", 2, (2, 18), (2, 10)),
    ("炎客", 2, (2, 10), (2, 18)),
    ("羽毛笔", 2, (2, 10), (1, 17.5)),
    ("蒂比", 2, (1, 16.5), (1, 16.5)),
    ("年", 2, (2, 10), (2, 10)),
])
def test_specialists_only_apply_to_the_correct_family_and_tier(name, elite, chip, book):
    actor = person(name, elite)
    for item, expected in (("近卫芯片组", chip), ("技巧概要·卷3", book)):
        quote = workshop.effect(actor, item)
        assert (quote["mood"], quote["rate"]) == expected
        assert quote["cost"] == 0 and "meter" not in quote
    assert workshop.effect(actor, "近卫芯片")["mood"] == 1
    assert workshop.effect(actor, "技巧概要·卷2")["mood"] == 1


@pytest.mark.parametrize("product,gain,limit,name", [
    ("先锋芯片", 1, 40, "因果"), ("特种芯片组", 2, 40, "因果"),
    ("技巧概要·卷2", 1, 40, "因果"), ("技巧概要·卷3", 2, 40, "因果"),
    ("糖聚块", 4, 40, "因果"), ("聚合剂", 8, 80, "业报"),
])
def test_only_misses_earn_progress_and_a_natural_hit_can_preserve_the_guarantee(product, gain, limit, name):
    actor = person("九色鹿")
    original = deepcopy(actor)
    for progress in range(0, limit, 8 if name == "业报" else 1):
        counters = {"因果": 39, "业报": 72, name: progress}
        quote = workshop.effect(actor, product, karma=counters)
        meter = quote["meter"]
        assert meter == {"name": name, "limit": limit, "before": progress, "gain": gain}
        assert quote["skill"] == name and not quote["conditional"]
        earned = progress + gain
        assert quote["rate"] == (100 if earned >= limit else 10)
        assert workshop.valid_transition(meter, True, progress)
        assert not workshop.valid_transition(meter, False, progress)
        assert workshop.valid_transition(meter, False, earned) == (earned < limit)
        assert workshop.valid_transition(meter, True, earned - limit) == (earned >= limit)
        assert not workshop.valid_transition(meter, True, earned)
        assert not workshop.valid_transition(meter, False, earned - limit)
        assert counters[name] == progress and actor == original


def test_eight_mood_bonus_requires_its_own_unlocked_skill():
    actor = person("九色鹿", elite=0)
    assert "meter" not in workshop.effect(actor, "聚合剂", karma={"因果": 39, "业报": 72})
    assert workshop.effect(actor, "糖聚块", karma={"因果": 36})["rate"] == 100
    assert workshop.effect(person("九色鹿"), "聚合剂", karma={"因果": 39})["rate"] == 10


@pytest.mark.parametrize("value", [None, -1, 40, True, "39", 39.0])
def test_missing_or_out_of_range_meter_never_guarantees_a_drop(value):
    quote = workshop.effect(person("九色鹿"), "近卫芯片", karma={"因果": value})
    assert quote["rate"] == 10 and quote["conditional"]
    assert quote["meter"]["before"] is None and not workshop.valid_meter(quote["meter"])
    assert not workshop.valid_transition(quote["meter"], True, 0)


def test_no_cross_counter_fractional_or_boolean_receipts():
    meter = {"name": "因果", "limit": 40, "before": 39, "gain": 2}
    assert workshop.valid_transition(meter, True, 1)
    for edit in ({"name": "业报"}, {"limit": 80}, {"gain": 8}, {"gain": True},
                 {"before": 39.0}, {"after": 1}):
        assert not workshop.valid_meter(meter | edit)
    assert not workshop.valid_transition(meter, 1, 1)
    assert not workshop.valid_transition(meter, True, True)
    assert not workshop.valid_transition(meter, True, 1.0)
