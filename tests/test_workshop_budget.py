"""The same account plan is re-evaluated from a new inventory, never a lucky expectation."""

from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest
import test_growth_resources as res
import test_workshop_data as data
from pydantic import ValidationError

from core.automation import (
    growth_calendar,
    growth_priority,
    growth_schedule,
    material_policy,
    workshop_cycle,
)
from core.planners import training, workshop_budget
from core.planners.daily_budget import local

NOW = local("2026-11-01T09:00")
POLICY = {"growth_workshop": True, "base_shift": True, "growth_auto_train": True, "growth_sanity": True,
          "sanity_clear": True, "operator_training": True, "training_actions": ["level"], "craft_limit": 8}
SUGAR = {"糖组": 2, "异铁组": 1, "轻锰矿": 1}
ROCK = res.stage("1-7", "固源岩")


def operator(name, mood, room="", **details):
    return data.person(name, 2) | {"mood": mood, "room": room, "duty": "", "tired": False, **details}


def plan(goals, stock, *ops, opts=None, stages=(), reserve=0, skip=(), timed=True):
    settings = POLICY | (opts or {})
    p = res.account(**settings).autopilot.daily
    supply = res.supply(*(res.step(cost, rank) for rank, _, cost in goals), reserve=reserve, **settings)
    if timed:
        for row, (_, minutes, _) in zip(supply["orders"], goals, strict=True):
            row["deadline"] = (NOW + timedelta(minutes=minutes)).isoformat()[:16]
    supply["staff"] = {
        "people": {op["name"]: op for op in ops},
        "rooms": {"加工站": {"staff": [op["name"] for op in ops if op["room"] == "加工站"]}},
    }
    supply["workshop"] = {"notes": [], "restore": None, "receipts": []}
    supply["workshop_limit"] = p.craft_lmd_limit
    counts = dict.fromkeys(supply["names"], 0) | {"龙门币": 10000} | stock
    for key in skip:
        del counts[key]
    saved = deepcopy((counts, supply))
    report = growth_calendar.allocate(p, supply, list(stages), counts, NOW, ())
    assert saved == (counts, supply)
    return report


def example():
    return plan([(1, 360, {"30024": 1, "30013": 1}), (2, 1980, {"30044": 1})],
                SUGAR | {"固源岩": 5, "异铁组": 3, "全新装置": 1, "聚酸酯组": 1},
                operator("莱伊", 4, "加工站"), operator("蓝毒", 18), operator("瑕光", 24, "宿舍1"))


def test_same_rank_craft_may_avoid_a_second_craft_but_never_prespend_the_drop():
    report = example()
    view = report["workshop"]
    assert view == report["schedule"]["workshop"]
    assert [job["name"] for job in view["jobs"]] == ["糖聚块", "固源岩组", "异铁块"]
    assert report["next_craft"]["name"] == "糖聚块"
    assert view["jobs"][0]["worker"] == "莱伊"
    assert view["jobs"][0]["rate"] == 18 and view["jobs"][0]["use"] == 4
    assert view["jobs"][1]["worker"] == "蓝毒"
    assert view["fees"] == 800 and view["morale"] == 10
    # After the actual receipt the rock group is already owned. Its five inputs stay put.
    after = plan([(1, 360, {"30024": 1, "30013": 1}), (2, 1980, {"30044": 1})],
                 {"糖聚块": 1, "固源岩组": 1, "固源岩": 5, "异铁组": 2, "全新装置": 1, "聚酸酯组": 1},
                 operator("蓝毒", 18))
    assert after["next_craft"]["name"] == "异铁块" and after["workshop"]["fees"] == 300


@pytest.mark.parametrize("received", [False, True])
def test_refreshed_depot_cancels_both_stage_and_recipe_only_if_drop_landed(received):
    goals = [(1, 360, {"30024": 1, "30013": 1})]
    before = plan(goals, SUGAR, operator("莱伊", 24), stages=[ROCK], timed=False)
    assert before["training"]["farm_gaps"] == {"固源岩": 5}
    assert growth_priority.pick(before, None, res.account(**POLICY).autopilot.daily) == material_policy.CRAFT
    after = plan(goals, {"糖聚块": 1, "固源岩组": int(received)}, operator("莱伊", 20),
                 stages=[ROCK], timed=False)
    assert after["choice"] == (None if received else ROCK)
    assert after["training"]["farm_gaps"] == ({} if received else {"固源岩": 5})
    assert after["workshop"]["fees"] == (0 if received else 200)
    assert not after["next_craft"]


def test_zero_fee_is_per_confirmed_eligible_operator_and_preserves_paid_training_reserve():
    goals = [(1, 300, {"30024": 1, "4001": 5000})]
    stock = SUGAR | {"龙门币": 5500}
    free = plan(goals, stock, operator("蓝毒", 24), operator("瑕光", 24),
                opts={"craft_lmd_limit": 0}, reserve=500)
    assert free["next_craft"]["cost"] == 0 and free["next_craft"]["floor"] == 5500
    assert free["workshop"]["fees"] == free["training"]["fees"] == 0
    assert free["workshop"]["jobs"][0]["worker"] == "瑕光"
    paid = plan(goals, stock, operator("瑕光", 24, "制造站1"), operator("蓝毒", 12), reserve=500)
    assert paid["training"]["farm_gaps"] == {"龙门币": 300}
    assert not paid["next_craft"] and paid["workshop"]["fees"] == 300


@pytest.mark.parametrize("other", [
    operator("蓝毒", 3), operator("蓝毒", 22, "宿舍1"), operator("蓝毒", 24, tired=True),
    operator("蓝毒", 24, "训练室"), operator("蓝毒", 24, duty="协助"),
])
def test_no_recruitment_from_busy_exhausted_or_resting_people(other):
    view = plan([(1, 90, {"30024": 1})], SUGAR, other)["workshop"]
    assert not view["jobs"][0]["worker"] and view["jobs"][0]["rate"] is None


def test_mood_can_cover_only_one_unit_and_cannot_be_reused():
    report = plan([(1, 120, {"30024": 3})], {k: 3 * v for k, v in SUGAR.items()},
                  operator("蓝毒", 4), operator("瑕光", 8))
    jobs = report["workshop"]["jobs"]
    assert [(j["worker"], j["count"], j["use"]) for j in jobs] == [("蓝毒", 1, 4), ("瑕光", 2, 4)]
    assert report["training"]["fees"] == 300


@pytest.mark.parametrize("rank,minutes", [(2, 30), (1, 300)])
def test_better_possible_drop_never_displaces_an_earlier_goal(rank, minutes):
    report = plan([(1, 120, {"30013": 1}), (rank, minutes, {"30024": 1})],
                  SUGAR | {"固源岩": 5}, operator("莱伊", 24))
    assert report["next_craft"]["name"] == "固源岩组"
    assert report["workshop"]["jobs"][0]["deadline"] == "2026-11-01T11:00"


def test_unknown_ingredients_do_not_authorize_an_estimate():
    report = plan([(1, 120, {"30024": 1})], SUGAR, operator("莱伊", 24), skip=["糖组"])
    assert not report["workshop"]["jobs"] and not report["next_craft"]
    assert report["training"]["fees"] == report["workshop"]["fees"] == 0


def test_blocked_higher_priority_reserves_morale_but_does_not_change_the_live_reading():
    report = plan([(1, 120, {"30013": 1}), (2, 360, {"30024": 1})],
                  SUGAR, operator("莱伊", 24, "加工站"))
    row = next(j for j in report["workshop"]["jobs"] if j["name"] == report["next_craft"]["name"])
    assert row["name"] == "糖聚块" and row["ready"] and row["mood"] == 24
    assert report["workshop"]["morale"] > row["use"]


def test_plan_keeps_priority_but_marks_a_paid_recipe_blocked_by_today_limit():
    report = plan([(1, 90, {"30024": 1})], SUGAR, operator("蓝毒", 24), opts={"craft_lmd_limit": 0})
    job, = report["workshop"]["jobs"]
    assert not job["ready"] and "超出今日剩余加工费额度" in job["detail"]
    assert report["next_craft"]["cost"] == 300  # Parent stops here, no lower priority substitution.


def test_daily_piece_limit_applies_even_to_a_confirmed_free_operator(monkeypatch):
    original = growth_schedule.context

    def used(*args):
        energy, usage = original(*args)
        return energy, {**usage, "craft": 8}

    monkeypatch.setattr(growth_schedule, "context", used)
    report = plan([(1, 90, {"30024": 1})], SUGAR, operator("瑕光", 24), opts={"craft_lmd_limit": 0})
    job, = report["workshop"]["jobs"]
    assert job["cost"] == 0 and not job["ready"] and "件数已用完" in job["detail"]


@pytest.mark.parametrize("change", ["none", "quantity", "kind", "deadline", "unknown"])
def test_combined_list_reconciles_discounts_and_reallocates_money_downstream(change):
    report = plan([(1, 120, {"30024": 2})], {k: 2 * n for k, n in SUGAR.items()},
                  operator("蓝毒", 4), operator("瑕光", 4))
    view = report["workshop"]
    assert [job["cost"] for job in view["jobs"]] == [300, 0]
    stock = {"30024": 0}
    if change != "unknown":
        stock["4001"] = 3100
    budget = training.MaterialBudget(stock, 100, 0, True)
    targets = [{"priority": 1, "kind": "training", "deadline": "2026-11-01T11:00",
                **budget.allocate({"30024": 1, "4001": 500})} for _ in range(2)]
    targets.append({"priority": 2, "kind": "modules", **budget.allocate({"4001": 2000})})
    totals = budget.totals()
    total = next(t for t in totals if t["id"] == "4001")
    total.update(training=1600, modules=2000)
    if change == "quantity":
        targets[1]["jobs"][0]["count"] = 2
    elif change in ("kind", "deadline"):
        targets[1][change] = "modules" if change == "kind" else "2026-11-01T12:00"
    saved = deepcopy((targets, totals))
    workshop_budget.reconcile_fees({"targets": targets, "totals": totals, "workshop": view})
    if change not in ("none", "unknown"):
        assert saved == (targets, totals) and "原价" in view["notes"][-1]
        return
    rows = [next(m for m in t["materials"] if m["id"] == "4001") for t in targets]
    assert [r["required"] for r in rows] == [800, 500, 2000]
    assert (total["required"], total["training"], total["modules"]) == (3300, 1300, 2000)
    assert total["gap"] == rows[-1]["gap"] == (None if change == "unknown" else 300)
    assert rows[-1]["available"] == (None if change == "unknown" else 1700)


@pytest.mark.parametrize("due,minutes", [(20, 10), (120, 30), (1440, 180)])
def test_no_ready_worker_rechecks_earlier_before_a_deadline(monkeypatch, due, minutes):
    report = plan([(1, due, {"30024": 1})], SUGAR, operator("蓝毒", 2))
    monkeypatch.setattr(workshop_cycle.rotation, "utc_now", lambda: NOW)
    s = SimpleNamespace()
    supply = {"workshop_seat": {"name": "", "mood": None}}
    assert not report["workshop"]["jobs"][0]["ready"]
    assert "恢复心情" in workshop_cycle.prepare(s, supply, report, {})
    assert local(s.growth_wait["next_at"]) == NOW + timedelta(minutes=minutes)


@pytest.mark.parametrize("missing", ["base_shift", "growth_auto_train", "growth_sanity", "material_craft", "growth_expand"])
def test_requires_explicit_authorization(missing):
    with pytest.raises(ValidationError):
        res.account(**(POLICY | {missing: False}))
    assert not res.account().autopilot.daily.growth_workshop
