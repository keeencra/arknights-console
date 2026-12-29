"""Offline checks for the building bills used to prepare a karma guarantee."""

import pytest

from core.planners.riic_review import skills
from core.services import workshop_data as workshop
from core.services.items import MATERIAL_IDS


def deer():
    return {"skills": skills({"九色鹿": {"elite": 2, "level": 1}})["九色鹿"]}


def test_building_bills_keep_each_source_and_its_own_byproduct():
    bills = workshop.padding_recipes()
    assert len(bills) == 11
    for tier, (carbon, building) in enumerate(zip(
        ("碳", "碳素", "碳素组"), ("基础加固建材", "进阶加固建材", "高级加固建材"),
    )):
        units = 4 * (tier + 1)
        for material, output, cost in ((carbon, units, 200), (building, 2 * units, 0)):
            assert bills["家具零件", material] == {
                "category": "building", "parts": {material: 1}, "output": output,
                "cost": cost, "mood": 2**tier, "rate": 5, "drops": {carbon: 100},
            }
        assert bills[building, carbon] == workshop.padding_recipe(building) == {
            "category": "building", "parts": {carbon: 2}, "output": 1,
            "cost": 800 * 3**tier, "mood": 2**tier, "rate": 10, "drops": {carbon: 100},
        }
        if tier:
            previous = ("碳", "碳素")[tier - 1]
            assert bills[carbon, previous] == workshop.padding_recipe(carbon) == {
                "category": "building", "parts": {previous: 3}, "output": 1,
                "cost": 0, "mood": 2**tier, "rate": 10, "drops": {carbon: 100},
            }
    for (name, source), rule in bills.items():
        assert name not in MATERIAL_IDS and source not in MATERIAL_IDS
        assert workshop.recipe(name) is None and workshop.extra_recipe(name) is None
        assert workshop.padding_recipe(name, rule["parts"]) == rule
        rule["parts"].clear()
        rule["drops"].clear()
        fresh = workshop.padding_recipes()[name, source]
        assert fresh["parts"][source] > 0 and fresh["drops"]


def test_disassembly_cannot_be_selected_by_output_or_a_partial_input():
    for parts in (None, {}, [], {"碳": True}, {"碳": 1.0}, {"碳": 2}, {"碳": 1, "碳素": 0},
                  {"源岩": 1}, {"龙骨": 1}, {"家具零件": 1}):
        assert workshop.padding_recipe("家具零件", parts) is None
        assert workshop.effect(deer(), "家具零件", parts=parts) is None
    assert workshop.padding_recipe("碳素", {"碳素组": 3}) is None
    assert workshop.padding_recipe("基础加固建材", {"碳": 1}) is None
    assert workshop.padding_recipe("固源岩", {"源岩": 3}) is None


def test_building_progress_uses_the_actual_mood_and_preserves_natural_hits():
    actor = deer()
    for (name, _), rule in workshop.padding_recipes().items():
        gain = rule["mood"]
        unknown = workshop.effect(actor, name, parts=rule["parts"])
        assert unknown["conditional"] and unknown["meter"]["before"] is None
        for progress in range(40):
            counters = {"因果": progress, "业报": 72}
            quote = workshop.effect(actor, name, parts=rule["parts"], karma=counters)
            meter = quote["meter"]
            assert quote["skill"] == "因果" and quote["mood"] == gain
            assert meter == {"name": "因果", "gain": gain, "limit": 40, "before": progress}
            assert workshop.valid_transition(meter, True, progress)
            if progress + gain < 40:
                assert quote["rate"] == rule["rate"]
                assert workshop.valid_transition(meter, False, progress + gain)
            else:
                assert quote["rate"] == 100
                assert not workshop.valid_transition(meter, False, progress + gain)
                assert workshop.valid_transition(meter, True, progress + gain - 40)


@pytest.mark.parametrize("code,expected", [
    ("200", (1, 4)), ("220", (2, 2)), ("221", (2, 2)),
])
def test_building_morale_skills_are_limited_to_their_own_tier_and_family(code, expected):
    skill = {"id": f"workshop_formula_cost3[{code}]", "room": "workshop", "status": "生效"}
    person = {"skills": [skill]}
    assert tuple(workshop.effect(person, name)["mood"] for name in ("碳素", "碳素组")) == expected
    assert workshop.effect(person, "提纯源岩")["mood"] == 4
    assert workshop.effect(person, "固源岩组")["mood"] == 2
