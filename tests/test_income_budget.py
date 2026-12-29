"""Physical balances, production deadlines and the single-order nature of a trade."""

from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import pytest
import test_deadline_schedule as day
import test_growth_resources as res
import test_growth_resources_daily as resources
import test_penguin_daily as penguin
import test_training_daily as regular
from pydantic import ValidationError

from core.automation import growth_calendar, growth_schedule, training_supply
from core.automation.growth_resources import EXP, LMD
from core.planners.daily_budget import local
from core.planners.drop_cost import Route
from core.planners.income_budget import GOLD, TRADE
from core.planners.monthly_card import game_date
from core.services import base_income, growth_budget

NOW = day.NOW.replace(day=1, hour=9)  # Sunday, both LS and CE are available.
CFG = day.CFG | {"base_collect": True, "growth_income": True, "deliver_orders": True,
                 "growth_production_limit": 6, "growth_gold_reserve": 2}
BOOST = {"base_drone": True, "drone_limit": 12, "drone_reserve": 10, "drone_product": "作战记录"}
RECORD = "中级作战记录"


def room(product=RECORD, station=1, *, ready=0, queued=0, remaining=None, **kwargs):
    name = "贸易站" if product == TRADE else "制造站"
    return {
        "room": name + str(station), "station": station, "product": product, "at": NOW.isoformat(),
        "ready": ready, "queued": queued, "idle": not (ready or queued), "remaining": remaining,
        "efficiency": 50, "orders": [], "capacity": 12, **kwargs,
    }


def trade(*orders, **kwargs):
    return room(TRADE, ready=len(orders), orders=[{"gold": k, "lmd": v} for k, v in orders], **kwargs)


def plan(orders, rooms, *, gold=2, drones=80, usage=None, options=None):
    settings = CFG | (options or {})
    supply = res.supply(*(res.step(cost, priority) for priority, _, cost in orders), **settings)
    for row, (_, minutes, _) in zip(supply["orders"], orders, strict=True):
        row["deadline"] = (NOW + timedelta(minutes=minutes)).isoformat()[:16]
    supply["income"] = {
        "source": "示例基建", "at": NOW.isoformat(), "rooms": rooms,
        "drones": {"at": NOW.isoformat(), "count": drones, "capacity": 200, "seconds_per_unit": 240},
    }
    counts = dict.fromkeys(supply["names"], 0)
    if gold is None:
        counts.pop(GOLD, None)
    else:
        counts[GOLD] = gold
    before = deepcopy((supply, counts))
    report = training_supply.allocate(supply, [res.CE, res.LS], counts)
    history = {"available": 120, "capacity": 135, "medicines": [], "base": usage or {}}
    routes = [Route(res.CE, {LMD: 1000}, {LMD: 500}), Route(res.LS, {EXP: 1000}, {EXP: 500})]
    report["schedule"] = growth_schedule.schedule(
        res.account(**settings).autopilot.daily, supply, report, NOW, history, {"runs": 4, "doses": 0, "event": 0},
        routes, {}, (), (), counts=counts,
    )
    assert before == (supply, counts)
    return report


def example():
    return plan([(1, 210, {"4001": 1500, "exp": 2000}), (2, 1440, {"4001": 2000})], [
        trade((3, 1500), (4, 2000)), room(GOLD, 1, ready=3, queued=4, remaining=1800),
        room(RECORD, 2, queued=2, remaining=1800),
    ], options=BOOST)["schedule"]


def actions(report):
    return [(a["kind"], a["quantity"]) for a in report["income"]["actions"]]


def test_income_only_offsets_forecast_not_warehouse_or_reservations():
    report = plan([(1, 210, {"4001": 2500, "exp": 2200})], [
        trade((2, 1500)), room(GOLD, ready=2), room(RECORD, 2, ready=2),
    ])
    assert report["training"]["farm_gaps"] == {LMD: 2500, EXP: 2200}
    assert report["income"]["projected"] == {"lmd": 1500, "xp": 2000, "gold": 2}
    assert report["income"]["gaps"] == {"lmd": 2500, "xp": 2200, "gold": 2}
    assert report["schedule"]["expected_sanity"] == 40
    assert report["schedule"]["days"][0]["runs"] == 2
    assert not report["income"]["covered"]


def test_priority_rollover_uses_exact_price_and_avoids_extra_orders():
    view = example()
    assert view["expected_sanity"] == 0
    assert [r["priority"] for r in view["income"]["actions"] if r["kind"] == "orders"] == [1, 2]
    assert view["income"]["projected"] == {"lmd": 3500, "xp": 2000, "gold": 7}
    assert any("收取" in r for r in view["days"][0]["actions"])
    assert not any(a["kind"] == "accelerate" for a in view["income"]["actions"])
    single = plan([(1, 600, {"4001": 100})], [trade((1, 900), (2, 1200))], gold=8)
    assert actions(single) == [("orders", 1)]
    assert single["income"]["projected"]["lmd"] == 900


def test_low_balance_refills_reserve_and_respects_shared_quota():
    rooms = [trade((3, 1500)), room(GOLD, efficiency=100)]
    orders = [(1, 480, {"4001": 500})]
    report = plan(orders, rooms, gold=1)
    assert actions(report) == [("produce", 4), ("harvest", 4), ("orders", 1)]
    assert report["income"]["gaps"]["gold"] == 4
    assert not actions(plan(orders, rooms, gold=None))
    assert not actions(plan(orders, rooms, gold=1, options={"deliver_orders": False}))
    assert not actions(plan(orders, rooms, gold=1, options={"growth_production_limit": 0}))
    limited = plan(orders, rooms, gold=1, usage={"produced": 4})
    assert actions(limited) == [("produce", 2), ("harvest", 2)]
    assert limited["income"]["projected"]["lmd"] == 0


def test_recover_before_minimum_acceleration_and_only_when_needed():
    orders = [(1, 60, {"exp": 950})]
    line = room(queued=1, remaining=3600)
    forecast = plan(orders, [line], drones=13, options=BOOST)
    assert actions(forecast) == [("accelerate", 5), ("harvest", 1)]
    speed, harvest = forecast["income"]["actions"]
    assert local(speed["at"]) == NOW + timedelta(seconds=480)
    assert local(harvest["at"]) == NOW + timedelta(minutes=50)
    assert forecast["schedule"]["expected_sanity"] == 0
    for opts in ({"drone_limit": 4}, {"drone_product": GOLD}, {"drone_reserve": 80}):
        assert not actions(plan(orders, [line], drones=13, options=BOOST | opts))
    assert not actions(plan(orders, [line], options=BOOST, usage={"drones": 1}))
    assert actions(plan(orders, [room(queued=1, remaining=2999)], options=BOOST)) == [("harvest", 1)]


def test_no_deadline_and_no_sample_keep_grants_distinct():
    supply = res.supply(res.step({"exp": 800}), **CFG)
    supply["income"] = {"rooms": [room(ready=1)], "at": NOW.isoformat()}
    p = res.account(**CFG).autopilot.daily
    report = growth_calendar.allocate(p, supply, [res.LS], dict.fromkeys(supply["names"], 0), NOW, ())
    assert actions(report) == [("harvest", 1)]
    assert "schedule" not in report
    assert EXP in report["income"]["covered"]
    missing = growth_calendar.allocate(p, supply, [res.LS], {}, NOW, ())
    assert not actions(missing) and missing["income"]["gaps"]["xp"] is None


def test_one_harvest_per_shift_and_carry_surplus_once():
    rows = [(1, 90, {"exp": 500}), (2, 240, {"exp": 900})]
    report = plan(rows, [room(ready=1)], options={"growth_production_limit": 0})
    assert actions(report) == [("harvest", 1)] and report["schedule"]["expected_sanity"] == 20
    report = plan(rows, [room(ready=2)], usage={"supply": ["harvest"]})
    assert local(report["income"]["actions"][0]["at"]).hour == 12
    assert report["schedule"]["expected_sanity"] == 20


def test_capacity_and_unpriced_order_cannot_finance_current_farm():
    rows = [(1, 90, {"exp": 2000, "4001": 1000})]
    view = plan(rows, [room(capacity=1, ready=1, queued=9), trade(remaining=1200)])
    assert view["income"]["projected"] == {"lmd": 0, "xp": 1000, "gold": 0}
    assert actions(view) == [("harvest", 1), ("check", 1)]
    assert view["schedule"]["expected_sanity"] == 40


def test_cannot_pay_when_already_complete_or_inventory_unproven():
    plan_rows = [(1, 300, {"4001": 1000})]
    assert not actions(plan(plan_rows, [trade((2, 1000))], gold=None))
    assert not actions(plan(plan_rows, [room(GOLD, ready=6)]))
    assert not actions(plan([(1, 300, {"exp": 500})], [room(ready=1, refill_off=False)]))
    assert not actions(plan([(1, 300, {"exp": 500})], [room(efficiency=None)]))


@pytest.mark.parametrize("override", [
    {"base_collect": False}, {"growth_sanity": False}, {"growth_production_limit": True},
    {"growth_production_limit": 100}, {"growth_gold_reserve": -1}, {"growth_income": 1},
    {"base_drone": True, "drone_limit": 0},
])
def test_implicit_permissions_are_rejected(override):
    with pytest.raises(ValidationError):
        res.account(**(CFG | override))


@pytest.mark.parametrize("timed", [False, True])
def test_budget_and_checklist_use_only_unused_role_scan(tmp_path, monkeypatch, timed):
    clock = penguin.clock.__wrapped__(monkeypatch)
    cfg, ledger = penguin.setup(tmp_path, clock.instant, "enabled")
    account, data = cfg.accounts[0], Path(cfg.data_dir)
    p = account.autopilot.daily
    p.base_collect = p.deliver_orders = p.growth_income = True
    goal = dict(resources.PROMOTE)
    now = local(clock.instant)
    if timed:
        goal["deadline"] = (now + timedelta(hours=3)).isoformat()[:16]
    regular.save(cfg, goal, reserve=0, craft=False)
    counts = {"近卫芯片": 4, "固源岩": 4, "装置": 3, "龙门币": 19000, GOLD: 4}
    ledger.save_material_scan(account, game_date(clock.instant), "a" * 64, counts, [])
    snap = {"rooms": [trade((2, 1000))], "at": now.isoformat(), "source": "示例基建"}
    monkeypatch.setattr(base_income, "snapshot", lambda *args, **kwargs: snap)

    def preview(first="training"):
        return growth_budget.report(account, data, priority=4, first=first, craft=False)

    result = preview()
    assert result["income"]["projected"]["lmd"] == 1000
    assert "交付赤金 × 2" in result["checklist"] and "示例基建" in result["checklist"]
    assert "income" not in preview(first="modules")
    if timed:
        assert result["schedule"]["income"] == result["income"]
        assert result["schedule"]["expected_sanity"] == 0
    else:
        assert "schedule" not in result
    assert not ledger.material_scan(account)["used"]
    with ledger._open(write=True) as db:
        db.execute("UPDATE material_scan SET used=1")
    assert not preview()["income"]["actions"]


def test_defer_covered_farm_while_chips_are_still_missing():
    supply = res.supply(res.step({"4001": 1000, "3221": 1}), **CFG)
    supply["income"] = {"rooms": [trade((1, 1000))], "at": NOW.isoformat()}
    counts = dict.fromkeys(supply["names"], 0) | {GOLD: 3}
    p = res.account(**CFG).autopilot.daily
    result = growth_calendar.allocate(p, supply, [res.CE, res.CHIP], counts, NOW, ())
    assert result["choice"] == res.CHIP
    assert LMD in result["income"]["covered"]
    assert result["training"]["farm_gaps"][LMD] == 1000


def test_reserved_dualchip_line_cannot_accept_another_batch():
    opts = {"growth_factory": True, "growth_station": 1, "growth_factory_limit": 1}
    report = plan([(1, 300, {"3223": 1, "exp": 900})], [room()], options=opts)
    assert not actions(report)
    assert any("预留给双芯片" in s for s in report["income"]["notes"])


def test_near_deadline_collect_ready_stock_before_a_battle():
    report = plan([(1, 4, {"exp": 600})], [room(ready=1)])
    assert actions(report) == [("harvest", 1)]
    assert not report["schedule"]["expected_sanity"]


def test_same_unfunded_order_is_not_counted_twice():
    report = plan([(1, 150, {"4001": 100}), (2, 650, {"4001": 200})], [trade((3, 1500))])
    assert not actions(report)
    assert report["income"]["gaps"]["gold"] == 3
