"""Budget, claim and settlement boundaries for direct production and store packs."""

from copy import deepcopy
from pathlib import Path

import pytest
import test_growth_resources as resources
import test_growth_resources_daily as daily
import test_training_daily as tr
from pydantic import ValidationError

from core.automation import depot, growth_special, material_policy, training_supply
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.config import AutopilotAccountPolicy, DailyPolicy
from core.planners.monthly_card import game_date
from core.planners.training import item_name

BASE = {"material_mode": "growth", "growth_resources": True, "growth_special": True}
RED = {"growth_red_items": ["芯片助剂", "模组数据块"], "growth_red_limit": 500}
EVENT = {
    "growth_event_items": ["数据增补条", "数据增补仪"],
    "growth_event_name": "远航活动", "growth_shop_name": "远航商店",
    "growth_event_limit": 100, "growth_event_price": 10,
}
FACTORY = {"growth_factory": True, "growth_station": 2, "growth_factory_limit": 4}
ZERO = {"red": 0, "event": 0, "factory": 0}
ELITE = tr.GOAL | {"elite": 2, "level": 1, "skill": 3}


@pytest.mark.parametrize("options", [
    {}, {"growth_resources": False, **FACTORY}, {"growth_factory": 1},
    {"growth_factory": True, "growth_factory_limit": 0}, {**FACTORY, "growth_station": 10},
    {"growth_special": False, **FACTORY}, {"growth_red_items": ["芯片助剂"]},
    {**RED, "growth_red_items": ["数据增补条"]}, {**RED, "growth_red_items": ["高级凭证"]},
    {**RED, "growth_red_items": ["芯片助剂", "芯片助剂"]},
    {**RED, **EVENT, "growth_event_items": ["芯片助剂"]},
    {**EVENT, "growth_event_price": 0}, {**EVENT, "growth_event_limit": 0},
    {**EVENT, "growth_event_name": "  "}, {**EVENT, "growth_shop_name": ""},
])
def test_opt_in_needs_bounded_unique_sources(options):
    with pytest.raises(ValidationError):
        DailyPolicy(**(BASE | options))


def test_event_source_does_not_enable_independent_shop_or_duplicate_it():
    with pytest.raises(ValidationError):
        AutopilotAccountPolicy(daily=DailyPolicy(**BASE, **EVENT), allow_activity_shop=True)
    with pytest.raises(ValidationError, match="排除名单"):
        AutopilotAccountPolicy(daily=DailyPolicy(**BASE, **EVENT), activity_shop_excluded=["数据 增补条"])
    assert not DailyPolicy().growth_special


def test_manufacture_first_then_exact_catalyst_gap_and_no_reserved_chip_consumption():
    policy = BASE | FACTORY | RED
    plan = resources.supply(resources.step({"3223": 3, "3222": 1}), **policy)
    p = DailyPolicy(**policy)
    counts = {"近卫双芯片": 1, "近卫芯片组": 5, "芯片助剂": 1}

    def select():
        report = training_supply.allocate(plan, [], counts)
        assert not report["training"]["manual_gaps"]
        return growth_special.next_job(p, plan, report, counts, ZERO)

    first = select()
    assert first["kind"] == "factory" and first["gap"] == 2 and first["station"] == 2
    counts.update({"近卫双芯片": 2, "近卫芯片组": 3, "芯片助剂": 0})
    second = select()
    assert second["name"] == "芯片助剂" and second["gap"] == 1
    counts.update({"近卫芯片组": 2, "芯片助剂": 1})
    assert not select()
    counts.update({"近卫芯片组": 3})
    assert select()["gap"] == 1
    counts.clear()
    counts.update({"近卫双芯片": 3, "近卫芯片组": 1})
    assert not select()


def test_priority_manual_items_missing_inventory_and_daily_caps():
    policy = BASE | RED | EVENT | {"module_block_reserve": 1}
    plan = resources.supply(
        resources.step({"mod_update_token_1": 20, "mod_update_token_2": 4}, 1, "modules"),
        resources.step({"mod_unlock_token": 2}, 2, "modules"),
        resources.step({"3223": 1}, 3), **policy,
    )
    p = DailyPolicy(**policy)
    counts = {"数据增补条": 19, "数据增补仪": 4, "模组数据块": 2, "近卫双芯片": 0,
              "近卫芯片组": 2, "芯片助剂": 1}
    report = training_supply.allocate(plan, [], counts)
    assert report["training"]["special"] == [
        {"kind": "event", "name": "数据增补条", "gap": 1},
        {"kind": "red", "name": "模组数据块", "gap": 1},
    ]
    assert report["training"]["manual_gaps"] == {"近卫双芯片": 1}
    assert growth_special.next_job(p, plan, report, counts, ZERO)["name"] == "数据增补条"
    used = ZERO | {"event": 100}
    assert growth_special.next_job(p, plan, report, counts, used)["name"] == "模组数据块"
    assert not growth_special.next_job(p, plan, report, counts, used | {"red": 381})
    del counts["近卫双芯片"]
    assert training_supply.allocate(plan, [], counts)["training"]["special"] == []


@pytest.mark.parametrize("catalysts", [1, 2])
def test_shared_catalyst_respects_exact_priority_not_whole_profession(catalysts):
    p = DailyPolicy(**BASE, **FACTORY)
    plan = resources.supply(
        resources.step({"3223": 1}), resources.step({"3213": 1}, 2),
        resources.step({"3223": 1}, 3), **BASE, **FACTORY,
    )
    counts = {"近卫双芯片": 0, "先锋双芯片": 0, "近卫芯片组": 0, "先锋芯片组": 2, "芯片助剂": catalysts}
    report = training_supply.allocate(plan, [], counts)
    job = growth_special.next_job(p, plan, report, counts, ZERO)
    assert (job["name"] if job else None) == ("先锋双芯片" if catalysts == 2 else None)


def make_claim(tmp_path):
    cfg = daily.setup(tmp_path, op=tr.OP, goal=ELITE, reserve=0, material_farm=False,
                      growth_special=True, **FACTORY, **RED)
    a, data = cfg.accounts[0], Path(cfg.data_dir)
    ledger = Ledger(data)
    supply = training_supply.load(a, data)
    counts = {k: 100 for k in supply["names"]}
    counts.update({"近卫双芯片": 2, "近卫芯片组": 2, "芯片助剂": 0})
    choices = material_policy.catalog(a.autopilot.daily, a.maa_dir, supply)
    digest = depot.inputs(a, growth_special.STEP, choices, supply)[0]
    token = ledger.save_material_scan(a, game_date(), digest, counts, choices)
    report = training_supply.allocate(supply, choices, counts)
    job = growth_special.next_job(a.autopilot.daily, supply, report, counts, ZERO)
    return cfg, ledger, {
        "job": job, "scan": token, "templates": digest, "game_day": game_date(),
        "cost": 90, "before": 500, "quantity": 1, "remaining": 0,
    }


@pytest.mark.parametrize("issue", [
    "gap", "quantity", "name", "cost", "wrong_bill", "balance", "template", "plan", "scan", "kind", "type",
])
def test_ledger_recomputes_and_rejects_tampering(tmp_path, issue):
    cfg, ledger, f = make_claim(tmp_path)
    a = cfg.accounts[0]
    if issue == "plan":
        tr.save(cfg, ELITE, reserve=2000)
    elif issue == "gap":
        f["job"]["gap"] = 2
    elif issue == "type":
        f["job"]["gap"] = True
    elif issue == "name":
        f["job"]["name"] = "模组数据块"
    elif issue == "kind":
        f["job"]["kind"] = "event"
    else:
        f.update({
            "quantity": {"quantity": 2}, "cost": {"cost": 89}, "balance": {"before": 89},
            "wrong_bill": {"currency": "yellow"}, "scan": {"scan": "a" * 32}, "template": {"templates": "x"},
        }[issue])
    with pytest.raises(SafetyViolationError):
        ledger.claim(a, growth_special.STEP, "芯片助剂", f)
    assert not ledger.pending() and not ledger.material_scan(a)["used"]


@pytest.mark.parametrize("outcome", ["verified", "manual_applied", "manual_not_applied"])
def test_claim_single_use_and_manual_accounting(tmp_path, outcome):
    cfg, ledger, f = make_claim(tmp_path)
    a = cfg.accounts[0]
    token = ledger.claim(a, growth_special.STEP, "芯片助剂", f)
    assert ledger.material_scan(a)["used"]
    with pytest.raises(SafetyViolationError):
        ledger.claim(a, growth_special.STEP, "芯片助剂", f)
    e = {"kind": "red", "name": "芯片助剂", "quantity": 1, "cost": 90, "after": 410,
         "product_after": 1, "home": True}
    assert growth_special.settled("芯片助剂", f, e)
    with pytest.raises(SafetyViolationError, match="保留待核实"):
        ledger.close(token, "verified", e | {"product_after": 0})
    assert ledger.pending()
    for field, value in {"after": 409, "cost": 91, "product_after": True, "quantity": 2, "home": False}.items():
        assert not growth_special.settled("芯片助剂", f, e | {field: value})
    ledger.close(token, outcome, e if outcome == "verified" else {"checked": True})
    assert ledger.daily_usage(a, game_date())["special"]["red"] == (0 if outcome == "manual_not_applied" else 90)
    with pytest.raises(SafetyViolationError):
        ledger.claim(a, growth_special.STEP, "芯片助剂", deepcopy(f))


@pytest.mark.parametrize("role", range(1, 9))
def test_each_profession_only_uses_its_own_chip_pack(role):
    key = f"32{role}3"
    policy = BASE | FACTORY
    plan = resources.supply(resources.step({key: 1}), **policy)
    counts = {name: 2 for name in plan["names"]}
    counts[item_name(key)] = 0
    report = training_supply.allocate(plan, [], counts)
    job = growth_special.next_job(DailyPolicy(**policy), plan, report, counts, ZERO)
    assert job["parts"] == {item_name(key[:-1] + "2"): 2, "芯片助剂": 1}
