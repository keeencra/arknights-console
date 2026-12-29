"""One verified release and bed per rest, with no payment on a predicted wake."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import Mock

import pytest
import test_workshop_budget as budget
import test_workshop_staff as seat

from core.automation import rotation, staff_live, workshop_cycle, workshop_journal, workshop_staff
from core.automation.safety import SafetyViolationError
from core.automation.session import ActionBlocked
from core.planners.daily_budget import local
from core.services import growth_staff

ACTOR, ROOM, BED = "九色鹿", "加工站", "宿舍1"
NOW = budget.NOW
DEADLINE = (NOW + timedelta(hours=12)).isoformat()


def assignment(mood, room=ROOM):
    people = {ACTOR: budget.operator(ACTOR, mood, room)}
    return {"people": people, "rooms": {BED: {"staff": [ACTOR] if room == BED else [], "limit": 5}}}


def report(action="rest", required=8, name="糖聚块", counter="因果"):
    row = {"name": name, "ready": False, "worker": "", "deadline": DEADLINE}
    plan = {"worker": ACTOR, "action": action, "target": name, "counter": counter, "room": BED,
            "required": required, "next_at": (NOW + timedelta(hours=10)).isoformat()}
    return {"next_craft": {"name": name}, "workshop": {"jobs": [row], "relay": plan}}


@pytest.fixture
def scenario(monkeypatch):
    s = seat.session()
    s.account.autopilot.daily = s.account.autopilot.daily.model_copy(update={
        "growth_karma": True, "growth_karma_shifts": True,
    })
    supply = {"revision": "fixture", "workshop_seat": {"name": ACTOR, "mood": 4},
              "workshop": {"beds": {}, "restore": None}, "staff": assignment(4)}
    monkeypatch.setattr(rotation, "utc_now", lambda: NOW)
    monkeypatch.setattr(staff_live, "refresh", Mock())
    monkeypatch.setattr(growth_staff, "snapshot", lambda *_: deepcopy(supply["staff"]))
    return s, supply


def prepare(s, supply, record, progress=None):
    with (workshop_journal.observed(s.account, "fixture", supply["workshop_seat"]),
          workshop_journal.measured(s.account, "fixture", progress or {})):
        return workshop_cycle.prepare(s, supply, record, s.usage)


@pytest.mark.parametrize("action", ["rest", "wait"])
def test_no_craft_claim_during_rest_even_with_forged_ready_row(scenario, action):
    s, supply = scenario
    record = report(action)
    record["workshop"]["jobs"][0].update(ready=True, worker=ACTOR, mood=4)
    with pytest.raises(SafetyViolationError, match="禁止提交加工"):
        workshop_cycle.authorize(s.account, supply, record, {})
    with pytest.raises(ActionBlocked):
        prepare(s, supply, record, {"因果": 32})
    assert not s.actions


@pytest.mark.parametrize("problem", ["disabled", "no_seat", "wrong_worker", "missing", "enough", "bad_meter",
                                     "wrong_meter", "already_guaranteed", "bad_room", "new_crew", "reserved",
                                     "wrong_target", "pending", "manual", "over_limit"])
def test_invalid_rest_plan_cannot_vacate_a_seat(scenario, monkeypatch, problem):
    s, supply = scenario
    record = report()
    plan = record["workshop"]["relay"]
    progress = {"因果": 32}
    if problem == "disabled":
        s.account.autopilot.daily.growth_karma_shifts = False
    elif problem == "no_seat":
        with pytest.raises(ActionBlocked):
            workshop_cycle.prepare(s, supply, record, s.usage)
        return
    elif problem == "wrong_worker":
        supply["workshop_seat"]["name"] = "年"
    elif problem == "missing":
        progress.clear()
        supply["workshop"]["karma"] = {"因果": 32}
    elif problem == "enough":
        supply["workshop_seat"]["mood"] = 8
    elif problem == "bad_meter":
        progress["因果"] = True
    elif problem == "wrong_meter":
        plan["counter"] = "业报"
    elif problem == "already_guaranteed":
        progress["因果"] = 36
    elif problem == "bad_room":
        plan["room"] = "制造站1"
    elif problem == "new_crew":
        changed = assignment(4)
        changed["rooms"][BED]["staff"] = ["年"]
        monkeypatch.setattr(growth_staff, "snapshot", lambda *_: changed)
    elif problem == "reserved":
        supply["staff"]["people"][ACTOR]["room"] = "训练室"
    elif problem == "wrong_target":
        plan["target"] = "提纯源岩"
    elif problem == "pending":
        s.pending = True
    elif problem == "manual":
        supply["workshop"]["beds"] = {BED: {"current": ["年"]}}
    elif problem == "over_limit":
        plan["required"] = 25
    with pytest.raises(ActionBlocked):
        prepare(s, supply, record, progress)
    assert not s.actions and not s.claims


@pytest.mark.parametrize("blocked", ["period", "quota"])
def test_no_partial_move_if_dorm_already_used_or_short_on_actions(scenario, blocked):
    s, supply = scenario
    if blocked == "period":
        s.usage["base"]["rooms"] = [BED]
    else:
        s.remaining = 1
    prepare(s, supply, report(), {"因果": 32})
    assert local(s.growth_wait["next_at"]) > NOW and not s.claims and not s.actions


def test_rest_for_an_eight_morale_bill_needs_no_probe_if_insufficient_to_open_it(scenario, monkeypatch):
    s, supply = scenario
    change = Mock(return_value=True)
    monkeypatch.setattr(workshop_staff, "apply", change)
    prepare(s, supply, report(name="聚合剂", counter="业报"))
    assert change.call_count == 1 and change.call_args.kwargs == {"bed": BED, "relay": True}
    assert "业报" in s.growth_wait["reason"] and local(s.growth_wait["next_at"]) == NOW + timedelta(hours=10)


def test_wake_refreshes_original_dorm_and_cannot_borrow_before_full(scenario, monkeypatch):
    s, supply = scenario
    supply["staff"] = assignment(3, BED)
    empty = {"name": "", "mood": None}
    supply["workshop_seat"] = empty
    monkeypatch.setattr(workshop_staff, "inspect", Mock(return_value=empty))
    monkeypatch.setattr(growth_staff, "snapshot", lambda *_: assignment(23, BED))
    assert workshop_cycle.inspect(s, supply) == empty
    staff_live.refresh.assert_called_once_with(s)
    assert supply["staff"]["people"][ACTOR]["mood"] == 23
    record = report("wait", 24)
    record["workshop"]["jobs"][0]["deadline"] = (NOW + timedelta(hours=1)).isoformat()
    prepare(s, supply, record)
    assert not s.actions and local(s.growth_wait["next_at"]) == NOW + timedelta(minutes=50)
    supply["staff"] = assignment(24, BED)
    with pytest.raises(ActionBlocked):
        prepare(s, supply, record)
    assert not s.claims


def test_release_and_bed_claim_bind_the_same_person_room_and_morale(scenario):
    s, _ = scenario
    p = s.account.autopilot.daily
    detail = {"room": BED, "crew": [], "mood": 10}
    release = {"kind": "workshop", "room": ROOM, "name": "", "replace": ACTOR, "before": [ACTOR],
               "after": [], "min_morale": 12, "restoring": False, "bed": BED, "relay": detail}
    rest = {"kind": "workshop_dorm", "room": BED, "name": ACTOR, "replace": "", "min_morale": 0,
            "required": 12, "relay": detail}
    assert workshop_staff.authorized(p, [release, rest])
    assert not workshop_staff.authorized(p.model_copy(update={"growth_karma_shifts": False}), [release, rest])
    assert not workshop_staff.authorized(p, [release, rest | {"relay": detail | {"mood": 9}}])
    facts = {"staff": rest, "before": [], "plan": [ACTOR], "incoming": [{"name": ACTOR, "mood": 10}]}
    assert workshop_staff.valid_shift(BED, facts)
    assert not workshop_staff.valid_shift(BED, facts | {"before": ["甲"], "plan": [ACTOR, "甲"]})
    assert not workshop_staff.valid_shift(BED, facts | {"incoming": [{"name": ACTOR, "mood": 9}]})
