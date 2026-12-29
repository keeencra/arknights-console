"""Inventory, affordability and timing of two independently measured workshop meters."""

import json
import sqlite3
from copy import deepcopy
from datetime import timedelta

import pytest
import test_growth_resources as res
import test_workshop_budget as base
import test_workshop_data as data
import test_workshop_padding as pad
import test_workshop_screen as screen
from pydantic import ValidationError

from core.automation import growth_calendar, training_supply, workshop_cycle, workshop_journal
from core.planners import workshop_recovery as recovery

WORKER, GOLD = "九色鹿", "聚合剂"
HIGH = {"30115": 1, "30024": 1}
BOTH = pad.COST | HIGH
INGREDIENTS = training_supply.recipe(GOLD)["parts"]
ROOM = {"limit": 5, "level": 5, "staff": []}
ACTIVE = pad.PAD | {"growth_karma_shifts": True, "craft_limit": 20,
                    "karma_pad_limit": 16, "craft_lmd_limit": 9000}


def scenario(progress=32, *, karma=None, mood=24, due=1800, cost=None, stock=None, beds=None, staff=None,
             policy=None, overrides=None, later=(), selected=None):
    opts = ACTIVE | (policy or {})
    supply, counts, _ = pad.plan(progress, cost=cost, mood=mood, stock=stock or {pad.BUILT: 15},
                                 due=due, options=opts, later=later)
    supply["staff"]["rooms"].update({"宿舍1": deepcopy(ROOM)} if beds is None else beds)
    if staff:
        supply["staff"]["people"][WORKER].update(staff)
    if karma is not None:
        supply["workshop_meters"]["业报"] = karma
    supply["workshop_cap"] = opts["craft_limit"]
    supply["workshop_fee_cap"] = opts["craft_lmd_limit"]
    supply.update(overrides or {})
    for item in selected or ():
        del counts[item]
    saved = deepcopy((supply, counts))
    report = training_supply.allocate(supply, pad.STAGES, counts)
    assert saved == (supply, counts)
    return supply, counts, report


def decide(*args, **kwargs):
    report = scenario(*args, **kwargs)[2]
    return report["workshop"]["relay"], report


def test_separate_opt_in_and_dependency():
    assert not res.account(**pad.PAD).autopilot.daily.growth_karma_shifts
    for change in [{"growth_karma": False, "growth_karma_pad": False}, {"growth_karma_shifts": 1}]:
        with pytest.raises(ValidationError):
            res.account(**(ACTIVE | change))
    view, report = decide(policy={"growth_karma_pad": False})
    assert view["action"] == "craft" and "padding" not in report["workshop"]


@pytest.mark.parametrize("meter,price,expected", [(36, 1, GOLD), (36, 350, pad.GOAL), (39, 1, GOLD)])
def test_rank_by_weighted_saving_and_do_not_debit_either_drop(meter, price, expected):
    view, report = decide(meter, karma=72, cost=BOTH, stock=INGREDIENTS,
                          overrides={"drop_prices": {pad.GOAL: 80, pad.BONUS: price}})
    assert view["target"] == report["next_craft"]["name"] == expected
    assert workshop_cycle.first(report)["rate"] == 100
    assert all(m["need"] == 0 and m["live"] and m["value"] > 0 for m in view["meters"])
    assert report["training"]["farm_gaps"] == {pad.BONUS: 1}
    assert report["training"]["fees"] == 700


def test_higher_priority_wins_even_if_other_meter_would_save_more():
    view, report = decide(36, karma=72, cost=pad.COST, stock=INGREDIENTS, later=[res.step({"30115": 1}, 2)],
                          overrides={"drop_prices": {pad.GOAL: 999, pad.BONUS: 1}})
    assert view["target"] == report["next_craft"]["name"] == pad.GOAL


def test_probe_second_counter_before_spending_or_padding():
    view, report = decide(36, cost=BOTH, stock=INGREDIENTS)
    assert view["action"] == "probe" and view["counter"] == "业报"
    assert workshop_cycle.first(report)["meter"]["before"] is None
    assert "padding" not in report["next_craft"]


def test_locked_skill_cannot_make_an_eight_mood_plan():
    view, report = decide(36, karma=72, cost=BOTH, stock=INGREDIENTS, staff=data.person(WORKER, 0))
    assert view["meters"][1]["target"] == ""
    assert report["next_craft"]["name"] == pad.GOAL


@pytest.mark.parametrize("points,need", [(0, 72), (8, 64), (64, 8), (72, 0)])
def test_no_discretionary_gold_even_with_unlimited_carbon(points, need):
    view, report = decide(0, karma=points, stock=INGREDIENTS | {pad.BUILT: 100}, cost=HIGH)
    assert view["target"] == GOLD and view["meters"][1]["need"] == need
    assert report["next_craft"]["name"] == GOLD
    assert view["extra"] == 0 and "padding" not in report["next_craft"]


def test_ambient_karma_does_not_advance_pending_causality():
    view, report = decide(32, karma=72)
    assert view["action"] == "pad" and view["counter"] == "因果"
    assert workshop_cycle.first(report)["meter"] == {"name": "因果", "gain": 4, "limit": 40, "before": 32}


def test_four_real_gold_jobs_project_a_break_and_charge_no_discretionary_batch():
    stock = {k: 4 * n for k, n in INGREDIENTS.items()}
    view, report = decide(karma=48, cost=HIGH | {"30115": 4}, stock=stock)
    assert view["shifts"] == 1 and "3 批" in view["note"]
    assert view["room"] == "宿舍1" and view["extra"] == 0
    assert sum(j["count"] for j in report["workshop"]["jobs"] if j["name"] == GOLD) == 4
    assert workshop_cycle.first(report)["rate"] < 100
    stock["提纯源岩"] -= 1
    view, _ = decide(karma=48, cost=HIGH | {"30115": 4}, stock=stock)
    assert "3 批" not in view["note"]


def test_full_zero_to_forty_plan_and_recompute_from_remaining_real_stock():
    for i in range(10):
        mood = 24 - 4 * (i if i <= 5 else i - 5)
        view, report = decide(4 * i, mood=mood, stock={pad.BUILT: 10 - i}, overrides={"padded": i})
        assert view["extra"] == 9 - i
        if i == 5:
            assert view["action"] == "rest" and view["required"] == 8
            assert not workshop_cycle.first(report)["ready"]
            assert "padding" not in report["next_craft"]
            view, report = decide(20, mood=24, stock={pad.BUILT: 5}, overrides={"padded": i})
        if i < 9:
            assert view["action"] == "pad" and report["next_craft"]["name"] == pad.PARTS
            assert bool(view["shifts"]) == (i < 5)
        else:
            assert view["action"] == "craft" and workshop_cycle.first(report)["rate"] == 100


@pytest.mark.parametrize("change", [
    {"mood": 4, "due": 605}, {"stock": {pad.BUILT: 9}}, {"selected": [pad.PARTS]},
    {"policy": {"karma_pad_limit": 8}}, {"policy": {"craft_limit": 9}},
    {"beds": {}}, {"beds": {"宿舍1": ROOM | {"staff": list("甲乙丙丁戊")}}},
    {"beds": {"宿舍1": ROOM | {"level": 0}}}, {"overrides": {"workshop_shifted": ["宿舍1"]}},
    {"overrides": {"workshop_limit": 299}}, {"overrides": {"padded": 8}},
    {"overrides": {"work_items": [{"kind": "training", "priority": 1, "operator": "示例", "seconds": 90000}]}},
])
def test_no_partial_extra_consumption_when_the_full_route_cannot_fit(change):
    view, report = decide(0, **change)
    assert not view["extra"] and "padding" not in (report["next_craft"] or {})


def test_optimal_unused_bed_and_read_only_wake_at_estimated_full_mood():
    beds = {"宿舍1": ROOM | {"level": 1}, "宿舍2": ROOM | {"level": 4}, "宿舍3": ROOM}
    view, report = decide(32, mood=4, beds=beds, overrides={"workshop_shifted": ["宿舍3"]})
    assert view["action"] == "rest" and view["rate"] == 1.9 and view["room"] == "宿舍2"
    assert view["next_at"] == (base.NOW + timedelta(minutes=632)).isoformat()
    assert report["next_craft"]["name"] == pad.GOAL and not workshop_cycle.first(report)["worker"]


def test_reorder_padding_before_or_after_rest_to_meet_the_deadline():
    # At 6 morale, doing the 2-point roll before sleeping adds an hour.
    # Sleep first for 9 h, allow 3 checks of 2 min and a 10 min margin.
    stock = {pad.BUILT: 1, "进阶加固建材": 1}
    args = {"stock": stock, "policy": {"karma_pad_reserves": dict.fromkeys(stock, 0)}}
    view, report = decide(30, mood=6, due=556, **args)
    assert view["action"] == "rest" and view["extra"] == 2 and view["required"] == 8
    assert view["next_at"] == (base.NOW + timedelta(hours=9)).isoformat()
    assert "padding" not in report["next_craft"]
    view, report = decide(30, mood=6, due=555, **args)
    assert not view["extra"] and "padding" not in report["next_craft"]
    view, report = decide(30, mood=24, due=16, **args)
    assert view["action"] == "pad" and view["extra"] == 2 and not view["shifts"]


def test_quota_resets_only_if_required_sleep_spans_the_game_day():
    late = base.NOW.replace(hour=20)
    options = {"karma_pad_limit": 5, "craft_limit": 6}
    view, _ = decide(0, due=None, policy=options)
    assert view["extra"] == 0
    view, _ = decide(0, due=None, policy=options, overrides={"workshop_now": late})
    assert view["extra"] == 9 and view["shifts"] == 1


def test_same_day_material_fees_and_slots_are_reserved_before_padding():
    more = res.step({"30012": 1}, 2)
    for slots, money, expect in [(2, 900, 0), (3, 399, 0), (3, 400, 1)]:
        supply, counts, _ = scenario(32, later=[more], stock={pad.BUILT: 2, "源岩": 3},
                                     overrides={"workshop_slots": slots, "workshop_limit": money})
        supply["orders"][1]["deadline"] = "2026-11-01T13:00"
        report = training_supply.allocate(supply, pad.STAGES, counts)
        assert report["workshop"]["relay"]["extra"] == expect


def test_a_required_roll_counts_the_morale_for_both_jobs():
    args = {"cost": pad.COST | {"30012": 1}, "stock": {"源岩": 3}, "mood": 4}
    _, report = decide(35, beds={}, **args)
    assert report["next_craft"]["name"] == pad.GOAL
    view, report = decide(35, **args)
    assert report["next_craft"]["name"] == "固源岩" and view["shifts"] == 1
    assert view["extra"] == 0


def test_unknown_or_completed_target_never_triggers_bed_use():
    for stock in ({pad.BUILT: 12, pad.GOAL: 1}, {pad.BUILT: 12, pad.BONUS: 1}):
        view, report = decide(32, mood=4, stock=stock)
        assert not view["shifts"] and view["action"] == "normal"
        assert "padding" not in (report["next_craft"] or {})


def test_schedule_contains_a_fresh_check_instead_of_treating_a_break_as_recovered():
    supply, counts, _ = scenario(mood=4)
    p = res.account(**ACTIVE).autopilot.daily
    report = growth_calendar.allocate(p, supply, pad.STAGES, counts, base.NOW, ())
    assert "复核宿舍1" in str(report["schedule"]["days"])
    assert report["workshop"]["relay"]["action"] == "rest"
    assert not workshop_cycle.first(report)["ready"]


def test_history_is_independent_of_the_ten_visible_receipts(tmp_path):
    from core.automation.ledger import identity

    role = res.account(**ACTIVE)
    role.autopilot.expected_uid = "10000001"
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE actions(owner,account_id,step,outcome,resolved_at,facts,evidence)")
        for name, before in [(GOLD, 64), *[("糖", n) for n in range(11)]]:
            job, worker = screen.batch(name, before)
            facts = {**job, "worker": worker, "before": 900}
            evidence = {"after": 900 - job["cost"], "quantity": 1, "receipt": True, "home": True,
                        "product_after": 3, "item": name, "worker": WORKER, "drops": {},
                        "mood_after": 24 - worker["use"], "meter_after": before + worker["use"],
                        "stock": {k: 1 for k in job["parts"]}}
            db.execute("INSERT INTO actions VALUES(?,?,?,?,?,?,?)",
                       (identity(role), role.id, "material_craft", "verified", base.NOW.isoformat(),
                        json.dumps(facts), json.dumps(evidence)))
        view = workshop_journal.snapshot(role, tmp_path, db)
        assert len(view["receipts"]) == 10 and view["karma"] == {"因果": 11, "业报": 72}


def test_recovery_uses_actual_mood_and_never_invents_a_free_bed():
    assert recovery.dorm({"staff": {"rooms": {"宿舍1": ROOM}}}, "宿舍1") == ("", None)
