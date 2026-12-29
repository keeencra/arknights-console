"""Pure deadline forecasts use synthetic dated orders, yields and energy only."""

from datetime import timedelta
from types import SimpleNamespace

import test_growth_resources as res
import test_penguin_plan as example

from core.automation import growth_medicine, growth_schedule, training_supply
from core.planners.daily_budget import local, reset
from core.planners.drop_cost import Route

NOW = local("2026-11-02T02:00")
ROCK = example.stage("1-7", 6, 固源岩=1)
CFG = example.CFG | {"material_runs": 4, "sanity_runs": 4, "growth_days": 4, "expiring_medicine": True}


def stamp(minutes):
    return (NOW + timedelta(minutes=minutes)).isoformat()


def bottle(minutes=30, gain=10, count=1, start=0):
    return {"expires": stamp(minutes), "usable_from": stamp(start), "count": count, "gain": gain}


def forecast(orders, stages=(ROCK,), *, available=0, capacity=135, medicines=(), counts=None,
             opts=None, today=None, offers=None, events=(), closed=(), notices=()):
    settings = CFG | (opts or {})
    p = res.account(**settings).autopilot.daily
    supply = res.supply(*(res.step(cost, priority) for priority, _, cost in orders), **settings)
    for i, (_, minutes, _) in enumerate(orders):
        if minutes is not None:
            supply["orders"][i]["deadline"] = stamp(minutes)[:16]
    held = dict.fromkeys(supply["names"], 0)
    held.update(counts or {})
    routes = [Route(opt, rates, dict.fromkeys(rates, 500)) for opt, rates in stages]
    report = training_supply.allocate(supply, [r.stage for r in routes], held, offers=offers)
    report["activity"] = {"events": events}
    limits = {"runs": 4, "doses": 1, "craft": 0, "fees": 0, "event": 0, "factory": 0, "red": 0}
    return growth_schedule.schedule(
        p, supply, report, NOW, {"available": available, "capacity": capacity, "medicines": medicines},
        limits | (today or {}), routes, offers or {}, closed, notices,
    )


def rock(n=1, minutes=36, **kwargs):
    return forecast([(1, minutes, {"30012": n})], **kwargs)


def test_daily_recovery_rounds_down_reserves_and_does_not_invent_a_cap():
    due = rock(medicines=[bottle()])
    assert due["status"] == "planned" and due["shortfall"] == 0
    assert due["days"][0]["natural"] == due["expected_sanity"] == 6
    assert growth_schedule.natural_only(due)
    early = rock(minutes=35, opts={"sanity_reserve": 2}, available=2)
    assert early["shortfall"] == 1 and early["status"] == "risk"
    for plan in [rock(available=None), rock(capacity=None)]:
        assert plan["status"] == "unknown" and plan["shortfall"] is None
        assert plan["days"][0]["natural"] is None
        assert not growth_schedule.natural_only(plan)


def test_earliest_expiry_authorized_only_and_daily_bottle_limit():
    meds = [bottle(-1), bottle(60, 20), bottle(10, 7), bottle(100, 30, start=65)]
    plan = rock(minutes=10, medicines=meds)
    assert plan["days"][0]["medicine"] == 7 and not plan["shortfall"]
    assert not growth_schedule.natural_only(plan)
    for kwargs in [{"today": {"doses": 0}}, {"opts": {"expiring_medicine": False}}, {"capacity": 6}]:
        assert rock(minutes=10, medicines=meds, **kwargs)["shortfall"] == 5
    assert rock(minutes=10, medicines=[meds[0], meds[-1]])["shortfall"] == 5
    assert rock(minutes=1, medicines=[bottle(gain=3, count=2)], today={"doses": 2})["shortfall"] == 0


def test_later_recovery_cannot_cover_an_earlier_deadline_after_the_bottle_expires():
    orders = [(1, 36, {"30012": 2}), (2, 180, {"30012": 1})]
    plan = forecast(orders, medicines=[bottle(minutes=4, gain=7)])
    assert plan["shortfall"] == 0 and plan["status"] == "planned"
    assert [d["medicine"] for d in plan["days"]] == [7, 0]
    assert forecast(orders)["shortfall"] == 6


def test_defer_only_inside_grant_and_pull_forward_to_avoid_spill():
    due = rock(2, 180)
    assert [d["runs"] for d in due["days"]] == [0, 2]
    s = SimpleNamespace(growth_until=reset(NOW).isoformat())
    assert not growth_schedule.defer(s, due)
    s.growth_until = stamp(300)
    assert growth_schedule.defer(s, due) and s.growth_wait["next_at"] == reset(NOW).isoformat()
    full = rock(2, 180, available=135)
    assert [d["runs"] for d in full["days"]] == [2, 0]
    assert full["days"][0]["natural"] == 12
    assert not growth_schedule.defer(s, full)
    quota = rock(5, 180, today={"runs": 1})
    assert [d["runs"] for d in quota["days"]] == [1, 4]
    missed = rock(6, 180, today={"runs": 1})
    assert missed["status"] == "risk" and missed["shortfall"] is None


def test_reserve_each_item_once_and_share_only_surplus():
    stages = [example.stage("1-8", 8, 固源岩=2, 糖=1)]
    orders = [(1, 60, {"30012": 2}), (2, 180, {"30012": 1, "30022": 1})]
    plan = forecast(orders, stages, counts={"固源岩": 1})
    assert plan["expected_sanity"] == 8 and [r["runs"] for r in plan["days"]] == [1, 0]
    assert rock(1, 60, counts={"固源岩": 1})["status"] == "ready"
    assert rock(minutes=-1)["status"] == "overdue"
    assert rock(stages=())["expected_sanity"] is None
    assert len(rock(minutes=200000)["days"]) == 90


def test_prioritize_undated_p1_before_earlier_p2():
    orders = [(1, None, {"30012": 1}), (2, 30, {"30022": 1})]
    plan = forecast(orders, [ROCK, example.stage("1-8", 8, 糖=1)], today={"runs": 1})
    assert plan["days"][0]["stages"] == [{"stage": "1-7", "cost": 6, "runs": 1}]
    assert plan["status"] == "risk"


def test_opening_cutoff_and_observed_closure():
    # Sunday until 04:00, closed PR-D all Monday except a short notice window.
    changes = [{"scope": "chips", "start": stamp(125)[:16], "end": stamp(160)[:16]}]
    opts = {"growth_auto_open": True}
    kwargs = {"stages": [example.stage("PR-D-1", 18, 固源岩=1)], "opts": opts, "closed": ("PR-D",)}
    assert rock(minutes=210, **kwargs)["status"] == "risk"
    assert rock(minutes=210, notices=changes, **kwargs)["status"] == "planned"
    assert rock(minutes=210, notices=changes, capacity=15, **kwargs)["status"] == "risk"


def test_before_four_am_uses_sunday_openings_and_not_monday():
    for stage in ["CE-6", "PR-D-1"]:
        plan = rock(minutes=90, stages=[example.stage(stage, 10, 固源岩=1)])
        assert plan["status"] == "planned" and plan["expected_sanity"] == 10
    closed = rock(minutes=90, stages=[example.stage("PR-B-1", 10, 固源岩=1)])
    assert closed["status"] == "risk" and closed["days"][0]["runs"] == 0


def test_fully_stocked_overdue_goal_never_costs_a_bottle_or_pulls_a_later_run_forward():
    for ready, missing in [(1, 2), (2, 1)]:
        orders = sorted([(ready, -1, {"30022": 1}), (missing, 180, {"30012": 2})])
        plan = forecast(orders, counts={"糖": 1}, medicines=[bottle()])
        assert plan["status"] == "planned" and plan["priority"] == missing
        assert plan["deadline"] == stamp(180)
        assert [d["runs"] for d in plan["days"]] == [0, 2]
        assert not any(d["medicine"] for d in plan["days"])


def test_natural_only_preserves_wake_without_opening_medicine_dialog(monkeypatch):
    monkeypatch.setattr(growth_medicine, "game_date", lambda: "fixture")
    monkeypatch.setattr(growth_medicine.rotation, "utc_now", lambda: NOW)
    wake = {"next_at": stamp(36)}
    s = SimpleNamespace(account=res.account(**CFG), growth_dose={"source": "material_farm"},
                        growth_forecast=rock(), growth_wait=wake, finish_requested=lambda: False,
                        module_failure=False, pending=False)
    actual, message = growth_medicine.try_one(s, "fixture", None)
    assert actual is None and "自然恢复" in message and s.growth_wait == wake and s.growth_dose is None


def test_daily_workshop_quotas_and_materials_ready_are_not_farming_jobs():
    orders = [(1, 180, {"30013": 2})]
    opts = {"growth_expand": True, "material_craft": True, "craft_limit": 1}
    counts = {"固源岩": 10, "龙门币": 600}
    plan = forecast(orders, counts=counts, opts=opts)
    assert plan["status"] == "planned" and plan["expected_sanity"] == 0
    assert all("合成 固源岩组 × 1" in d["actions"] for d in plan["days"])
    plan = forecast(orders, counts=counts, opts=opts, today={"fees": 900})
    assert plan["status"] == "risk"


def test_event_whole_pack_offsets_one_farm_only_before_shop_close():
    stages = [example.stage("AA-2", 12, event=True, 固源岩=1), example.stage("1-8", 8, 糖=1)]
    event = {"id": "100", "stages": [{"stage": "AA-2", "start": stamp(-20), "end": stamp(75)}]}
    offer = example.offer("糖", price=6, stock=1)
    offer["activity"]["shop_end"] = stamp(90)
    orders = [(1, 200, {"30012": 1, "30022": 2})]
    plan = forecast(orders, stages, offers={"糖": offer}, events=[event], available=20)
    assert plan["expected_sanity"] == 20
    assert plan["days"][0]["stages"] == [{"stage": "AA-2", "cost": 12, "runs": 1}]
    assert "换 糖 × 1" in "".join(plan["days"][0]["actions"])
    for extra in ({"opts": {"growth_event_reserve": 10}}, {"today": {"event": 80}}):
        full = forecast(orders, stages, offers={"糖": offer}, events=[event], available=20, **extra)
        assert full["expected_sanity"] == 28
    offer["activity"]["shop_end"] = stamp(-1)
    closed = forecast(orders, stages, offers={"糖": offer}, events=[event], available=20)
    assert closed["expected_sanity"] == 28
    assert "换 糖" not in "".join(closed["days"][0]["actions"])


def test_no_use_of_stale_event_route_after_close_or_when_recovery_is_too_late():
    fast = example.stage("AA-2", 5, event=True, 固源岩=1)
    event = {"id": "100", "stages": [{"stage": "AA-2", "start": stamp(-60), "end": stamp(9)}]}
    plan = rock(stages=[fast, ROCK], events=[event])
    assert plan["expected_sanity"] == 6
    p = res.account(**(CFG | {"expiring_medicine": False})).autopilot.daily
    event["stages"][0]["end"] = stamp(39)
    assert growth_schedule.reachable([fast[0]], {"events": [event]}, NOW, {"available": 0, "capacity": 100}, p) == []


def test_only_funded_event_runs_before_closing_then_switch_to_regular_stage():
    fast = example.stage("AA-2", 6, event=True, 固源岩=1)
    normal = example.stage("1-8", 8, 固源岩=1)
    event = {"id": "100", "stages": [{"stage": "AA-2", "start": stamp(-60), "end": stamp(40)}]}
    plan = rock(2, 100, stages=[fast, normal], events=[event], available=6)
    assert plan["expected_sanity"] == 14 and plan["status"] == "planned"
    assert [(s["stage"], s["runs"]) for s in plan["days"][0]["stages"]] == [("AA-2", 1), ("1-8", 1)]
