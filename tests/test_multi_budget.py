"""Cross-room constraints are evaluated with synthetic inventory and a fixed game clock."""

from copy import deepcopy
from datetime import timedelta

import pytest
import test_growth_resources as resources
import test_growth_special as special
import test_income_budget as single
from pydantic import ValidationError

from core.automation import growth_calendar, growth_priority, growth_special
from core.planners.daily_budget import local
from core.planners.income_budget import GOLD

NOW = single.NOW
RECORD = single.RECORD
room, trade = single.room, single.trade
MULTI = {"growth_multi": True, "growth_factories": [1, 2, 3], "growth_trades": [1, 2],
         "growth_products": [GOLD, RECORD]}


def plan(costs, rooms, *, settings=None, due=210, **kwargs):
    return single.plan([(1, due, costs)], rooms, options=MULTI | (settings or {}), **kwargs)


def actions(report, kind):
    return [item for item in report["income"]["actions"] if item["kind"] == kind]


def example():
    return plan({"4001": 3500, "exp": 3000}, [
        trade((3, 1500)), trade((4, 2000), station=2), room(GOLD, 1, ready=5, queued=2, remaining=600),
        room(RECORD, 2, queued=1, remaining=5400), room(GOLD, 3),
    ], due=420, settings=single.BOOST)["schedule"]


def test_share_queues_across_two_factories_and_each_priced_order_once():
    report = example()
    assert report["income"]["projected"] == {"lmd": 3500, "xp": 3000, "gold": 7}
    assert report["expected_sanity"] == 0
    assert {a["room"] for a in actions(report, "orders")} == {"贸易站1", "贸易站2"}
    assert sum(a["quantity"] for a in actions(report, "produce")) == 2
    assert all(r["original"] == r["product"] for r in report["income"]["rooms"])
    assert not actions(report, "accelerate")


def test_two_factories_fill_same_gap_in_parallel_and_share_limit():
    rooms = [room(RECORD, 1), room(RECORD, 2)]
    report = plan({"exp": 4000}, rooms, due=270)
    jobs = actions(report, "produce")
    assert [(a["station"], a["quantity"]) for a in jobs] == [(1, 2), (2, 2)]
    assert all(local(job["at"]) == NOW for job in jobs)
    assert len(actions(report, "harvest")) == 2
    assert report["schedule"]["expected_sanity"] == 0
    limited = plan({"exp": 4000}, rooms, due=270, usage={"produced": 3})
    assert sum(j["quantity"] for j in actions(limited, "produce")) == 3
    assert limited["income"]["projected"]["xp"] == 3000
    assert limited["schedule"]["expected_sanity"] == 20


def test_per_station_harvest_and_trade_do_not_replay_this_shift():
    usage = {"supply": ["orders", "harvest"], "harvest_rooms": [1], "order_rooms": [2]}
    report = plan({"4001": 1500, "exp": 2000}, [
        room(RECORD, 1, ready=1), room(RECORD, 2, ready=1),
        trade((1, 1200)), trade((1, 1400), station=2),
    ], usage=usage, due=80, gold=4)
    assert [r["station"] for r in actions(report, "harvest")] == [2]
    assert [r["station"] for r in actions(report, "orders")] == [1]
    assert report["income"]["projected"] == {"lmd": 1200, "xp": 1000, "gold": 0}


def test_no_extra_production_if_inventory_or_running_batches_cover_demand():
    report = plan({"exp": 900}, [room(GOLD), room(RECORD, 2, queued=1, remaining=90)])
    assert single.actions(report) == [("harvest", 1)]
    report = plan({"4001": 1000}, [trade((1, 1500)), trade((1, 2000), station=2)], gold=5)
    assert len(actions(report, "orders")) == 1


def test_switch_requires_idle_authorized_room_recipe_and_production_budget():
    report = plan({"exp": 900}, [room(GOLD)])
    assert single.actions(report) == [("switch", 1), ("produce", 1), ("harvest", 1)]
    assert actions(report, "switch")[0]["previous"] == GOLD
    for settings in ({"growth_products": []}, {"growth_products": [GOLD]}, {"growth_factories": [2]},
                     {"growth_production_limit": 0}):
        assert not single.actions(plan({"exp": 900}, [room(GOLD)], settings=settings))
    for details in ({"queued": 3}, {"ready": 1}, {"refill_off": False}, {"staffed": False},
                    {"staffed": None}, {"idle": None}):
        assert not single.actions(plan({"exp": 900}, [room(GOLD, **details)]))
    assert not single.actions(plan({"exp": 900}, [room(GOLD)], usage={"switch_rooms": [1]}))


def test_room_bonus_and_morale_can_change_the_assignment():
    settings = single.CFG | MULTI
    p = resources.account(**settings).autopilot.daily
    supply = resources.supply(resources.step({"exp": 900}), **settings)
    supply["income"] = {"rooms": [room(RECORD, 1), room(RECORD, 2)]}
    supply["staff"] = {"rooms": {"制造站1": {"staff": ["甲"]}, "制造站2": {"staff": ["乙"]}},
                       "people": {"甲": {"mood": 2}, "乙": {"mood": 22}}}
    before = deepcopy(supply)
    report = growth_calendar.allocate(p, supply, [resources.LS], dict.fromkeys(supply["names"], 0), NOW, ())
    assert actions(report, "produce")[0]["station"] == 2
    assert report["income"]["rooms"][0]["morale"] == 2 and supply == before
    faster = plan({"exp": 900}, [room(RECORD, 1, efficiency=10), room(RECORD, 2, efficiency=70)])
    assert actions(faster, "produce")[0]["station"] == 2


def test_multiple_rooms_share_drones_and_cannot_accelerate_same_room_twice():
    rooms = [room(RECORD, 1, queued=1, remaining=3600), room(RECORD, 2, queued=1, remaining=3600)]
    report = plan({"exp": 2000}, rooms, due=60, settings=single.BOOST, drones=17)
    jobs = actions(report, "accelerate")
    assert [(a["station"], a["quantity"]) for a in jobs] == [(1, 5), (2, 5)]
    assert local(jobs[1]["at"]) == NOW + timedelta(seconds=720)
    assert report["schedule"]["expected_sanity"] == 0
    report = plan({"exp": 2000}, rooms, due=60, settings=single.BOOST, usage={
        "drones": 5, "drone_rooms": ["制造站1"],
    })
    assert [a["station"] for a in actions(report, "accelerate")] == [2]
    report = plan({"exp": 2000}, rooms, due=60, settings=single.BOOST | {"drone_limit": 9})
    assert len(actions(report, "accelerate")) == 1


def test_select_alternate_idle_station_for_chip_and_retain_training_priority():
    settings = single.CFG | MULTI | special.FACTORY
    p = resources.account(**settings).autopilot.daily
    supply = resources.supply(resources.step({"3223": 1}), **settings)
    supply["income"] = {"rooms": [room(GOLD, 1), room(RECORD, 2, queued=1, remaining=600)]}
    counts = dict.fromkeys(supply["names"], 0) | {"芯片助剂": 1, "近卫芯片组": 2}
    report = growth_calendar.allocate(p, supply, [], counts, NOW, ())
    job = growth_special.next_job(p, supply, report, counts, special.ZERO)
    assert growth_priority.pick(report, job, p) == growth_special.STEP
    assert job["station"] == report["factory_station"] == 1
    assert actions(report, "switch")[0]["product"] == "近卫双芯片"
    assert not actions(report, "produce")
    counts["芯片助剂"] = 0
    empty = growth_calendar.allocate(p, supply, [], counts, NOW, ())
    assert not actions(empty, "switch")
    assert "factory_station" not in empty


@pytest.mark.parametrize("priority,spare,chip,records", [
    (1, False, None, [1]),
    (1, True, 2, [1]),
    (3, False, 1, []),
])
def test_chip_reservation_respects_earlier_demand(priority, spare, chip, records):
    settings = single.CFG | MULTI | special.FACTORY | {"growth_station": 1}
    p = resources.account(**settings).autopilot.daily
    supply = resources.supply(resources.step({"exp": 1000}, priority),
                              resources.step({"3223": 1}, 2), **settings)
    supply["income"] = {"rooms": [room(RECORD, 1)] + ([room(GOLD, 2)] if spare else [])}
    counts = dict.fromkeys(supply["names"], 0) | {"芯片助剂": 1, "近卫芯片组": 2}
    report = growth_calendar.allocate(p, supply, [resources.LS], counts, NOW, ())
    assert report["factory_station"] == chip
    assert [r["station"] for r in actions(report, "produce")] == records
    assert [r["station"] for r in actions(report, "switch")] == ([chip] if chip else [])


@pytest.mark.parametrize("invalid", [
    {"growth_income": False}, {"growth_multi": 1}, {"growth_factories": []}, {"growth_factories": [True]},
    {"growth_factories": [1, 1]}, {"growth_trades": []}, {"growth_trades": [10]}, {"growth_trades": [1, 1]},
    {"growth_products": [GOLD, GOLD]}, {"growth_products": ["源石碎片"]},
    {"growth_products": ["近卫双芯片"]}, {"growth_factories": [1], **special.FACTORY},
])
def test_authorization_is_explicit_and_bounded(invalid):
    with pytest.raises(ValidationError):
        resources.account(**(single.CFG | MULTI | invalid))
    assert not resources.account(**single.CFG).autopilot.daily.growth_multi
