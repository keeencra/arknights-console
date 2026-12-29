"""Synthetic, inventory-bound route comparisons for chip pairs and CA drops."""

from copy import deepcopy

import pytest
import test_growth_resources as resources
import test_workshop_budget as workshop
from pydantic import ValidationError

from core.automation import penguin_plan, training_supply, workshop_cycle, workshop_journal
from core.automation.safety import SafetyViolationError
from core.planners.workshop_routes import BOOKS

LOW, MID, HIGH = BOOKS
CHIP, OTHER = "近卫芯片", "特种芯片"
PACK, OTHER_PACK = CHIP + "组", OTHER + "组"
KNOBS = {"growth_book_craft": True, "growth_chip_convert": True, "growth_karma": True}
ACTIVE = workshop.POLICY | KNOBS
DEER = workshop.operator("九色鹿", 24, "加工站")
STAGES = [resources.stage("CA-5", LOW, MID, HIGH), resources.stage("PR-D-1", CHIP, OTHER)]


def decide(cost, stock, *people, opts=None, skip=(), due=180):
    return workshop.plan([(1, due, cost)], stock, *(people or [DEER]), opts=KNOBS | (opts or {}),
                         stages=STAGES, skip=skip)


@pytest.mark.parametrize("key", KNOBS)
def test_separate_grants_default_off_and_require_controlled_workshop(key):
    assert not getattr(resources.account().autopilot.daily, key)
    with pytest.raises(ValidationError):
        resources.account(**{key: True})
    with pytest.raises(ValidationError):
        resources.account(**(ACTIVE | {key: 1}))


@pytest.mark.parametrize("held,spare,missing", [(0, 2, 4), (3, 3, 2), (1, 6, 0)])
def test_only_surplus_of_the_matching_tier_can_be_traded(held, spare, missing):
    result = decide({"3221": 4, "3281": held}, {OTHER: held + spare})
    assert result["training"]["farm_gaps"].get(CHIP, 0) == missing
    job = result["next_craft"]
    if missing == 4:
        assert not job
        return
    assert job["parts"] == {OTHER: 3} and job["output"] == 2 and job["category"] == "chip"
    assert result["workshop"]["fees"] == 0
    assert result["workshop"]["jobs"][0]["count"] == (4 - missing) // 2
    assert "转换" in str(result["schedule"]["days"])


def test_odd_chip_deficit_waits_for_a_real_drop_without_overproduction():
    result = decide({"3221": 3}, {CHIP: 2, OTHER: 8})
    assert not result["next_craft"] and result["training"]["farm_gaps"] == {CHIP: 1}
    assert result["choice"]["stage"] == "PR-D-1"
    after = decide({"3221": 3}, {CHIP: 3, OTHER: 8})
    assert not after["choice"] and not after["workshop"]["jobs"]


@pytest.mark.parametrize("owned,batches", [(0, 1), (1, 2)])
def test_dualchips_protect_only_the_parts_of_unfinished_units(owned, batches):
    goals = [(1, 100, {"3223": 2}), (2, 80, {"3283": 1})]
    stock = {OTHER_PACK: 6, "芯片助剂": 4, "特种双芯片": owned}
    result = workshop.plan(goals, stock, DEER, opts=KNOBS)
    job, = result["workshop"]["jobs"]
    assert job["name"] == PACK and job["count"] == batches
    assert result["training"]["farm_gaps"].get(PACK, 0) == 4 - 2 * batches
    assert result["training"]["manual_gaps"]["近卫双芯片"] == 2


def test_same_batch_can_cover_two_priorities_but_never_borrow_reserved_chips():
    goals = [(1, 100, {"3221": 1}), (2, 30, {"3221": 1, "3281": 2})]
    result = workshop.plan(goals, {OTHER: 5}, DEER, opts=KNOBS)
    job, = result["workshop"]["jobs"]
    assert job["priority"] == 1 and job["count"] == 1
    assert not result["training"]["farm_gaps"]
    assert not workshop.plan(goals, {OTHER: 4}, DEER, opts=KNOBS)["next_craft"]


def test_two_hop_book_chain_and_real_bonus_remove_remaining_batches():
    result = decide({"3303": 1}, {LOW: 9})
    assert [(j["name"], j["count"]) for j in result["workshop"]["jobs"]] == [(MID, 3), (HIGH, 1)]
    assert result["next_craft"]["name"] == MID and not result["choice"]
    after = decide({"3303": 1}, {LOW: 6, MID: 2})
    assert [(j["name"], j["count"]) for j in after["workshop"]["jobs"]] == [(MID, 1), (HIGH, 1)]
    done = decide({"3303": 1}, {LOW: 3, MID: 1, HIGH: 1})
    assert not done["next_craft"] and not done["choice"]


def test_direct_demand_for_skill_level_is_protected_before_synthesis():
    report = workshop.plan([(1, 90, {"3303": 1}), (2, 180, {"3302": 2})],
                           {MID: 4}, DEER, opts=KNOBS)
    assert report["training"]["farm_gaps"] == {HIGH: 1} and not report["next_craft"]


def test_rest_can_wait_but_imminent_deadline_and_daily_caps_can_force_a_run():
    exhausted = workshop.operator("九色鹿", 0, "加工站")
    urgent = decide({"3302": 1}, {LOW: 3}, exhausted)
    assert urgent["choice"] and not urgent["next_craft"]
    later = decide({"3302": 1}, {LOW: 3}, exhausted, due=1520)
    assert not later["choice"] and not later["workshop"]["jobs"][0]["worker"]
    urgent = decide({"3303": 1}, {LOW: 9}, opts={"craft_limit": 3})
    assert not urgent["next_craft"] and urgent["training"]["farm_gaps"] == {HIGH: 1}


def test_ordinary_grants_do_not_add_any_conversion_inputs():
    supply = resources.supply(resources.step({"3221": 2, "3303": 1}), **workshop.POLICY)
    assert "conversions" not in supply and OTHER not in supply["names"] and MID not in supply["names"]
    assert not decide({"3221": 2}, {OTHER: 6}, opts={"growth_chip_convert": False})["next_craft"]
    assert not decide({"3303": 1}, {MID: 6}, opts={"growth_book_craft": False})["next_craft"]


@pytest.mark.parametrize("missing", [OTHER, LOW, "龙门币"])
def test_incomplete_inventory_never_schedules_a_conversion_or_run(missing):
    result = decide({"3221": 2, "3302": 1}, {OTHER: 3, LOW: 3}, skip=[missing])
    assert not result["workshop"]["jobs"] and not result["choice"] and not result["next_craft"]


def quoted(cost, stock, *, worker=DEER, samples=(), progress=None, cap=8, feedback=None):
    p = resources.account(**ACTIVE).autopilot.daily
    supply = resources.supply(resources.step(cost), **ACTIVE)
    supply.update(staff={"people": {worker["name"]: worker}, "rooms": {}},
                  workshop={"notes": [], "receipts": [], "restore": None},
                  workshop_seat={"name": worker["name"], "mood": worker["mood"]},
                  workshop_meters=progress or {}, workshop_now=workshop.NOW, workshop_slots=cap,
                  workshop_day="2026-11-01", workshop_cap=cap)
    supply["orders"][0]["deadline"] = "2026-11-01T12:00"
    choices, rows = [], []
    for stage, price, drops in samples:
        option = {"stage": stage, "cost": price, "stage_id": stage, "drops": list(drops)}
        choices.append(option)
        for name, rate in drops.items():
            rows.append({**option, "name": name, "times": 100, "quantity": int(rate * 100),
                         "item_id": supply["item_ids"][name]})
    counts = dict.fromkeys(supply["names"], 0) | {"龙门币": 9000} | stock
    saved = deepcopy((supply, counts, choices))
    report = penguin_plan.plan(p, supply, choices, counts, {}, 0, {"state": "ready", "rows": rows},
                               feedback=feedback, now=workshop.NOW)
    assert saved == (supply, counts, choices)
    return supply, report


def test_feedback_reprices_direct_books_against_a_lower_tier_run():
    samples = [("CA-5", 30, {HIGH: 1}), ("CA-3", 16, {MID: 3})]
    _, result = quoted({"3303": 1}, {}, samples=samples)
    assert result["choice"]["stage"] == "CA-3" and result["training"]["farm_gaps"] == {MID: 3}
    assert not result["next_craft"] and result["workshop"]["jobs"][0]["name"] == HIGH
    assert result["efficiency"]["expected_sanity"] == 16

    class Recent:
        def material(self, option, row):
            return 0.5 if row["name"] == MID else 1

    _, revised = quoted({"3303": 1}, {}, samples=samples, feedback=Recent())
    assert revised["choice"]["stage"] == "CA-5" and not revised["workshop"]["jobs"]
    assert revised["efficiency"]["expected_sanity"] == 30


@pytest.mark.parametrize("cost,chosen", [(12, MID), (36, CHIP)])
def test_competing_single_slot_goes_to_the_larger_sanity_saving(cost, chosen):
    _, report = quoted({"3221": 2, "3302": 1}, {LOW: 3, OTHER: 3}, cap=1,
                       samples=[("CA-3", 30, {MID: 1}), ("PR-D-1", cost, {CHIP: 1})])
    assert report["next_craft"]["name"] == chosen
    assert report["efficiency"]["expected_sanity"] == min(2 * cost, 30)


@pytest.mark.parametrize("counter,before,expected", [("因果", 39, 100), ("业报", 72, 10), ("因果", 12, 10)])
def test_only_one_batch_can_use_the_observed_guarantee(counter, before, expected):
    _, report = quoted({"3302": 3}, {LOW: 9}, progress={counter: before})
    jobs = report["workshop"]["jobs"]
    assert jobs[0]["rate"] == expected and sum(j["count"] for j in jobs) == 3
    assert sum(j["count"] for j in jobs if j["rate"] == 100) == int(expected == 100)


def test_a_guarantee_can_avoid_a_whole_run_but_does_not_clear_the_fallback_until_it_lands():
    _, result = quoted({"3302": 2}, {LOW: 3}, samples=[("CA-3", 16, {MID: 2})], progress={"因果": 39})
    assert result["next_craft"]["name"] == MID and result["workshop"]["jobs"][0]["rate"] == 100
    assert result["training"]["farm_gaps"] == {MID: 1}
    assert result["choice"]["stage"] == "CA-3"
    _, done = quoted({"3302": 2}, {MID: 2}, samples=[("CA-3", 16, {MID: 2})], progress={"因果": 0})
    assert not done["choice"] and not done["next_craft"]


def test_only_ready_formula_can_claim_a_counter_and_one_grounded_bonus_changes_the_order():
    supply, _ = quoted({"30013": 1, "30024": 1}, workshop.SUGAR, progress={"因果": 38})
    original = supply["orders"][0]
    supply["orders"] = [
        {**original, "materials": {"固源岩组": 1}, "item_costs": {"30013": 1}},
        {**original, "materials": {"糖聚块": 1}, "item_costs": {"30024": 1}, "priority": 2},
    ]
    counts = dict.fromkeys(supply["names"], 0) | {"龙门币": 9000} | workshop.SUGAR
    result = training_supply.allocate(supply, [], counts)
    first = workshop_cycle.first(result)
    assert first["name"] == "糖聚块" and first["meter"]["before"] == 38 and first["rate"] == 100
    assert sum(row["rate"] == 100 for row in result["workshop"]["jobs"]) == 1


def test_live_grant_is_needed_even_if_the_previous_receipt_predicted_a_guarantee():
    account = resources.account(**ACTIVE)
    supply, report = quoted({"3302": 2}, {LOW: 6}, progress={"因果": 39})
    row = workshop_cycle.first(report)
    facts = {"worker": workshop_cycle.worker(row, supply), "cost": 0}
    with workshop_journal.observed(account, "fixture", supply["workshop_seat"]):
        with pytest.raises(SafetyViolationError):
            workshop_cycle.authorize(account, supply, report, facts)
        with workshop_journal.measured(account, "fixture", {"因果": 39}):
            workshop_cycle.authorize(account, supply, report, facts)
    assert not workshop_journal.meters(account, "fixture")


@pytest.mark.parametrize("bad", ["category", "count", "pair", "quota", "revoke", "none"])
def test_claim_cannot_fabricate_a_zero_fee_two_chip_batch(bad):
    p = resources.account(**ACTIVE).autopilot.daily
    supply, report = quoted({"3221": 2}, {OTHER: 3}, progress={"因果": 0})
    worker = workshop_cycle.worker(workshop_cycle.first(report), supply)
    facts = {**report["next_craft"], "worker": worker, "before": 9000, "quantity": 1,
             "templates": "fixture", "scan": "a" * 32, "game_day": "2026-11-01"}
    usage = {"crafted": p.craft_limit if bad == "quota" else 0, "craft_lmd": 0}
    if bad == "category":
        facts["category"] = "book"
    if bad == "count":
        facts["output"] = 1
    if bad == "pair":
        facts.update(parts={OTHER: 2}, stock={OTHER: 3})
    if bad == "revoke":
        p.growth_chip_convert = False
    assert training_supply.allowed(p, usage, CHIP, facts) is (bad == "none")
