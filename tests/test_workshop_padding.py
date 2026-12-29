"""Only paid-for surplus can advance causality for a real bill."""

import json
import sqlite3
from copy import deepcopy
from datetime import timedelta

import pytest
import test_growth_resources as res
import test_workshop_budget as base
from pydantic import ValidationError

from core.automation import daily_policy, growth_calendar, training_supply, workshop_cycle
from core.planners import workshop_padding
from core.planners.monthly_card import game_date

BUILT = "高级加固建材"
PARTS = "家具零件"
GOAL = "糖聚块"
BONUS = "RMA70-12"
COST = {"30024": 1, "30103": 1}
PAD = {**base.POLICY, "growth_karma": True, "growth_karma_pad": True,
       "karma_pad_reserves": {BUILT: 1}, "karma_pad_limit": 3}
STAGES = [res.stage("1-8", BONUS), base.ROCK]


def plan(progress=32, *, stock=None, cost=None, reserve=None, mood=24, skip=(), due=180,
         history=None, options=None, changes=None, later=(), others=(), level=3):
    opts = PAD | (options or {})
    if reserve is not None:
        opts["karma_pad_reserves"] = reserve
    p = res.account(**opts).autopilot.daily
    supply = res.supply(res.step(cost or COST), *later, **opts)
    if due is not None:
        supply["orders"][0]["deadline"] = (base.NOW + timedelta(minutes=due)).isoformat()[:16]
    actor = base.operator("九色鹿", mood, "加工站")
    room = {"staff": ["九色鹿"], "level": level}
    supply.update(
        staff={"people": {o["name"]: o for o in (actor, *others)}, "rooms": {"加工站": room}},
        workshop_seat={"name": "九色鹿", "mood": mood},
        workshop={"notes": [], "receipts": [], "restore": None, "karma": {"因果": history}},
        workshop_meters={} if progress is None else {"因果": progress},
        workshop_slots=p.craft_limit, workshop_limit=p.craft_lmd_limit,
        workshop_now=base.NOW, workshop_day=game_date(base.NOW),
    )
    supply.update(changes or {})
    counts = dict.fromkeys(supply["names"], 0) | base.SUGAR | {"龙门币": 15000}
    counts.update(stock if stock is not None else {BUILT: 2})
    for name in skip:
        del counts[name]
    saved = deepcopy((supply, counts))
    result = training_supply.allocate(supply, STAGES, counts)
    assert saved == (supply, counts)
    return supply, counts, result


def test_disabled_by_default_and_manifest_does_not_expand_ordinary_recipe_graph():
    p = res.account().autopilot.daily
    assert not p.growth_karma_pad and not p.karma_pad_limit and not p.karma_pad_reserves
    old = res.supply(res.step(COST), **(PAD | {"growth_karma_pad": False}))
    new = res.supply(res.step(COST), **PAD)
    assert "padding_only" not in old and BUILT not in old["names"]
    assert set(new["padding_only"]) == {BUILT, PARTS}
    assert old["recipes"] == new["recipes"]


@pytest.mark.parametrize("invalid", [
    {"growth_karma": False}, {"growth_karma_pad": 1}, {"karma_pad_limit": 0},
    {"karma_pad_limit": True}, {"karma_pad_limit": 51}, {"karma_pad_reserves": {}},
    *({"karma_pad_reserves": {k: n}} for k, n in [
        ("近卫芯片", 0), (PARTS, 1), ("糖组", 3), ("龙门币", 0), (BUILT, -1), (BUILT, True),
        (BUILT, 1000000), (BUILT, "1"), (BUILT, 1.5),
    ]),
])
def test_explicit_grant_and_strict_source_floors(invalid):
    with pytest.raises(ValidationError):
        res.account(**(PAD | invalid))


def test_one_extra_batch_prices_the_whole_sequence_but_only_bills_one():
    supply, counts, report = plan(28, stock={BUILT: 3})
    action = report["next_craft"]
    assert action["padding"] == {"target": GOAL, "reserve": {BUILT: 1}}
    assert action["name"] == PARTS and action["output"] == 24
    assert report["training"]["farm_gaps"] == {BONUS: 1}
    assert report["workshop"]["morale"] == 8 and report["training"]["fees"] == 300
    assert report["workshop"]["padding"]["sources"] == [{"name": BUILT, "stock": 3, "free": 2, "reserve": 1}]
    assert "2 批" in report["workshop"]["padding"]["note"]
    p = res.account(**PAD).autopilot.daily
    daily = growth_calendar.allocate(p, supply, STAGES, counts, base.NOW, ())
    assert "为糖聚块垫刀" in str(daily["schedule"]) and BUILT + " × 1" in str(daily["schedule"])


@pytest.mark.parametrize("meter", [36, 37, 38, 39])
def test_roll_goes_to_needed_recipe_once_threshold_is_reachable(meter):
    _, _, report = plan(meter, others=[base.operator("年", 24)])
    selected = workshop_cycle.first(report)
    assert selected["name"] == GOAL and selected["worker"] == "九色鹿" and selected["rate"] == 100
    assert "padding" not in report["next_craft"] and report["workshop"]["padding"]["need"] == 0


@pytest.mark.parametrize("kwargs", [
    {"mood": 7}, {"mood": 0}, {"due": 3}, {"due": -5}, {"level": 2},
    {"stock": {BUILT: 1}}, {"stock": {BUILT: 3, "龙门币": 299}},
    {"changes": {"workshop_slots": 1}}, {"changes": {"padded": 3}},
    {"changes": {"workshop_limit": 299}}, {"progress": 27, "stock": {BUILT: 3}},
    {"progress": 27, "stock": {BUILT: 5}, "changes": {"padded": 1}},
    {"progress": 31, "stock": {BUILT: 5}, "changes": {"workshop_slots": 2}},  # 31+4+4 is possible but not with one spare slot
    {"progress": None, "history": 32}, {"progress": None, "history": 39},
    {"progress": True}, {"progress": 40}, {"progress": -1}, {"progress": 0},
    {"stock": {BUILT: 2, BONUS: 1}}, {"stock": {BUILT: 2, GOAL: 1}},
    {"skip": [BUILT]}, {"skip": [PARTS]}, {"skip": ["糖组"]},
    {"changes": {"work_items": [{"kind": "training", "priority": 1, "operator": "示例", "seconds": 10800}]}},
])
def test_no_extra_work_if_unfunded_unknown_urgent_or_useless(kwargs):
    _, _, report = plan(**kwargs)
    assert "padding" not in (report["next_craft"] or {})
    assert all("padding" not in job for job in report["workshop"]["jobs"])


def test_unknown_optional_products_do_not_block_normal_work_or_conversion():
    _, _, report = plan(skip=[PARTS], options={"growth_book_craft": True}, cost=COST | {"3302": 1})
    assert report["next_craft"]["name"] == GOAL and "growth_ranks" in report
    assert "growth_ranks" not in plan(skip=["糖组"])[2]


def test_probe_then_no_capacity_does_not_create_a_worker_swap_loop():
    for value in (None, 0):
        _, _, report = plan(value, others=[base.operator("年", 24)])
        row = workshop_cycle.first(report)
        assert row["name"] == GOAL and row["worker"] == "九色鹿" and row["meter"]["before"] == value


def test_history_gives_a_quote_only_never_a_payable_pad():
    _, _, report = plan(None, history=32)
    quote = report["workshop"]["padding"]
    assert not quote["live"] and BUILT in quote["note"] and quote["need"] == 4
    assert report["next_craft"]["name"] == GOAL
    assert workshop_cycle.first(report)["meter"]["before"] is None


def test_earlier_cutoff_on_a_later_priority_and_daily_reset_protect_real_jobs():
    supply, counts, _ = plan(later=[res.step({"30012": 1}, 3)])
    supply["orders"][1]["deadline"] = "2026-11-01T09:05"
    assert "padding" not in training_supply.allocate(supply, STAGES, counts)["next_craft"]
    _, _, report = plan(due=None, changes={"workshop_now": base.NOW.replace(hour=3, minute=47)})
    assert "padding" not in report["next_craft"]


@pytest.mark.parametrize("minutes,can_pad", [(13, False), (14, True)])
def test_leave_time_for_two_inventory_checks_and_final_training(minutes, can_pad):
    _, _, report = plan(due=minutes)
    assert ("padding" in report["next_craft"]) == can_pad


@pytest.mark.parametrize("value,target", [(0.1, GOAL), (500, "固源岩组")])
def test_same_priority_bonus_pool_compared_at_the_current_drop_prices(value, target):
    _, _, report = plan(38, cost=COST | {"30013": 1, "30022": 1}, stock={"固源岩": 5},
                        changes={"drop_prices": {"糖": value, BONUS: 30}})
    assert report["next_craft"]["name"] == target and workshop_cycle.first(report)["rate"] == 100


def test_measured_value_cannot_displace_a_higher_priority_or_earlier_deadline():
    for rank in [1, 2]:
        _, _, report = plan(38, later=[res.step({"30013": 1, "30022": 1}, rank)],
                            stock={"固源岩": 5}, changes={"drop_prices": {"糖": 500, BONUS: 1}})
        assert report["next_craft"]["name"] == GOAL


def test_available_real_batch_advances_causality_before_extra_spending():
    _, _, report = plan(35, cost=COST | {"30012": 1}, stock={"源岩": 3, BUILT: 8})
    assert report["next_craft"]["name"] == "固源岩" and "padding" not in report["next_craft"]
    assert "必做" in report["workshop"]["padding"]["note"]


def test_protect_later_cultivation_ingredients_and_per_source_reserve():
    for held, extra in [(5, False), (6, True)]:
        _, _, report = plan(35, reserve={"代糖": 1}, stock={"代糖": held},
                            later=[res.step({"30021": 2}, 5)])
        row = report["next_craft"]
        assert ("padding" in row) == extra
        if extra:
            assert row["parts"] == {"代糖": 3} and row["cost"] == 100 and "category" not in row
            assert report["training"]["fees"] == 400
            assert report["training"]["farm_gaps"] == {BONUS: 1}


def test_only_use_a_measured_surplus_when_savings_outweigh_replacement():
    for price, extra in [(1, True), (150, False)]:
        _, _, report = plan(35, reserve={"代糖": 1}, stock={"代糖": 4},
                            changes={"drop_prices": {"代糖": price, BONUS: 100}})
        assert ("padding" in report["next_craft"]) == extra


def test_combine_independent_sources_and_never_spend_the_same_carbon_twice():
    stock = {"碳": 3, "进阶加固建材": 1}
    reserve = dict.fromkeys(stock, 0)
    _, _, report = plan(32, stock=stock, reserve=reserve)
    assert report["next_craft"]["cost"] == 0
    assert "2 批" in report["workshop"]["padding"]["note"]
    _, _, report = plan(32, stock={"碳": 3}, reserve={"碳": 0})
    assert "padding" not in report["next_craft"]


def test_preserve_material_floor_and_daily_fee_quota_for_the_real_bill():
    for cash, cap, extra in [(500, 500, True), (499, 500, False), (500, 499, False)]:
        _, _, report = plan(35, reserve={"碳": 1}, stock={"碳": 2, "龙门币": cash},
                            options={"craft_lmd_limit": cap})
        assert ("padding" in report["next_craft"]) == extra
        assert "龙门币" not in report["training"]["farm_gaps"]


def facts_for(supply, report, counts):
    row = workshop_cycle.first(report)
    return report["next_craft"] | {
        "worker": workshop_cycle.worker(row, supply), "quantity": 1, "before": counts["龙门币"],
        "templates": "fixture", "scan": "a" * 32, "game_day": game_date(base.NOW),
    }


def test_expensive_building_bill_replayed_against_daily_ledger_and_day_boundary():
    opts = PAD | {"karma_pad_reserves": {"碳素组": 1}, "craft_lmd_limit": 8000}
    supply, counts, report = plan(options=opts, stock={"碳素组": 3}, skip=[PARTS])
    assert report["next_craft"]["cost"] == 7200
    facts = facts_for(supply, report, counts)
    p, day = res.account(**opts).autopilot.daily, game_date(base.NOW)
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE actions(owner,step,facts,evidence,outcome,resolved_at,game_day)")
        for outcome in ("verified", "manual_applied"):
            db.execute("INSERT INTO actions VALUES(?,?,?,?,?,?,?)",
                       ("fixture", "material_craft", json.dumps(facts), "{}", outcome, base.NOW.isoformat(), day))
        usage = daily_policy.usage(db, "fixture", day, base.NOW)
        assert usage["padded"] == usage["crafted"] == 2 and usage["craft_lmd"] == 14400
        assert not training_supply.allowed(p, usage, BUILT, facts)
        tomorrow = base.NOW + timedelta(days=1)
        assert daily_policy.usage(db, "fixture", game_date(tomorrow), tomorrow)["padded"] == 0


def test_forged_reserve_disabled_grant_and_exhausted_limits_rejected():
    supply, counts, report = plan()
    facts = facts_for(supply, report, counts)
    usage = {"padded": 0, "crafted": 0, "craft_lmd": 0}
    for change, expected in [({}, True), ({"growth_karma_pad": False}, False),
                             ({"karma_pad_reserves": {BUILT: 0}}, False), ({"craft_limit": 1}, False)]:
        p = res.account(**(PAD | change)).autopilot.daily
        assert training_supply.allowed(p, usage, PARTS, facts) is expected
    p = res.account(**PAD).autopilot.daily
    assert not training_supply.allowed(p, usage | {"padded": 3}, PARTS, facts)
    assert not training_supply.allowed(p, usage, PARTS, facts | {"padding": {"target": GOAL, "reserve": {BUILT: 0}}})
    assert not training_supply.allowed(p, usage, PARTS, {k: v for k, v in facts.items() if k != "padding"})


def test_small_unbounded_stock_never_expands_the_search_past_live_capacity():
    groups = {"碳": [("碳素", 3, 2, 0, 10), (PARTS, 1, 1, 200, 5)]}
    assert workshop_padding._sequence(groups, {"碳": 999999}, {}, 3, 3, 2, 200)[-1] == (
        ("碳", "碳素"), ("碳", PARTS))
    assert not workshop_padding._sequence(groups, {"碳": 3}, {}, 3, 3, 2, 200)


def test_equal_expected_attempts_prefer_lower_mood_regardless_of_grouping():
    groups = {"碳素": [("碳素组", 3, 4, 0, 10)], "碳": [("碳素", 3, 2, 0, 10)]}
    pick = workshop_padding._sequence(groups, {"碳素": 9, "碳": 3}, {}, 10, 13, 4, 800)
    assert pick[4] == 10
