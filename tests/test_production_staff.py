"""Parallel production assignments, exact role binding and inverse changes, all synthetic."""

from copy import deepcopy
from unittest.mock import Mock

import pytest
import test_base_income as observations
import test_staff_live as picker

from core.automation import (
    base_policy,
    growth_staffing,
    production_journal,
    production_staff,
    staff_live,
)
from core.automation.safety import SafetyViolationError
from core.automation.session import ActionBlocked
from core.planners import production_staff as rota
from core.planners.riic_adjust import _layout
from core.services import base_income, growth_staff, skland


def multi(account):
    account.autopilot.daily = account.autopilot.daily.model_copy(
        update={
            "growth_multi": True,
            "growth_income": True,
            "growth_staff": True,
            "base_shift": True,
            "growth_factories": [1, 2],
            "growth_trades": [1],
            "deliver_orders": True,
            "growth_products": ["赤金", "中级作战记录"],
            "full_rotation": True,
            "growth_factory": True,
            "growth_sanity": True,
            "growth_auto_train": True,
        }
    )
    return account.autopilot.daily


@pytest.fixture
def rooms():
    s = picker.Live()
    p = multi(s.account)
    people, seats = {}, {}

    def seat(room, formula, *crew):
        seats[room] = {
            "formula": formula,
            "limit": 5 if room.startswith("宿舍") else 2,
            "slot": room,
            "staff": [name for name, *_ in crew],
        }
        for name, mood, *skills in crew:
            people[name] = {
                "room": room,
                "name": name,
                "tired": False,
                "mood": mood,
                "duty": "",
                "skills": skills,
            }

    def bonus(kind, n):
        return {
            "room": "trading" if kind == "trade" else "manufacture",
            "products": [] if kind == "trade" else [kind],
            "fixed": n,
            "name": kind,
            "id": kind + str(n),
            "status": "生效",
        }

    seat("制造站1", "赤金", ("原甲", 17, bonus("F_GOLD", 15)))
    seat("制造站2", "中级作战记录", ("原乙", 2))
    seat("贸易站1", "龙门商法", ("原丙", 16))
    seat(
        "宿舍1",
        "",
        ("金", 24, bonus("F_GOLD", 30)),
        ("书", 24, bonus("F_EXP", 35)),
        ("休息", 23, bonus("F_GOLD", 45)),
    )
    seat("宿舍2", "", ("商", 24, bonus("trade", 30)))
    seat("控制中枢", "", ("忙", 24, bonus("F_GOLD", 60)))
    jobs = [
        {"room": room, "product": seats[room]["formula"]}
        for room in ("制造站1", "制造站2", "贸易站1")
    ]
    supply = {"revision": "test", "staff": {"people": people, "rooms": seats}}
    return s, p, jobs, supply


def test_parallel_assignments_preserve_observed_efficiency_and_crew(rooms):
    _, p, jobs, supply = rooms
    original = deepcopy(supply)
    plan = rota.plan(p, supply, jobs)
    assert [r["name"] for r in plan["requests"]] == ["金", "书", "原乙", "商"]
    assert [r["bonus"] for r in plan["rooms"]] == [15, 0, 0]
    assert [r["next_bonus"] for r in plan["rooms"]] == [30, 35, 30]
    assert plan["requests"][2]["kind"] == "dorm"
    assert rota.efficiency(p, supply, "制造站1", "赤金") == 15
    assert rota.efficiency(p, supply, "制造站1", "中级作战记录") == 0
    assert rota.efficiency(p, supply, "制造站1", "近卫双芯片") == 0
    assert supply == original


def test_trade_skills_are_bound_to_active_elite_not_all_catalog_steps():
    raw = {"name": "能天使", "id": "char_103_angel", "elite": 2, "level": 1}
    people = growth_staff._people({"chars": [raw], "tired": []}, {"own_opers": [raw]})
    op = people["能天使"]
    op["mood"] = 24
    assert rota._bonus(op, "龙门商法") == (35, "物流专家")
    assert rota._bonus(op, "赤金") == (0, "")
    op["tired"] = True
    assert rota._bonus(op, "龙门商法") == (0, "")


def test_only_current_product_time_can_increase_mood_requirement(rooms):
    _, p, jobs, supply = rooms
    line = {**jobs[0], "seconds_per_unit": 3600}
    supply["income"] = {"rooms": [line]}
    job = {**jobs[0], "kind": "produce", "quantity": 20}
    assert rota.plan(p, supply, [job])["requests"][0]["min_morale"] == 20
    line["product"] = "中级作战记录"
    assert rota.plan(p, supply, [job])["requests"][0]["min_morale"] == 10


def test_stale_vacancy_blocks_the_entire_production_change(monkeypatch):
    s = picker.Live()
    multi(s.account)
    b, rows, moods = picker.shift(monkeypatch, s)
    room, incoming, tired = "制造站1", picker.WORK["name"], picker.REST["name"]
    b.requests[room] = rota.request(room, "中级作战记录", [tired], incoming, tired)
    b.field["宿舍1"] = [f"休息{i}" for i in range(5)]
    with pytest.raises(ActionBlocked, match="休息位"):
        b.staff_room("detail", room, rows[room], [{"name": tired, "mood": moods[tired]}], b.roster)
    assert not s.claims


def test_earlier_line_keeps_scarce_worker_and_no_double_booking(rooms):
    _, p, jobs, supply = rooms
    jobs[0]["product"] = "中级作战记录"
    jobs[1]["product"] = "中级作战记录"
    jobs[0]["seconds"] = 11 * 3600
    plan = rota.plan(p, supply, [jobs[0], *jobs])
    assert len(plan["rooms"]) == 3
    assert plan["requests"][0]["name"] == "书" and plan["requests"][0]["min_morale"] == 11
    assert [r["name"] for r in plan["requests"]].count("书") == 1
    assert all(r["name"] != "休息" for r in plan["requests"])


def test_stations_and_operators_under_other_authority_are_protected(rooms):
    _, p, jobs, supply = rooms
    p.growth_trades = []
    supply["work_items"] = [{"kind": "training", "operator": "金"}]
    assert not rota.plan(p, supply, jobs, changed=["制造站2"])["requests"]
    record = {"制造站1": {"before": ["原前"], "after": ["原甲"]}, "制造站2": {"current": "赤金"}}
    output = rota.plan(p, supply, jobs, originals=record)
    assert [r["name"] for r in output["requests"]] == ["书", "原乙"]
    p.growth_staff = False
    assert not rota.plan(p, supply, jobs)["requests"]
    p.growth_staff = True
    supply["staff"]["people"]["原乙"]["mood"] = None
    assert not rota.plan(p, supply, jobs)["requests"]


def test_unselected_trade_room_never_triggers_an_observation(rooms, monkeypatch):
    s, p, jobs, _ = rooms
    p.growth_trades = []
    refresh = Mock()
    monkeypatch.setattr(staff_live, "refresh", refresh)
    assert not production_staff.prepare(s, {}, [jobs[-1]], s.usage, {})
    refresh.assert_not_called()


def test_active_shift_and_recovery_share_one_exact_action_contract(rooms, monkeypatch):
    s, _, jobs, supply = rooms
    moved = []
    monkeypatch.setattr(growth_staffing.growth_supply, "revision", lambda *_: "test")

    def apply(session, requests):
        assert session is s and len(requests) == 1
        move = requests[0]
        facts = {"staff": move, "templates": "fixture"}
        growth_staffing.authorize(s.account, None, facts)
        with pytest.raises(SafetyViolationError):
            growth_staffing.authorize(s.account, None, {**facts, "staff": {**move, "name": "其他"}})
        moved.append(move)
        return True

    monkeypatch.setattr(staff_live, "apply", apply)
    assert production_staff.prepare(s, supply, jobs, s.usage, {})
    (first,) = moved
    assert first["before"] == ["原甲"] and first["after"] == ["金"] and not first["restoring"]
    original = {"制造站1": first}
    staff = supply["staff"]
    staff["people"]["原甲"].update(room="宿舍1", mood=23)
    staff["rooms"]["制造站1"].update(staff=["金"], formula="近卫双芯片")
    monkeypatch.setattr(staff_live, "refresh", Mock())
    monkeypatch.setattr(growth_staff, "snapshot", lambda *_: staff)
    s.usage["base"]["rooms"].append("制造站1")
    assert production_staff.restore(s, supply, s.usage, original) == (False, [])
    staff["people"]["原甲"]["mood"] = 24
    assert production_staff.restore(s, supply, s.usage, original) == (True, ["制造站1"])
    inverse = moved[-1]
    assert inverse["before"] == first["after"] and inverse["after"] == first["before"]
    assert inverse["restoring"] and inverse["product"] == "近卫双芯片"
    staff["rooms"]["制造站1"]["staff"] = ["人工调整"]
    with pytest.raises(SafetyViolationError, match="当前班组"):
        production_staff.restore(s, supply, s.usage, original)
    assert len(moved) == 2


@pytest.mark.parametrize("failure", ["none", "room", "old", "same_period", "unselected"])
def test_real_picker_state_machine_for_same_shift_restoration(monkeypatch, failure):
    s = picker.Live()
    p = multi(s.account)
    p.full_rotation = False
    s.step, s.daily_digest, s.base_period = "base_shift", "fixture", base_policy.period()
    b, rows, moods = picker.shift(monkeypatch, s)
    label, old, name = "制造站1", picker.REST["name"], picker.WORK["name"]
    moods[old] = 19
    row = rota.request(label, "中级作战记录", [old], name, old, restoring=True)
    b.requests = {label: row}
    s.usage["base"]["rooms"].append(label)
    if failure == "room":
        row["before"] = ["其他人"]
    if failure == "old":
        row["replace"] = "其他人"
    if failure == "same_period":
        row["restoring"] = False
    if failure == "unselected":
        p.growth_factories = [2]

    def move():
        return b.staff_room("detail", label, rows[label], [{"name": old, "mood": 19}], b.roster)

    if failure == "none":
        move()
        assert b.field[label] == [name] and s.verified_count == 1 and not s.pending
    else:
        with pytest.raises((ActionBlocked, SafetyViolationError)):
            move()
        assert not s.claims


def test_changed_formula_is_a_hint_not_new_stock_or_an_independent_grant(tmp_path, monkeypatch):
    account, _, project = observations.base.__wrapped__(monkeypatch)
    p = multi(account)
    snap = project()
    old = deepcopy(snap)
    db = object()
    receipts = Mock(return_value={1: "近卫双芯片"})
    monkeypatch.setattr(production_journal, "recipes", receipts)
    assert base_income.slots(account, tmp_path)["制造站1"] == "slot_31"
    receipts.assert_not_called()
    scoped = base_income.current_layout(account, tmp_path, snap, db=db)
    receipts.assert_called_once_with(account, tmp_path, db=db)
    room = next(r for r in scoped["rooms"] if r["slot"] == "slot_31")
    assert room["product"] == skland.PRODUCTS["3223"] == "近卫双芯片"
    assert room["stock"] is None and "production" not in room and scoped["riic_ts"] is None
    assert _layout(scoped)[0]["manufacture"][0]["product"] == "F_ASC"
    assert snap == old
    scoped.pop("_chip_slots")
    with pytest.raises(ValueError, match="配方"):
        _layout(scoped)
    p.growth_factories = [2]
    assert not base_income.layout(account, tmp_path)
