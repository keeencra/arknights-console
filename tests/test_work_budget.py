"""Timed work shares the rolling material plan but never creates a device grant."""

import json
import sqlite3
from datetime import timedelta

import pytest
import test_deadline_schedule as daily
import test_growth_resources as res
import test_growth_special as special

from core.automation import growth_schedule, training_supply, work_history
from core.planners.daily_budget import local
from core.planners.drop_cost import Route
from core.services.growth_budget import _schedule_lines

NOW = daily.NOW
CHIP = "近卫双芯片"
ROOM = {"at": NOW, "state": "idle", "free_at": None}
CFG = daily.CFG | special.FACTORY | {"training_limit": 8}


def training(seconds, priority=1):
    return {"kind": "training", "operator": "示例干员", "step": f"技能 {priority} · 专精 1",
            "priority": priority, "seconds": seconds}


def simulate(orders, items, *, rooms=None, counts=None, factory=None, missions=None, today=None, opts=None,
             available=0, current=NOW, staff=None, crews=None, changed=()):
    config = CFG | (opts or {})
    p = res.account(**config).autopilot.daily
    supply = res.supply(*(res.step(cost, rank, kind) for rank, kind, _, cost in orders), **config)
    if staff:
        supply["staff"] = staff
    for index, (_, _, minutes, _) in enumerate(orders):
        supply["orders"][index]["deadline"] = daily.stamp(minutes)[:16]
    supply["work_items"] = [{**item, "deadline": next(o["deadline"] for o in supply["orders"]
                             if o["priority"] == item["priority"])} for item in items]
    stock = dict.fromkeys(supply["names"], 0) | (counts or {})
    stage, rates = daily.ROCK
    report = training_supply.allocate(supply, [stage], stock)
    history = {"rooms": rooms or {}, "factory": factory or {}, "mission": missions or {}}
    history.update(crew=crews or {}, shifted=changed)
    energy = {"available": available, "capacity": 135, "medicines": [], "work": history}
    usage = {"runs": 4, "doses": 1, "event": 0, **(today or {})}
    return growth_schedule.schedule(p, supply, report, current, energy, usage,
                                    [Route(stage, rates, {"固源岩": 500})], {}, (), ())


def test_mastery_moves_runs_to_previous_game_day_and_does_not_consume_real_stock():
    orders = [(1, "training", 550, {"30012": 2})]
    immediate = simulate(orders, [], available=1)
    assert [d["runs"] for d in immediate["days"]] == [0, 2]
    plan = simulate(orders, [training(8 * 3600)], rooms={"training": ROOM}, available=1)
    assert [d["runs"] for d in plan["days"]] == [2, 0]
    assert plan["work"]["latest_supply"] == daily.stamp(70)
    assert plan["work"]["finish"] == daily.stamp(550)
    assert plan["work"]["tasks"][0]["seconds"] == 28800
    assert plan["status"] == "planned" and plan["expected_sanity"] == 12
    assert "训练" in "".join(plan["days"][0]["actions"])
    assert not growth_schedule.defer(None, plan)


def test_training_queue_keeps_priority_and_reserves_time_for_both_deadlines():
    orders = [(1, "training", 1000, {"30012": 1}), (2, "training", 600, {"30012": 1})]
    plan = simulate(orders, [training(4 * 3600), training(5 * 3600, 2)], available=10, rooms={"training": ROOM})
    a, b = plan["work"]["tasks"]
    assert a["priority"] == 1 and a["start"] == daily.stamp(60)
    assert a["finish"] == b["start"] == daily.stamp(300)
    assert b["finish"] == daily.stamp(600)
    assert plan["work"]["latest_supply"] == daily.stamp(60)
    assert plan["days"][0]["runs"] == 1


def test_immediate_start_cannot_be_funded_by_runs_after_training_has_started():
    orders = [(1, "training", 480, {"30012": 2})]
    plan = simulate(orders, [training(8 * 3600)], rooms={"training": ROOM})
    assert plan["status"] == "risk" and plan["expected_sanity"] == 12
    assert plan["work"]["latest_supply"] == daily.stamp(0)
    assert not any(day["runs"] for day in plan["days"])
    stocked = simulate(orders, [training(8 * 3600)], counts={"固源岩": 2}, rooms={"training": ROOM})
    assert stocked["status"] == "planned"


def test_training_due_at_reset_keeps_both_steps_in_the_closing_game_day():
    orders = [(1, "training", 120, {"30012": 2})]
    args = {"counts": {"固源岩": 2}, "rooms": {"training": ROOM}}
    plan = simulate(orders, [training(3600)], **args)
    assert plan["status"] == "planned"
    day, = plan["days"]
    assert plan["work"]["finish"] == daily.stamp(110)
    assert any("03:50 复核" in a for a in day["actions"])
    limited = simulate(orders, [training(3600)], today={"training": 7}, **args)
    assert limited["status"] == "risk"


def test_higher_priority_keeps_todays_last_two_training_steps_and_exports_times():
    orders = [(1, "training", 90, {"30012": 1}), (2, "training", 100, {"30012": 1})]
    plan = simulate(orders, [training(900), training(900, 2)], counts={"固源岩": 2},
                    rooms={"training": ROOM}, today={"training": 6})
    a, b = plan["work"]["tasks"]
    assert a["start"] == daily.stamp(75) and a["status"] == "planned"
    assert b["start"] is None and plan["status"] == b["status"] == "risk"
    text = "\n".join(_schedule_lines(plan))
    assert "训练室 · 空闲" in text and "最迟开始 2026-11-02 03:15:00" in text and "15 分" in text


def test_work_does_not_assume_a_finished_chip_or_free_slot_before_the_deadline():
    orders = [(1, "training", 240, {"3223": 1})]
    room = ROOM | {"state": "busy", "free_at": local(daily.stamp(270))}
    plan = simulate(orders, [], counts={"近卫芯片组": 2, "芯片助剂": 1},
                    rooms={"factory": room}, factory={CHIP: (16, 1)})
    assert plan["status"] == "risk" and plan["work"]["finish"] is None
    assert all("最迟" not in "".join(day["actions"]) for day in plan["days"])
    task, = plan["work"]["tasks"]
    assert task["start"] is None and task["status"] == "risk"


def test_occupied_training_room_cannot_be_treated_as_a_free_facility():
    orders = [(1, "training", 550, {"30012": 1})]
    busy = ROOM | {"state": "busy", "free_at": local(daily.stamp(75))}
    plan = simulate(orders, [training(8 * 3600)], rooms={"training": busy})
    assert plan["status"] == "risk" and plan["work"]["rooms"][0]["state"] == "busy"
    assert plan["work"]["tasks"][0]["start"] is None and plan["work"]["finish"] is None
    assert simulate(orders, [training(8 * 3600)])["status"] == "unknown"
    assert simulate(orders, [training(12 * 3600)], rooms={"training": ROOM})["status"] == "risk"


def test_already_funded_training_still_requires_two_steps_and_may_need_reset():
    orders = [(1, "training", 60, {"30012": 1})]
    ready = {"固源岩": 1}
    plan = simulate(orders, [training(600)], counts=ready, rooms={"training": ROOM})
    assert plan["status"] == "planned" and plan["expected_sanity"] == 0
    limited = simulate(orders, [training(600)], counts=ready, rooms={"training": ROOM}, today={"training": 7})
    assert limited["status"] == "risk"
    assert simulate(orders, [], counts=ready)["status"] == "ready"


def test_factory_uses_measured_seconds_daily_allowance_and_only_the_missing_chip():
    orders = [(1, "training", 250, {"3223": 3})]
    opts = {"growth_factory_limit": 1}
    stock = {CHIP: 1, "近卫芯片组": 4, "芯片助剂": 2}
    plan = simulate(orders, [], counts=stock, rooms={"factory": ROOM}, factory={CHIP: (9, 3)}, opts=opts)
    task, = plan["work"]["tasks"]
    assert task["count"] == 2 and task["seconds"] == 18
    assert task["name"] == CHIP and "3 次" in task["source"]
    assert plan["status"] == "planned" and task["finish"] == daily.stamp(250)
    assert all("制造 近卫双芯片 × 1" in "".join(day["actions"]) for day in plan["days"])
    limited = simulate(orders, [], counts=stock, rooms={"factory": ROOM}, factory={CHIP: (9, 3)},
                       opts=opts, today={"factory": 1})
    assert limited["status"] == "risk"
    unknown = simulate(orders, [], counts=stock, rooms={"factory": ROOM})
    assert unknown["status"] == "unknown" and unknown["work"]["tasks"][0]["seconds"] is None
    assert "work" not in simulate(orders, [], counts=stock | {CHIP: 3})


def test_mission_remaining_progress_sanity_and_separate_quotas():
    key = ("example", 1, "2-2", 12)
    mission = {"priority": 1, "operator": "示例干员", "kind": "modules", "step": "X · 模组任务 1",
               "mission": list(key), "progress": [2, 6]}
    orders = [(1, "modules", 240, {"30012": 1})]
    plan = simulate(orders, [mission], missions={key: (180, 2, 3)}, available=30, opts={"module_mission_runs": 1},
                    today={"runs": 1})
    task, = plan["work"]["tasks"]
    assert task["count"] == 2 and task["seconds"] == 360 and "2/6" in task["source"]
    assert plan["expected_sanity"] == 30 and [d["spent"] for d in plan["days"]] == [18, 12]
    assert plan["status"] == "planned"
    stale = simulate(orders, [mission], missions={key[:3] + (13,): (180, 2, 3)})
    assert stale["status"] == "unknown" and stale["expected_sanity"] is None


@pytest.fixture
def db():
    with sqlite3.connect(":memory:") as conn:
        conn.execute("""CREATE TABLE actions(owner, step, target, outcome, created_at, resolved_at, facts, evidence)""")
        yield conn


def test_only_recent_unambiguous_room_observations_for_this_account_and_station(db):
    p = res.account(**CFG).autopilot.daily
    work_history.observe(db, "A", NOW, "training", 0, "idle")
    work_history.observe(db, "A", NOW, "factory", 1, "busy", 1200)
    work_history.observe(db, "B", NOW, "factory", 2, "busy", 600)
    assert list(work_history.read(db, "A", NOW, p)["rooms"]) == ["training"]
    assert not work_history.read(db, "A", NOW + timedelta(minutes=16), p)["rooms"]
    assert not work_history.read(db, "A", NOW - timedelta(seconds=1), p)["rooms"]
    assert not work_history.read(db, "B", NOW + timedelta(seconds=600), p)["rooms"]
    work_history.observe(db, "A", NOW, "factory", 2, "busy", 2400)
    rooms = work_history.read(db, "A", NOW, p)["rooms"]
    assert rooms["factory"]["free_at"] == NOW + timedelta(minutes=40)
    db.execute("INSERT INTO actions(owner,outcome) VALUES('A','pending')")
    assert not work_history.read(db, "A", NOW, p)["rooms"]
    with pytest.raises(ValueError):
        work_history.observe(db, "A", NOW, "training", 0, "busy", True)


def test_history_uses_only_settled_factory_outputs_for_exact_role_and_station(db):
    p = res.account(**CFG).autopilot.daily
    job = {"name": CHIP, "kind": "factory", "product_before": 0, "station": 2,
           "parts": {"近卫芯片组": 2, "芯片助剂": 1}, "stock": {"近卫芯片组": 4, "芯片助剂": 3}}
    evidence = {"kind": "factory", "name": CHIP, "product_after": 1, "station": 2, "stock": {"近卫芯片组": 2, "芯片助剂": 2},
                "quantity": 1, "cost": 0, "home": True}
    for seconds, role, outcome, output in [
        (12, "A", "verified", 1), (8, "A", "verified", 1), (3, "B", "verified", 1),
        (1, "A", "manual_applied", 1), (2, "A", "verified", 0), (True, "A", "verified", 1),
    ]:
        facts = {"job": job, "quantity": 1, "cost": 0}
        receipt = evidence | {"production_seconds": seconds, "product_after": output}
        db.execute("INSERT INTO actions VALUES(?,?,?,?,?,?,?,?)",
                   (role, "growth_special", CHIP, outcome, daily.stamp(-1), daily.stamp(0),
                    json.dumps(facts), json.dumps(receipt)))
    assert work_history.read(db, "A", NOW, p)["factory"] == {CHIP: (10, 2)}
    assert work_history.read(db, "B", NOW, p)["factory"] == {CHIP: (3, 1)}
    assert not work_history.read(db, "A", NOW, p.model_copy(update={"growth_station": 3}))["factory"]
